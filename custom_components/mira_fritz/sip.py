"""An IP phone at the FRITZ!Box (docs/spec/line.md): it registers, takes one
call at a time from inside the house or from an allowed number, and carries its
audio. Proof of concept: the green path only; the error paths are step 4 of the
spec."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import hashlib
import logging
import random
import re

from . import g711

_LOGGER = logging.getLogger(__name__)

SIP_PORT = 5060
EXPIRES = 3600
USER_AGENT = "Mira FRITZ!Box"
_COMPACT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length", "c": "content-type"}
# 20 ms of 8 kHz audio: one RTP packet.
FRAME = 160


def _token() -> str:
    return f"{random.getrandbits(64):016x}"


@dataclass
class Message:
    """A SIP request or response: its first line, its headers in order, its body."""

    first: str
    headers: list[tuple[str, str]]
    body: str = ""

    @classmethod
    def parse(cls, data: bytes) -> Message:
        text = data.decode(errors="replace")
        head, _, body = text.partition("\r\n\r\n")
        lines = head.split("\r\n")
        headers = []
        for line in lines[1:]:
            name, _, value = line.partition(":")
            name = name.strip().lower()
            headers.append((_COMPACT.get(name, name), value.strip()))
        return cls(lines[0], headers, body)

    def get(self, name: str) -> str:
        return next((v for n, v in self.headers if n == name), "")

    def all(self, name: str) -> list[str]:
        return [v for n, v in self.headers if n == name]

    @property
    def method(self) -> str:
        return "" if self.first.startswith("SIP/2.0") else self.first.split(" ", 1)[0]

    @property
    def status(self) -> int:
        return int(self.first.split(" ")[1]) if self.first.startswith("SIP/2.0") else 0

    def encode(self) -> bytes:
        lines = [self.first, *(f"{n.title() if n != 'call-id' else 'Call-ID'}: {v}" for n, v in self.headers)]
        body = self.body.encode()
        lines.append(f"Content-Length: {len(body)}")
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


def digest(challenge: str, method: str, uri: str, user: str, password: str) -> str:
    """The Authorization header's value for a Digest challenge (MD5; qop=auth
    when the box asks for it)."""
    params = dict(re.findall(r'(\w+)="?([^",]*)"?', challenge))
    realm, nonce = params.get("realm", ""), params.get("nonce", "")

    def md5(s: str) -> str:
        return hashlib.md5(s.encode()).hexdigest()

    ha1, ha2 = md5(f"{user}:{realm}:{password}"), md5(f"{method}:{uri}")
    out = f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", algorithm=MD5'
    if "auth" in params.get("qop", "").split(","):
        cnonce, nc = _token()[:8], "00000001"
        response = md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        out += f', qop=auth, nc={nc}, cnonce="{cnonce}"'
    else:
        response = md5(f"{ha1}:{nonce}:{ha2}")
    out += f', response="{response}"'
    if "opaque" in params:
        out += f', opaque="{params["opaque"]}"'
    return out


@dataclass
class Offer:
    """What the caller's SDP offers: where to send RTP and the codec chosen."""

    host: str
    port: int
    codec: int


def parse_offer(sdp: str) -> Offer | None:
    """The address, port and codec (PCMA before PCMU, in the offer's order)
    of an SDP offer; None when it offers neither."""
    host, port, payloads = "", 0, []
    for line in sdp.splitlines():
        if line.startswith("c=IN IP4 "):
            host = line[9:].strip()
        elif line.startswith("m=audio "):
            parts = line.split()
            port, payloads = int(parts[1]), [int(p) for p in parts[3:] if p.isdigit()]
    codec = next((p for p in payloads if p in (g711.PCMA, g711.PCMU)), None)
    if not host or not port or codec is None:
        return None
    return Offer(host, port, codec)


