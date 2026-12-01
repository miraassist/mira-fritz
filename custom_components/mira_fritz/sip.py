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
import uuid

from . import g711

_LOGGER = logging.getLogger(__name__)

SIP_PORT = 5060
EXPIRES = 3600
USER_AGENT = "Mira FRITZ!Box"
_COMPACT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length", "c": "content-type"}
# 20 ms of 8 kHz audio: one RTP packet.
FRAME = 160
# A call out that nobody answers is given up after this (line.md, decision 9): while it rings
# the box sends nothing more that would end it, so a time is the only end; the safety net.
RING_TIMEOUT = 30
# SIP's own timers over UDP (RFC 3261, line.md, decision 16): a request or a 200 OK is sent again after
# T1, 2·T1, … at most T2 apart (Timers E and G) and given up after 64·T1 (Timers F and H).
T1 = 0.5
T2 = 4.0


async def _repeat(send: Callable[[], None], done: asyncio.Event) -> bool:
    """Sends, and sends again as SIP over UDP wants, until `done` is set;
    False when 64·T1 have passed without it."""
    loop = asyncio.get_running_loop()
    end = loop.time() + 64 * T1
    interval = T1
    while True:
        send()
        left = end - loop.time()
        if left <= 0:
            return False
        try:
            await asyncio.wait_for(done.wait(), min(interval, left))
            return True
        except TimeoutError:
            interval = min(2 * interval, T2)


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


def dial_string(number: str) -> str:
    """What the line dials for a number: an internal one (`**610`) as it
    is, any other in the box's form (normalize)."""
    number = number.strip()
    return "".join(c for c in number if c.isdigit() or c in "*#") if number.startswith("**") else normalize(number)


def offer_sdp(ip: str, port: int) -> str:
    """The line's SDP offer for a call out: PCMA, then PCMU."""
    session = random.getrandbits(31)
    return (
        f"v=0\r\no=mira {session} {session} IN IP4 {ip}\r\ns=Mira\r\nc=IN IP4 {ip}\r\nt=0 0\r\n"
        f"m=audio {port} RTP/AVP {g711.PCMA} {g711.PCMU}\r\na=rtpmap:{g711.PCMA} PCMA/8000\r\n"
        f"a=rtpmap:{g711.PCMU} PCMU/8000\r\na=ptime:20\r\na=sendrecv\r\n"
    )


def _uri(header: str) -> str:
    """The URI of a From, To or Contact header."""
    m = re.search(r"<([^>]*)>", header)
    return m.group(1) if m else header.split(";", 1)[0].strip()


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

    def __init__(self, codec: int, remote: tuple[str, int] | None) -> None:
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
class Dialog:
    """What the line needs to send requests in a call it made (ACK, BYE)."""

    local: str  # our From, with its tag
    remote: str  # their To, with its tag once answered
    target: str  # where requests in the call go: the Contact of the answer
    cseq: int


@dataclass
class Call:
    """A call: its audio, the other side's name from the box's phone book
    (empty when it has none, and inside the house), whether it has ended, and
    whether it is on the line or held (`taken`, set unless held; `on_hold` is
    told of each change). A call the line made has its dialog. Its `id` names
    it to Mira, `direction` is "in" or "out", `answered` when it was answered
    or taken (the loop's time), `reason` why it ended (line.md, step 10)."""

    call_id: str
    rtp: Rtp
    name: str = ""
    dialog: Dialog | None = None
    acked: asyncio.Event = field(default_factory=asyncio.Event)
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    on_end: list[Callable[[], None]] = field(default_factory=list)
    taken: asyncio.Event = field(default_factory=asyncio.Event)
    on_hold: Callable[[bool], None] = lambda _held: None
    direction: str = "in"
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    answered: float = 0.0
    reason: str = ""

    def __post_init__(self) -> None:
        self.taken.set()

    @property
    def held(self) -> bool:
        return not self.taken.is_set()

    def hold(self, held: bool) -> None:
        if held == self.held:
            return
        if held:
            self.taken.clear()
        else:
            self.taken.set()
        _LOGGER.debug("the call is %s", "held" if held else "taken back")
        self.on_hold(held)

    def end(self, reason: str = "") -> None:
        if self.ended.is_set():
            return
        self.reason = reason or self.reason
        self.ended.set()
        self.rtp.close()
        for f in self.on_end:
            f()


def ended(call_id: str, direction: str, reason: str, seconds: int) -> dict[str, str | int]:
    """The data of `call_ended` (line.md, The end of a call): no number, no name."""
    return {"call_id": call_id, "direction": direction, "reason": reason, "seconds": seconds}