def normalize(number: str) -> str:
    """A number as the box writes a caller's (line.md, Who may call): digits
    only, the national form for German numbers (+49 and 0049 become 0), 00
    for other countries' (+ becomes 00)."""
    plus = number.strip().startswith("+")
    digits = "".join(c for c in number if c.isdigit())
    if plus:
        digits = "00" + digits
    return "0" + digits[4:] if digits.startswith("0049") else digits


def allowed_numbers(text: str) -> frozenset[str]:
    """The allowed callers of the options: one number per line (commas and
    semicolons work too), each normalized; lines without a digit are left out."""
    return frozenset(n for n in (normalize(p) for p in re.split(r"[\n,;]", text)) if n)


def caller(msg: Message) -> str:
    """The user part of the INVITE's From: `**610` inside the house, the
    number from outside, `anonymous` when it is withheld."""
    m = re.search(r"<?sips?:([^@>;]*)", msg.get("from"))
    return m.group(1) if m else ""


def caller_name(msg: Message) -> str:
    """The name the box gives a caller from outside (its phone book's, in the
    From's display name); empty inside the house, where it names the phone."""
    m = re.match(r'\s*"([^"]*)"', msg.get("from"))
    return m.group(1).strip() if m and not caller(msg).startswith("**") else ""


def may_call(user: str, allowed: frozenset[str]) -> bool:
    """Inside the house always; from outside only an allowed number."""
    return user.startswith("**") or normalize(user) in allowed


def answer_sdp(ip: str, port: int, codec: int) -> str:
    name = "PCMA" if codec == g711.PCMA else "PCMU"
    session = random.getrandbits(31)
    return (
        f"v=0\r\no=mira {session} {session} IN IP4 {ip}\r\ns=Mira\r\nc=IN IP4 {ip}\r\nt=0 0\r\n"
        f"m=audio {port} RTP/AVP {codec}\r\na=rtpmap:{codec} {name}/8000\r\na=ptime:20\r\na=sendrecv\r\n"
    )


class Rtp(asyncio.DatagramProtocol):
    """One call's audio: G.711 in, 16 kHz PCM to `heard`; 16 kHz PCM out as
    G.711 packets at the media clock's pace."""

    def __init__(self, codec: int, remote: tuple[str, int]) -> None:
        self.codec = codec
        self.remote = remote
        self.heard: Callable[[bytes], None] = lambda _pcm: None
        self.transport: asyncio.DatagramTransport | None = None
        self._seq = random.getrandbits(16)
        self._ts = random.getrandbits(32)
        self._ssrc = random.getrandbits(32)

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if len(data) < 12 or data[1] & 0x7F != self.codec:
            return  # not audio of the call's codec (DTMF, comfort noise)
        start = 12 + 4 * (data[0] & 0x0F)
        if data[0] & 0x10:
            start += 4 + 4 * int.from_bytes(data[start + 2 : start + 4], "big")
        self.heard(g711.decode_16k(data[start:], self.codec))

    async def play(self, pcm16k: bytes) -> None:
        """Sends audio and returns when its last packet is out."""
        payload = g711.encode_8k(pcm16k, self.codec)
        loop = asyncio.get_running_loop()
        # real time: RTP goes out at its media clock, 20 ms a packet (line.md, Real time).
        due = loop.time()
        for i in range(0, len(payload), FRAME):
            if self.transport is None or self.transport.is_closing():
                return
            frame = payload[i : i + FRAME].ljust(FRAME, b"\xd5" if self.codec == g711.PCMA else b"\xff")
            header = bytes([0x80, self.codec]) + self._seq.to_bytes(2, "big")
            header += self._ts.to_bytes(4, "big") + self._ssrc.to_bytes(4, "big")
            self.transport.sendto(header + frame, self.remote)
            self._seq = (self._seq + 1) & 0xFFFF
            self._ts = (self._ts + FRAME) & 0xFFFFFFFF
            due += FRAME / 8000
            await asyncio.sleep(max(0.0, due - loop.time()))

    def close(self) -> None:
        if self.transport:
            self.transport.close()


@dataclass
class Call:
    """A call: its audio, the caller's name from the box's phone book (empty
    when it has none, and inside the house), and whether it has ended."""

    call_id: str
    rtp: Rtp
    name: str = ""
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    on_end: list[Callable[[], None]] = field(default_factory=list)

    def end(self) -> None:
        if self.ended.is_set():
            return
        self.ended.set()
        self.rtp.close()
        for f in self.on_end:
            f()


async def _ready(_call: Call) -> None:
    """Nothing to get ready: the call is taken at once."""


class SipLine(asyncio.DatagramProtocol):
    """Registers at the box as `user`. A call rings while `on_ring` gets
    ready for it (the greeting), is taken when it is, and goes to `on_call`
    after the box's ACK."""

    def __init__(
        self,
        box: str,
        user: str,
        password: str,
        local_ip: str,
        allowed: frozenset[str] = frozenset(),
        box_port: int = SIP_PORT,
    ) -> None:
        self.box, self.user, self.password = box, user, password
        self.allowed = allowed
        self.local_ip = local_ip
        self.box_addr = (box, box_port)
        self.on_call: Callable[[Call], None] = lambda _call: None
        self.on_ring: Callable[[Call], Awaitable[None]] = _ready
        self.registered = asyncio.Event()
        self.port = 0
        self.transport: asyncio.DatagramTransport | None = None
        self._reg_call_id = f"{_token()}@{local_ip}"
        self._reg_tag = _token()[:10]
        self._cseq = 0
        self._authorized = False
        self._refresh: asyncio.TimerHandle | None = None
        self._call: Call | None = None
        self._pending: dict[str, Call] = {}  # answered, waiting for the ACK
        self._tags: dict[str, str] = {}

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: self, local_addr=(self.local_ip, 0))

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        self.register()

    def stop(self) -> None:
        if self._refresh:
            self._refresh.cancel()
        if self._call:
            self._call.end()
        if self.transport:
            self.transport.close()

    # Registering

    def register(self, authorization: str = "") -> None:
        self._cseq += 1
        uri = f"sip:{self.box}"
        headers = [
            ("via", f"SIP/2.0/UDP {self.local_ip}:{self.port};branch=z9hG4bK{_token()};rport"),
            ("max-forwards", "70"),
            ("from", f"<sip:{self.user}@{self.box}>;tag={self._reg_tag}"),
            ("to", f"<sip:{self.user}@{self.box}>"),
            ("call-id", self._reg_call_id),
            ("cseq", f"{self._cseq} REGISTER"),
            ("contact", f"<sip:{self.user}@{self.local_ip}:{self.port}>"),
            ("expires", str(EXPIRES)),
            ("user-agent", USER_AGENT),
        ]
        if authorization:
            headers.append(("authorization", authorization))
        self._send(Message(f"REGISTER {uri} SIP/2.0", headers), self.box_addr)

    def _registered(self, msg: Message) -> None:
        if msg.status in (401, 407) and not self._authorized:
            self._authorized = True
            challenge = msg.get("www-authenticate") or msg.get("proxy-authenticate")
            self.register(digest(challenge, "REGISTER", f"sip:{self.box}", self.user, self.password))
            return
        self._authorized = False
        if msg.status != 200:
            _LOGGER.warning("the FRITZ!Box refused the IP phone %s: %s", self.user, msg.first)
            return
        expires = EXPIRES
        if m := re.search(r"expires=(\d+)", msg.get("contact")):
            expires = int(m[1])
        elif msg.get("expires").isdigit():
            expires = int(msg.get("expires"))
        _LOGGER.info("registered at the FRITZ!Box as IP phone %s for %d s", self.user, expires)
        self.registered.set()
        # The protocol's own refresh, at half the time granted (line.md).
        self._refresh = asyncio.get_running_loop().call_later(expires / 2, self.register)

    # Calls

    def datagram_received(self, data: bytes, addr) -> None:
        if not data.strip():
            return  # keep-alive
        msg = Message.parse(data)
        if msg.status:
            if msg.get("cseq").endswith("REGISTER"):
                self._registered(msg)
            return
        handler = {"INVITE": self._invite, "ACK": self._ack, "BYE": self._bye}.get(msg.method)
        if handler:
            handler(msg, addr)
        elif msg.method in ("OPTIONS", "CANCEL", "NOTIFY"):
            self._reply(msg, addr, "200 OK")

    def _invite(self, msg: Message, addr) -> None:
        call_id = msg.get("call-id")
        # Who calls, as the box names it: the ground for allowing callers (line.md).
        _LOGGER.debug(
            "INVITE identity: %s",
            {n: v for n, v in msg.headers if n in ("from", "p-asserted-identity", "remote-party-id", "privacy")},
        )
        if call_id in self._pending or (self._call and self._call.call_id == call_id):
            return  # a retransmission or a re-INVITE: the green path keeps the call as it is
        if self._call:
            self._reply(msg, addr, "486 Busy Here")
            return
        if not may_call(caller(msg), self.allowed):
            _LOGGER.info("a call refused: the caller is not allowed")
            self._reply(msg, addr, "486 Busy Here")
            return
        offer = parse_offer(msg.body)
        if offer is None:
            _LOGGER.warning("a call offered neither PCMA nor PCMU; refused")
            self._reply(msg, addr, "488 Not Acceptable Here")
            return
        asyncio.get_running_loop().create_task(self._answer(msg, addr, offer))

    async def _answer(self, msg: Message, addr, offer: Offer) -> None:
        loop = asyncio.get_running_loop()
        _, rtp = await loop.create_datagram_endpoint(
            lambda: Rtp(offer.codec, (offer.host, offer.port)), local_addr=(self.local_ip, 0)
        )
        port = rtp.transport.get_extra_info("sockname")[1]
        call = Call(msg.get("call-id"), rtp, caller_name(msg))
        self._pending[call.call_id] = call
        # It rings until the greeting is ready (line.md, Ringing and greeting): that is the signal to take it.
        self._reply(msg, addr, "180 Ringing")
        await self.on_ring(call)
        self._reply(msg, addr, "200 OK", answer_sdp(self.local_ip, port, offer.codec))

    def _ack(self, msg: Message, addr) -> None:
        call = self._pending.pop(msg.get("call-id"), None)
        if call is None:
            return
        self._call = call
        call.on_end.append(self._ended)
        _LOGGER.info("call taken (%s)", "PCMA" if call.rtp.codec == g711.PCMA else "PCMU")
        self.on_call(call)

    def _bye(self, msg: Message, addr) -> None:
        self._reply(msg, addr, "200 OK")
        if self._call and self._call.call_id == msg.get("call-id"):
            _LOGGER.info("the caller hung up")
            self._call.end()

    def _ended(self) -> None:
        self._call = None

    def _reply(self, msg: Message, addr, status: str, sdp: str = "") -> None:
        call_id = msg.get("call-id")
        to = msg.get("to")
        if "tag=" not in to:
            to += f";tag={self._tags.setdefault(call_id, _token()[:10])}"
        headers = [("via", v) for v in msg.all("via")]
        headers += [("from", msg.get("from")), ("to", to), ("call-id", call_id), ("cseq", msg.get("cseq"))]
        headers += [("contact", f"<sip:{self.user}@{self.local_ip}:{self.port}>"), ("user-agent", USER_AGENT)]
        if sdp:
            headers.append(("content-type", "application/sdp"))
        self._send(Message(f"SIP/2.0 {status}", headers, sdp), addr)

    def _send(self, msg: Message, addr) -> None:
        if self.transport:
            self.transport.sendto(msg.encode(), addr)