async def _ready(_call: Call) -> None:
    """Nothing to get ready: the call is taken at once."""


class SipLine(asyncio.DatagramProtocol):
    """Registers at the box as `user`. A call rings while `on_ring` gets
    ready for it (the greeting), is taken when it is, and goes to `on_call`
    after the box's ACK. `dial` calls out (line.md, Calling out), `hang_up`
    ends a call. `on_state` hears "registered", "refused" and "lost" (line.md,
    Error paths); `box_back` registers again after "lost"."""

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
        self.on_state: Callable[[str], None] = lambda _state: None
        # Told of the end of every call taken or dialed (line.md, step 10).
        self.on_ended: Callable[[dict[str, str | int]], None] = lambda _data: None
        self.state = ""
        self.registered = asyncio.Event()
        self.port = 0
        self.transport: asyncio.DatagramTransport | None = None
        self._reg_call_id = f"{_token()}@{local_ip}"
        self._reg_tag = _token()[:10]
        self._cseq = 0
        self._authorized = False
        self._refresh: asyncio.TimerHandle | None = None
        self._reg_task: asyncio.Task | None = None
        self._reg_answered = asyncio.Event()
        self._answering: set[asyncio.Task] = set()  # calls being taken
        self._ringing: dict[str, tuple[Message, tuple, asyncio.Task]] = {}  # their INVITE, until answered
        self._stop_dialing: Callable[[], None] | None = None
        self._stopped = False
        self._call: Call | None = None
        self._pending: dict[str, Call] = {}  # answered, waiting for the ACK
        self._tags: dict[str, str] = {}
        self._dialing = False
        # Responses to the line's own requests in a call, by call id.
        self._responses: dict[str, Callable[[Message], None]] = {}

    @property
    def busy(self) -> bool:
        """A call on the line, one being taken, or one being dialed."""
        return self._call is not None or bool(self._pending) or self._dialing

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.create_datagram_endpoint(lambda: self, local_addr=(self.local_ip, 0))

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        self.register()

    def stop(self) -> None:
        """Unloaded, or Home Assistant stopping (line.md, decision 33): the
        line ends what it holds while it can still send, then closes."""
        if self._stopped:
            return
        self._stopped = True
        if self._refresh:
            self._refresh.cancel()
        if self._reg_task:
            self._reg_task.cancel()
        for invite, addr, _task in self._ringing.values():
            self._reply(invite, addr, "503 Service Unavailable")  # a call ringing is refused
        self._ringing.clear()
        for task in self._answering:
            task.cancel()
        if self._stop_dialing:
            self._stop_dialing()  # CANCEL (line.md, decision 25)
        if self._call:
            self.hang_up(self._call, "stopped")  # BYE
        if self._call:
            self._call.end("stopped")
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
        msg = Message(f"REGISTER {uri} SIP/2.0", headers)
        if self._reg_task:
            self._reg_task.cancel()
        self._reg_answered = asyncio.Event()
        self._reg_task = asyncio.get_running_loop().create_task(self._register_until_answered(msg, self._reg_answered))

    async def _register_until_answered(self, msg: Message, answered: asyncio.Event) -> None:
        if not await _repeat(lambda: self._send(msg, self.box_addr), answered):
            # The box is gone (line.md, decision 17): registering again when it is back.
            _LOGGER.warning("the FRITZ!Box does not answer the IP phone's registration; registering again when it is back")
            self.registered.clear()
            self._set_state("lost")

    def box_back(self) -> None:
        """The box showed it is there (its call monitor, a read): registers
        again when the registration was lost."""
        if self.state == "lost":
            self.register()

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.on_state(state)

    def _registered(self, msg: Message) -> None:
        if int(msg.get("cseq").split()[0]) != self._cseq or msg.status < 200:
            return  # an answer to an earlier REGISTER, or a provisional one
        self._reg_answered.set()
        if msg.status in (401, 407) and not self._authorized:
            self._authorized = True
            challenge = msg.get("www-authenticate") or msg.get("proxy-authenticate")
            self.register(digest(challenge, "REGISTER", f"sip:{self.box}", self.user, self.password))
            return
        self._authorized = False
        if msg.status != 200:
            _LOGGER.warning("the FRITZ!Box refused the IP phone %s: %s", self.user, msg.first)
            self.registered.clear()
            self._set_state("refused")
            return
        expires = self._granted(msg)
        _LOGGER.info("registered at the FRITZ!Box as IP phone %s for %d s", self.user, expires)
        self.registered.set()
        self._set_state("registered")
        if self._refresh:
            self._refresh.cancel()
        # The protocol's own refresh, at half the time granted (line.md).
        self._refresh = asyncio.get_running_loop().call_later(expires / 2, self.register)

    def _granted(self, msg: Message) -> int:
        """The time granted to the line's own binding (line.md, decision 26):
        the box lists every binding of the IP phone, older ones too."""
        own = f"@{self.local_ip}:{self.port}"
        for contact in ",".join(msg.all("contact")).split(","):
            if own in contact and (m := re.search(r"expires=(\d+)", contact)):
                return int(m[1])
        if msg.get("expires").isdigit():
            return int(msg.get("expires"))
        return EXPIRES

    # Calls

    def datagram_received(self, data: bytes, addr) -> None:
        if not data.strip():
            return  # keep-alive
        msg = Message.parse(data)
        if msg.status:
            if msg.get("cseq").endswith("REGISTER"):
                self._registered(msg)
            elif handler := self._responses.get(msg.get("call-id")):
                handler(msg)
            return
        handler = {"INVITE": self._invite, "ACK": self._ack, "BYE": self._bye, "CANCEL": self._cancel}.get(msg.method)
        if handler:
            handler(msg, addr)
        elif msg.method in ("OPTIONS", "NOTIFY"):
            self._reply(msg, addr, "200 OK")

    def _invite(self, msg: Message, addr) -> None:
        call_id = msg.get("call-id")
        # Who calls, as the box names it: the ground for allowing callers (line.md).
        _LOGGER.debug(
            "INVITE identity: %s",
            {n: v for n, v in msg.headers if n in ("from", "p-asserted-identity", "remote-party-id", "privacy")},
        )
        if self._call and self._call.call_id == call_id:
            if "tag=" in msg.get("to"):
                self._reinvite(self._call, msg, addr)
            return
        if call_id in self._pending:
            return  # the INVITE again: it is being answered
        if self.busy:
            # One call at a time, from the first INVITE on (line.md, decision 21).
            _LOGGER.info("a call refused: the line is busy")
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
        task = asyncio.get_running_loop().create_task(self._answer(msg, addr, offer))
        self._answering.add(task)
        task.add_done_callback(self._answering.discard)

    def _reinvite(self, call: Call, msg: Message, addr) -> None:
        """A re-INVITE in a call (line.md, decision 23): answered with the
        line's SDP; an offer of PCMA or PCMU moves the call's audio."""
        port = call.rtp.transport.get_extra_info("sockname")[1] if call.rtp.transport else 0
        if msg.body.strip():
            offer = parse_offer(msg.body)
            if offer is None:
                _LOGGER.info("a re-INVITE offered neither PCMA nor PCMU; the call goes on as it was")
                self._reply(msg, addr, "488 Not Acceptable Here")
                return
            call.rtp.codec = offer.codec
            if offer.host != "0.0.0.0":  # on hold: where the audio went stays
                call.rtp.remote = (offer.host, offer.port)
            # Held: the box only sends (its announcement) or nothing (line.md, decision 31).
            call.hold(offer.host == "0.0.0.0" or bool(re.search(r"^a=(sendonly|inactive)\s*$", msg.body, re.M)))
        self._reply(msg, addr, "200 OK", answer_sdp(self.local_ip, port, call.rtp.codec))

    def _cancel(self, msg: Message, addr) -> None:
        """The caller hung up while it rang (line.md, decision 22): the call
        being taken is stopped, its INVITE answered 487."""
        self._reply(msg, addr, "200 OK")
        ringing = self._ringing.pop(msg.get("call-id"), None)
        if ringing is None:
            return  # already answered (or unknown): a CANCEL changes nothing then
        invite, invite_addr, task = ringing
        task.cancel()
        _LOGGER.info("the caller hung up while it rang")
        self._reply(invite, invite_addr, "487 Request Terminated")

    async def _answer(self, msg: Message, addr, offer: Offer) -> None:
        loop = asyncio.get_running_loop()
        call_id = msg.get("call-id")
        _, rtp = await loop.create_datagram_endpoint(
            lambda: Rtp(offer.codec, (offer.host, offer.port)), local_addr=(self.local_ip, 0)
        )
        port = rtp.transport.get_extra_info("sockname")[1]
        # The call's dialog, so the line can hang it up too (line.md, Error paths).
        local = f"{msg.get('to')};tag={self._tags.setdefault(call_id, _token()[:10])}"
        target = _uri(msg.get("contact")) or _uri(msg.get("from"))
        call = Call(call_id, rtp, caller_name(msg), Dialog(local, msg.get("from"), target, 0))
        self._pending[call_id] = call
        try:
            # It rings until the greeting is ready (line.md, Ringing and greeting): that is the signal to take it.
            self._reply(msg, addr, "180 Ringing")
            self._ringing[call_id] = (msg, addr, asyncio.current_task())
            try:
                await self.on_ring(call)
            except asyncio.CancelledError:
                raise
            except Exception:
                # line.md, decision 20: a call without speech would be useless.
                _LOGGER.exception("making the greeting failed; the call is refused")
                self._reply(msg, addr, "503 Service Unavailable")
                self._forget(call)
                return
            if self._ringing.pop(call_id, None) is None:
                return  # cancelled meanwhile
            # Taken from now on: its end is told (line.md, step 10).
            call.answered = loop.time()
            self._report(call)
            sdp = answer_sdp(self.local_ip, port, offer.codec)
            if not await _repeat(lambda: self._reply(msg, addr, "200 OK", sdp), call.acked):
                # line.md, decision 19.
                _LOGGER.error("the FRITZ!Box never acknowledged a call taken; hanging up")
                self._pending.pop(call_id, None)
                self.hang_up(call, "failed")
        except asyncio.CancelledError:
            self._forget(call)
            raise
        except Exception:
            _LOGGER.exception("taking a call failed")
            self._forget(call)

    def _forget(self, call: Call) -> None:
        """A call that was not taken: its place on the line and its audio port freed."""
        self._pending.pop(call.call_id, None)
        self._ringing.pop(call.call_id, None)
        call.rtp.close()

    def _ack(self, msg: Message, addr) -> None:
        call = self._pending.pop(msg.get("call-id"), None)
        if call is None:
            return
        call.acked.set()
        self._call = call
        call.on_end.append(self._ended)
        _LOGGER.info("call taken (%s)", "PCMA" if call.rtp.codec == g711.PCMA else "PCMU")
        self.on_call(call)

    def _bye(self, msg: Message, addr) -> None:
        self._reply(msg, addr, "200 OK")
        if self._call and self._call.call_id == msg.get("call-id"):
            _LOGGER.info("the other side hung up")
            self._responses.pop(self._call.call_id, None)
            self._call.end("hung_up")

    def _ended(self) -> None:
        self._call = None

    def _report(self, call: Call) -> None:
        loop = asyncio.get_running_loop()
        call.on_end.append(
            lambda: self.on_ended(ended(call.id, call.direction, call.reason, round(loop.time() - call.answered)))
        )

    # Calling out (line.md, Calling out)

    async def dial(self, number: str, name: str = "", id: str = "") -> Call | None:
        """Calls a number through the box: the call once answered (200 OK,
        then ACK), None when it was not reached (refused, busy, or not answered
        within RING_TIMEOUT, then CANCEL). `id` names the call to Mira."""
        loop = asyncio.get_running_loop()
        self._dialing = True
        _, rtp = await loop.create_datagram_endpoint(lambda: Rtp(g711.PCMA, None), local_addr=(self.local_ip, 0))
        port = rtp.transport.get_extra_info("sockname")[1]
        call_id = f"{_token()}@{self.local_ip}"
        uri = f"sip:{dial_string(number)}@{self.box}"
        local = f"<sip:{self.user}@{self.box}>;tag={_token()[:10]}"
        sdp = offer_sdp(self.local_ip, port)
        responses: asyncio.Queue[Message] = asyncio.Queue()
        self._responses[call_id] = responses.put_nowait
        state = {"cseq": 1, "branch": "", "cancelled": False}

        def invite(authorization: tuple[str, str] | None = None) -> None:
            state["branch"] = f"z9hG4bK{_token()}"
            extra = [authorization] if authorization else []
            self._request("INVITE", uri, call_id, local, f"<{uri}>", state["cseq"], state["branch"], extra, sdp)

        def ack_failure(msg: Message) -> None:
            # A final answer other than 200 is acknowledged in the INVITE's own transaction.
            self._request("ACK", uri, call_id, local, msg.get("to"), int(msg.get("cseq").split()[0]), state["branch"])

        def cancel() -> None:
            state["cancelled"] = True
            self._request("CANCEL", uri, call_id, local, f"<{uri}>", state["cseq"], state["branch"])
            self._responses[call_id] = lambda msg: self._after_cancel(msg, uri, call_id, local, state)

        def stopped() -> None:
            cancel()
            responses.put_nowait(None)

        self._stop_dialing = stopped
        invite()
        authorized = False
        try:
            async with asyncio.timeout(RING_TIMEOUT):
                while True:
                    msg = await responses.get()
                    if msg is None:
                        _LOGGER.info("a call out was cancelled: the line stopped")
                        rtp.close()
                        return None
                    if not msg.get("cseq").endswith("INVITE") or int(msg.get("cseq").split()[0]) != state["cseq"]:
                        continue
                    if msg.status < 200:
                        continue  # trying, ringing
                    if msg.status in (401, 407) and not authorized:
                        authorized = True
                        ack_failure(msg)
                        state["cseq"] += 1
                        header = "authorization" if msg.status == 401 else "proxy-authorization"
                        challenge = msg.get("www-authenticate") or msg.get("proxy-authenticate")
                        invite((header, digest(challenge, "INVITE", uri, self.user, self.password)))
                        continue
                    if msg.status != 200:
                        ack_failure(msg)
                        _LOGGER.info("a call out was not reached: %s", msg.first)
                        break
                    answer = parse_offer(msg.body)
                    dialog = Dialog(local, msg.get("to"), _uri(msg.get("contact")) or uri, state["cseq"])
                    self._request("ACK", dialog.target, call_id, local, dialog.remote, dialog.cseq, f"z9hG4bK{_token()}")
                    if answer is None:
                        _LOGGER.warning("a call out was answered with neither PCMA nor PCMU; hung up")
                        call = Call(call_id, rtp, name, dialog, direction="out")
                        self.hang_up(call, "failed")
                        break
                    rtp.codec, rtp.remote = answer.codec, (answer.host, answer.port)
                    call = Call(call_id, rtp, name, dialog, direction="out")
                    call.id = id or call.id
                    call.answered = loop.time()
                    self._report(call)
                    self._call = call
                    call.on_end.append(self._ended)
                    # From now on only a 200 OK again (our ACK lost: ACK again, line.md, decision 24),
                    # the box's BYE, and the answers to ours.
                    invite_cseq = f"{dialog.cseq} INVITE"

                    def again(msg: Message, d: Dialog = dialog, cseq: str = invite_cseq) -> None:
                        if msg.status == 200 and msg.get("cseq") == cseq:
                            self._request("ACK", d.target, call_id, d.local, d.remote, int(cseq.split()[0]), f"z9hG4bK{_token()}")

                    self._responses[call_id] = again
                    _LOGGER.info("call out answered (%s)", "PCMA" if answer.codec == g711.PCMA else "PCMU")
                    return call
        except TimeoutError:
            _LOGGER.info("a call out was not answered within %d s; cancelled", RING_TIMEOUT)
            cancel()
            rtp.close()
            return None
        finally:
            self._dialing = False
            self._stop_dialing = None
        self._responses.pop(call_id, None)
        rtp.close()
        return None

    def _after_cancel(self, msg: Message, uri: str, call_id: str, local: str, state: dict) -> None:
        """The INVITE's final answer after our CANCEL: 487 is acknowledged; a
        200 that crossed the CANCEL is acknowledged and hung up at once."""
        if not msg.get("cseq").endswith("INVITE") or msg.status < 200:
            return
        self._responses.pop(call_id, None)
        if msg.status != 200:
            self._request("ACK", uri, call_id, local, msg.get("to"), state["cseq"], state["branch"])
            return
        target = _uri(msg.get("contact")) or uri
        self._request("ACK", target, call_id, local, msg.get("to"), state["cseq"], f"z9hG4bK{_token()}")
        self._request("BYE", target, call_id, local, msg.get("to"), state["cseq"] + 1, f"z9hG4bK{_token()}")

    def hang_up(self, call: Call, reason: str) -> None:
        """Ends a call, taken or made: BYE, and the call is over, for the
        reason given (line.md, The end of a call)."""
        if call.dialog is None or call.ended.is_set():
            return
        call.dialog.cseq += 1
        d = call.dialog
        self._request("BYE", d.target, call.call_id, d.local, d.remote, d.cseq, f"z9hG4bK{_token()}")
        _LOGGER.info("the line hung up")
        call.end(reason)

    def _request(
        self,
        method: str,
        uri: str,
        call_id: str,
        local: str,
        remote: str,
        cseq: int,
        branch: str,
        extra: list[tuple[str, str]] | None = None,
        sdp: str = "",
    ) -> None:
        headers = [
            ("via", f"SIP/2.0/UDP {self.local_ip}:{self.port};branch={branch};rport"),
            ("max-forwards", "70"),
            ("from", local),
            ("to", remote),
            ("call-id", call_id),
            ("cseq", f"{cseq} {method}"),
            ("contact", f"<sip:{self.user}@{self.local_ip}:{self.port}>"),
            ("user-agent", USER_AGENT),
            *(extra or []),
        ]
        if sdp:
            headers.append(("content-type", "application/sdp"))
        self._send(Message(f"{method} {uri} SIP/2.0", headers, sdp), self.box_addr)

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
