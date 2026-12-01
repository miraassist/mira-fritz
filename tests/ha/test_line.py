"""The phone line (docs/spec/line.md, steps 1 to 4, 6 and 8): a FRITZ!Box played
over UDP on localhost registers the line, calls it from inside or outside,
hears it ring and greet, speaks into it and hangs up; is called by it; and
loses packets, goes away, refuses the line, or fails it."""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
from types import SimpleNamespace
import wave

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component
import pytest

from custom_components.mira_fritz import g711
from custom_components.mira_fritz.assist_satellite import LineSatellite, greeting
from custom_components.mira_fritz.box import Contact
from custom_components.mira_fritz.const import CONF_LINE_ALLOWED, CONF_LINE_PASSWORD, CONF_LINE_USER, CONF_PHONEBOOKS, DOMAIN
from custom_components.mira_fritz.sip import Message, SipLine, allowed_numbers, caller_name

from .conftest import setup

LOCAL = "127.0.0.1"
USER, PASSWORD = "mira620", "geheim"
# Written as a user might; the box names the caller 01711234567.
ALLOWED = allowed_numbers("+49 171 1234567")
# real time: every wait for a datagram on localhost is bounded by this.
WAIT = 2


def md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


class FakeBox(asyncio.DatagramProtocol):
    """The box's SIP side: a registrar with a digest challenge, and a
    caller."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[tuple[Message, tuple]] = asyncio.Queue()
        self.rtp: asyncio.Queue[bytes] = asyncio.Queue()
        self.digest_ok = False
        self.registers = 0  # REGISTERs received
        self.ignore = 0  # REGISTERs to leave unanswered, as if lost; -1: all
        self.refuse = False  # refuse the line's user and password
        self.older = ""  # an older binding of the IP phone, listed first

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, addr) -> None:
        msg = Message.parse(data)
        if msg.method == "REGISTER":
            self._register(msg, addr)
        else:
            self.inbox.put_nowait((msg, addr))

    def _register(self, msg: Message, addr) -> None:
        self.registers += 1
        if self.ignore:
            self.ignore -= 1 if self.ignore > 0 else 0
            return
        head = [("via", msg.get("via")), ("from", msg.get("from")), ("to", msg.get("to") + ";tag=box")]
        head += [("call-id", msg.get("call-id")), ("cseq", msg.get("cseq"))]
        auth = msg.get("authorization")
        if not auth:
            head.append(("www-authenticate", 'Digest realm="fritz.box", nonce="n0nce", qop="auth"'))
            self.transport.sendto(Message("SIP/2.0 401 Unauthorized", head).encode(), addr)
            return
        if self.refuse:
            self.transport.sendto(Message("SIP/2.0 403 Forbidden", head).encode(), addr)
            return
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth))
        ha1, ha2 = md5(f"{USER}:fritz.box:{PASSWORD}"), md5(f"REGISTER:{p['uri']}")
        self.digest_ok = p["response"] == md5(f"{ha1}:n0nce:{p['nc']}:{p['cnonce']}:auth:{ha2}")
        if self.older:
            head.append(("contact", self.older))
        head.append(("contact", msg.get("contact") + ";expires=1800"))
        self.transport.sendto(Message("SIP/2.0 200 OK", head).encode(), addr)

    def request(
        self, method: str, line: SipLine, call_id: str = "call-1", body: str = "", caller: str = "**610"
    ) -> None:
        head = [
            ("via", f"SIP/2.0/UDP {LOCAL}:{self.transport.get_extra_info('sockname')[1]};branch=z9hG4bK{method}"),
            ("from", f"<sip:{caller}@fritz.box>;tag=caller"),
            ("to", f"<sip:{USER}@{LOCAL}>"),
            ("call-id", call_id),
            ("cseq", f"1 {method}"),
        ]
        if body:
            head.append(("content-type", "application/sdp"))
        self.transport.sendto(Message(f"{method} sip:{USER}@{LOCAL}:{line.port} SIP/2.0", head, body).encode(), (LOCAL, line.port))

    async def reply(self) -> Message:
        msg, _ = await asyncio.wait_for(self.inbox.get(), WAIT)
        return msg

    async def request_of(self, method: str) -> tuple[Message, tuple]:
        """The line's next request of this method, and where it came from."""
        while True:
            msg, addr = await asyncio.wait_for(self.inbox.get(), WAIT)
            if msg.method == method:
                return msg, addr

    def respond(self, req: Message, addr, status: str, body: str = "", extra=()) -> None:
        """Answers a request of the line, as the callee's side of the box."""
        to = req.get("to") if "tag=" in req.get("to") else req.get("to") + ";tag=callee"
        head = [("via", req.get("via")), ("from", req.get("from")), ("to", to), ("call-id", req.get("call-id"))]
        head += [("cseq", req.get("cseq")), *extra]
        if body:
            head.append(("content-type", "application/sdp"))
        self.transport.sendto(Message(f"SIP/2.0 {status}", head, body).encode(), addr)

    async def final(self) -> Message:
        """The final answer to a request, after any 1xx."""
        while (msg := await self.reply()).status < 200:
            pass
        return msg


class FakeMedia(asyncio.DatagramProtocol):
    """The caller's RTP end."""

    def __init__(self) -> None:
        self.packets: asyncio.Queue[bytes] = asyncio.Queue()

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, addr) -> None:
        self.packets.put_nowait(data)


def offer(port: int) -> str:
    return f"v=0\r\no=box 1 1 IN IP4 {LOCAL}\r\ns=-\r\nc=IN IP4 {LOCAL}\r\nt=0 0\r\nm=audio {port} RTP/AVP 9 8 0 101\r\n"


@pytest.fixture
async def fritz(socket_enabled):
    loop = asyncio.get_running_loop()
    _, box = await loop.create_datagram_endpoint(FakeBox, local_addr=(LOCAL, 0))
    _, media = await loop.create_datagram_endpoint(FakeMedia, local_addr=(LOCAL, 0))
    yield box, media
    box.transport.close()
    media.transport.close()


async def line_at(box: FakeBox, allowed: frozenset[str] = ALLOWED) -> SipLine:
    line = SipLine(LOCAL, USER, PASSWORD, LOCAL, allowed, box_port=box.transport.get_extra_info("sockname")[1])
    await line.start()
    await asyncio.wait_for(line.registered.wait(), WAIT)
    return line


async def take_call(box: FakeBox, media: FakeMedia, line: SipLine, caller: str = "**610") -> Message:
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]), caller=caller)
    ok = await box.final()
    box.request("ACK", line)
    return ok


async def test_LN01_the_line_registers_at_the_box(fritz):
    box, _ = fritz
    line = await line_at(box)
    assert box.digest_ok
    line.stop()


async def test_LN02_a_call_is_taken_with_a_codec_of_the_offer(fritz):
    box, media = fritz
    line = await line_at(box)
    taken: asyncio.Queue = asyncio.Queue()
    line.on_call = taken.put_nowait
    ok = await take_call(box, media, line)
    assert ok.status == 200
    assert re.search(r"m=audio \d+ RTP/AVP 8\r\n", ok.body)  # PCMA, the first G.711 of the offer
    call = await asyncio.wait_for(taken.get(), WAIT)
    assert call.rtp.codec == g711.PCMA
    line.stop()


async def test_LN05_a_phone_in_the_house_may_always_call(fritz):
    box, media = fritz
    line = await line_at(box, allowed=frozenset())
    assert (await take_call(box, media, line, caller="**610")).status == 200
    line.stop()


async def test_LN06_an_allowed_number_may_call_in_any_of_its_forms(fritz):
    box, media = fritz
    assert allowed_numbers("0171 1234567\n0049-171-1234567, +49 (171) 1234567") == {"01711234567"}
    assert allowed_numbers("+43 664 1234567") == {"00436641234567"}
    line = await line_at(box)
    assert (await take_call(box, media, line, caller="01711234567")).status == 200
    line.stop()


async def test_LN07_anyone_else_hears_busy(fritz):
    box, media = fritz
    line = await line_at(box)
    taken: list = []
    line.on_call = taken.append
    port = media.transport.get_extra_info("sockname")[1]
    for n, caller in enumerate(("01719999999", "anonymous")):
        box.request("INVITE", line, call_id=f"call-{n}", body=offer(port), caller=caller)
        assert (await box.reply()).status == 486
    assert not taken and line._call is None and not line._pending
    line.stop()


async def test_LN08_the_allowed_numbers_are_set_in_the_options(hass, box, entry, monkeypatch):
    started: list[SipLine] = []

    class Line(SipLine):
        async def start(self) -> None:
            started.append(self)

    async def source_ip(hass_, target_ip):
        return LOCAL

    monkeypatch.setattr("custom_components.mira_fritz.SipLine", Line)
    monkeypatch.setattr("custom_components.mira_fritz.async_get_source_ip", source_ip)
    hass.config_entries.async_update_entry(
        entry,
        options={
            CONF_PHONEBOOKS: ["Telefonbuch"],
            CONF_LINE_USER: USER,
            CONF_LINE_PASSWORD: PASSWORD,
            CONF_LINE_ALLOWED: "0171 1234567\n+49 30 123456",
        },
    )
    await setup(hass, entry)
    assert started[0].allowed == {"01711234567", "030123456"}
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_LN09_it_rings_until_the_greeting_is_ready(fritz):
    box, media = fritz
    line = await line_at(box)
    ready = asyncio.Event()
    ringing: list = []

    async def on_ring(call):
        ringing.append(call)
        await ready.wait()

    line.on_ring = on_ring
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]), caller="01711234567")
    assert (await box.reply()).status == 180
    await asyncio.wait_for(_until(lambda: ringing), WAIT)
    assert box.inbox.empty()  # not taken while the greeting is made
    ready.set()
    assert (await box.reply()).status == 200
    line.stop()


def test_LN10_the_greeting_names_a_caller_from_outside():
    outside = Message("INVITE sip:x SIP/2.0", [("from", '"Stefan" <sip:01711234567@fritz.box>;tag=a')])
    inside = Message("INVITE sip:x SIP/2.0", [("from", '"Wohnzimmer" <sip:**610@fritz.box>;tag=b')])
    withheld = Message("INVITE sip:x SIP/2.0", [("from", "<sip:anonymous@fritz.box>;tag=c")])
    assert [caller_name(m) for m in (outside, inside, withheld)] == ["Stefan", "", ""]
    assert greeting("de", "Stefan") == "Hallo Stefan, was kann ich für dich tun?"
    assert greeting("de-DE", "") == "Hallo, was kann ich für dich tun?"
    assert greeting("en", "") == "Hello, what can I do for you?"
    assert greeting("fr", "Anne") == "Hello Anne, what can I do for you?"


async def test_LN11_the_greeting_is_spoken_first_then_the_line_listens(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    said: list[str] = []
    listening = asyncio.Event()

    async def start_conversation(self, start_message=None, preannounce=True, **kwargs):
        said.append(start_message)
        await self.async_start_conversation(SimpleNamespace(tts_token="greeting"))

    async def accept(self, audio_stream, **kwargs):
        listening.set()
        await anext(audio_stream)

    monkeypatch.setattr(LineSatellite, "async_internal_start_conversation", start_conversation)
    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    assert (await take_call(sip_box, media, line)).status == 200
    await asyncio.wait_for(listening.wait(), WAIT)
    assert said == ["Hello, what can I do for you?"]  # the test's pipeline speaks English; inside: no name
    first = await asyncio.wait_for(media.packets.get(), WAIT)
    assert len(set(first[12:])) == 1  # the greeting's even audio, not the tone's sine
    line._call.end()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def _wav(seconds: float) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x10\x00" * int(16000 * seconds))
    return out.getvalue()


class FakeStream:
    async def async_stream_result(self):
        yield _wav(0.1)


async def _line_entry(hass, entry, sip_box, accept, monkeypatch):
    """The entry with the line set up against the played box, the pipeline
    replaced by accept for the whole test."""
    hass.config_entries.async_update_entry(
        entry, options={CONF_PHONEBOOKS: ["Telefonbuch"], CONF_LINE_USER: USER, CONF_LINE_PASSWORD: PASSWORD}
    )

    async def start_line(hass_, entry_):
        return await line_at(sip_box)

    monkeypatch.setattr("custom_components.mira_fritz._start_line", start_line)
    monkeypatch.setattr(LineSatellite, "async_accept_pipeline_from_satellite", accept)
    monkeypatch.setattr("custom_components.mira_fritz.assist_satellite.tts.async_get_stream", lambda h, t: FakeStream())
    coordinator = await setup(hass, entry)
    assert er.async_get(hass).async_get_entity_id("assist_satellite", "mira_fritz", f"{entry.entry_id}_line")
    return coordinator.line


async def test_LN03_a_turn_hears_16_khz_and_answers_in_pcma(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    heard: list[bytes] = []
    turn = asyncio.Event()

    async def accept(self, audio_stream, **kwargs):
        heard.append(await anext(audio_stream))
        self.on_pipeline_event(PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "t"}}))
        self.on_pipeline_event(PipelineEvent(PipelineEventType.RUN_END))
        turn.set()

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    await take_call(sip_box, media, line)
    await asyncio.wait_for(_until(lambda: line._call is not None), WAIT)
    call = line._call
    packet = bytes([0x80, g711.PCMA]) + b"\x00\x01" + b"\x00" * 8 + g711.encode_8k(b"\x00\x10" * 320, g711.PCMA)
    rtp = (LOCAL, call.rtp.transport.get_extra_info("sockname")[1])
    # The caller speaks until the line listens (after its tone).
    while not turn.is_set():
        media.transport.sendto(packet, rtp)
        try:
            await asyncio.wait_for(turn.wait(), 0.02)
        except TimeoutError:
            pass
    assert len(heard[0]) == 640  # 20 ms at 8 kHz, as 16 kHz 16-bit
    # The tone (6 packets) and the answer (5 packets) come back as PCMA.
    sent = [await asyncio.wait_for(media.packets.get(), WAIT) for _ in range(11)]
    assert all(p[1] & 0x7F == g711.PCMA for p in sent)
    call.end()
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_LN04_hanging_up_ends_the_conversation(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    listening = asyncio.Event()

    async def accept(self, audio_stream, **kwargs):
        listening.set()
        await anext(audio_stream)  # never comes: the caller hangs up first

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    await take_call(sip_box, media, line)
    await asyncio.wait_for(listening.wait(), WAIT)
    call = line._call
    sip_box.request("BYE", line)
    assert (await sip_box.reply()).status == 200
    await asyncio.wait_for(call.ended.wait(), WAIT)
    assert line._call is None
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


STEFAN = Contact("Stefan", [{"number": "0171 1234567", "type": "mobile", "main": True}])


def _ended(hass, entry) -> list[dict]:
    """The data of every call_ended of the line's entity "Calls", as they come."""
    entity_id = er.async_get(hass).async_get_entity_id("event", DOMAIN, f"{entry.entry_id}_line-calls")
    assert entity_id
    seen: list[dict] = []

    @callback
    def changed(event) -> None:
        state = event.data["new_state"]
        if state is not None and state.attributes.get("event_type") == "call_ended":
            seen.append({k: state.attributes[k] for k in ("call_id", "direction", "reason", "seconds")})

    async_track_state_change_event(hass, [entity_id], changed)
    return seen


def _dialing(response: dict) -> str:
    """The call_id of a response of a call dialed."""
    assert response["result"] == "dialing" and re.fullmatch(r"[0-9a-f]{32}", response["call_id"])
    return response["call_id"]


def _call_out(hass, number="+49 171 1234567", conversation=False):
    return hass.async_create_task(
        hass.services.async_call(
            DOMAIN,
            "call",
            {"number": number, "message": "Das Paket ist da.", "conversation": conversation},
            blocking=True,
            return_response=True,
        )
    )


async def _answer(sip_box: FakeBox, media: FakeMedia) -> Message:
    """The box asks for the digest, then the callee's phone rings and is answered."""
    invite, addr = await sip_box.request_of("INVITE")
    assert invite.first.startswith("INVITE sip:01711234567@")  # dialed in the box's form
    challenge = ("proxy-authenticate", 'Digest realm="fritz.box", nonce="n0nce", qop="auth"')
    sip_box.respond(invite, addr, "407 Proxy Authentication Required", extra=[challenge])
    await sip_box.request_of("ACK")
    invite, addr = await sip_box.request_of("INVITE")
    assert invite.get("proxy-authorization").startswith("Digest ")
    sip_box.respond(invite, addr, "180 Ringing")
    contact = ("contact", f"<sip:callee@{LOCAL}:{sip_box.transport.get_extra_info('sockname')[1]}>")
    sip_box.respond(invite, addr, "200 OK", offer(media.transport.get_extra_info("sockname")[1]), [contact])
    ack, _ = await sip_box.request_of("ACK")
    assert ack.first.startswith("ACK sip:callee@")
    return invite


async def _unload(hass, entry) -> None:
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_LN12_only_someone_of_the_phone_book_is_called(hass, box, entry, fritz, monkeypatch):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        pass

    await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    with pytest.raises(ServiceValidationError) as err:
        await _call_out(hass, number="0172 7654321")
    assert "7654321" not in str(err.value)
    assert sip_box.inbox.empty()  # nothing dialed
    await _unload(hass, entry)


@pytest.fixture
def speaks_first(monkeypatch):
    """Home Assistant's start of a conversation as with an agent that can:
    the message's audio (0.1 s), recorded with its prompt and whether the
    line was dialing yet."""
    started: list[dict] = []

    async def start_conversation(self, start_message=None, extra_system_prompt=None, preannounce=True, **kwargs):
        started.append(
            {
                "message": start_message,
                "prompt": extra_system_prompt,
                "preannounce": preannounce,
                "dialing": self._entry.runtime_data.line.busy,
            }
        )
        self._conversation_id = "conversation-1"  # as Home Assistant's start of a conversation sets it
        await self.async_start_conversation(SimpleNamespace(tts_token="message"))

    monkeypatch.setattr(LineSatellite, "async_internal_start_conversation", start_conversation)
    monkeypatch.setattr("custom_components.mira_fritz.assist_satellite.ANSWERED_PAUSE", 0)  # 1.5 s in the spec
    return started


async def test_LN34_a_call_out_says_its_message_first_then_listens(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])
    listening = asyncio.Event()

    async def accept(self, audio_stream, **kwargs):
        listening.set()
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    task = _call_out(hass, conversation=True)
    await _answer(sip_box, media)
    _dialing(await task)
    [started] = speaks_first
    assert started["message"] == "Das Paket ist da." and not started["preannounce"] and not started["dialing"]
    assert "Stefan" in started["prompt"] and '"Das Paket ist da."' in started["prompt"]
    # The message (0.1 s: 5 packets, the even audio of the fake TTS), then the line listens.
    said = [await asyncio.wait_for(media.packets.get(), WAIT) for _ in range(5)]
    assert all(len(set(p[12:])) == 1 for p in said)
    await asyncio.wait_for(listening.wait(), WAIT)
    line._call.end()
    await _unload(hass, entry)


async def test_LN35_nothing_heard_after_the_message_hangs_up(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        self.on_pipeline_event(PipelineEvent(PipelineEventType.RUN_END))  # voice detection gave up: no answer

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    task = _call_out(hass, conversation=True)
    await _answer(sip_box, media)
    _dialing(await task)
    bye, _ = await sip_box.request_of("BYE")
    assert bye.first.startswith("BYE sip:callee@")
    await asyncio.wait_for(_until(lambda: not line.busy), WAIT)
    await _unload(hass, entry)


async def test_LN36_an_assistant_that_cannot_start_a_conversation_calls_no_one(hass, box, entry, fritz, monkeypatch):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)  # the test's pipeline: the built-in agent
    with pytest.raises(HomeAssistantError):
        await _call_out(hass)
    assert sip_box.inbox.empty() and not line.busy  # nothing dialed
    await _unload(hass, entry)


async def test_LN14_said_and_hung_up(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        self.on_pipeline_event(PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "t"}}))
        self.on_pipeline_event(PipelineEvent(PipelineEventType.RUN_END))

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    task = _call_out(hass)
    await _answer(sip_box, media)
    _dialing(await task)
    bye, _ = await sip_box.request_of("BYE")
    assert bye.first.startswith("BYE sip:callee@")
    # The message and the answer (0.1 s each: 5 packets) went out before the BYE.
    assert media.packets.qsize() == 10
    assert line._call is None
    await _unload(hass, entry)


async def test_LN15_not_answered_within_30_s(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])
    monkeypatch.setattr("custom_components.mira_fritz.sip.RING_TIMEOUT", 0.2)  # 30 s in the spec

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    task = _call_out(hass)
    invite, addr = await sip_box.request_of("INVITE")
    sip_box.respond(invite, addr, "180 Ringing")
    cancel, _ = await sip_box.request_of("CANCEL")
    assert cancel.get("cseq") == invite.get("cseq").replace("INVITE", "CANCEL")
    call_id = _dialing(await task)
    await asyncio.wait_for(_until(lambda: ended), WAIT)
    assert ended == [{"call_id": call_id, "direction": "out", "reason": "not_reached", "seconds": 0}]
    sip_box.respond(invite, addr, "487 Request Terminated")
    ack, _ = await sip_box.request_of("ACK")  # the INVITE's 487 is acknowledged
    assert ack.get("call-id") == invite.get("call-id")
    assert not line.busy
    await _unload(hass, entry)


async def test_LN16_busy_is_as_not_answered(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    task = _call_out(hass)
    invite, addr = await sip_box.request_of("INVITE")
    sip_box.respond(invite, addr, "486 Busy Here")
    await sip_box.request_of("ACK")
    _dialing(await task)
    await asyncio.wait_for(_until(lambda: not line.busy), WAIT)
    await _unload(hass, entry)


async def test_LN17_the_line_is_in_use(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])
    listening = asyncio.Event()

    async def accept(self, audio_stream, **kwargs):
        listening.set()
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    await take_call(sip_box, media, line)
    await asyncio.wait_for(listening.wait(), WAIT)
    while not sip_box.inbox.empty():
        sip_box.inbox.get_nowait()
    assert await _call_out(hass) == {"result": "line_busy"}
    assert sip_box.inbox.empty()  # nothing dialed
    line._call.end()
    await _unload(hass, entry)


@pytest.fixture
def fast_sip(monkeypatch):
    """SIP's timers shortened: T1 10 ms, so 64·T1 is 0.64 s (0.5 s and 32 s in the spec)."""
    monkeypatch.setattr("custom_components.mira_fritz.sip.T1", 0.01)
    monkeypatch.setattr("custom_components.mira_fritz.sip.T2", 0.08)


async def test_LN21_a_register_without_an_answer_is_sent_again(fritz, fast_sip):
    box, _ = fritz
    box.ignore = 1
    line = await line_at(box)
    assert box.registers == 3  # lost, sent again (then the digest's)
    assert line.state == "registered"
    line.stop()


async def test_LN22_the_box_gone_and_back(fritz, fast_sip):
    box, _ = fritz
    line = await line_at(box)
    box.ignore = -1
    line.register()  # the refresh, unanswered
    await asyncio.wait_for(_until(lambda: line.state == "lost"), WAIT)
    assert not line.registered.is_set()
    box.ignore = 0
    line.box_back()
    await asyncio.wait_for(line.registered.wait(), WAIT)
    assert line.state == "registered"
    line.stop()


async def test_LN22_the_box_back_is_told_by_a_read_and_the_call_monitor(hass, box, entry, fritz, monkeypatch):
    sip_box, _ = fritz

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    told: list[str] = []
    monkeypatch.setattr(line, "box_back", lambda: told.append("back"))
    await entry.runtime_data.async_refresh()
    entry.runtime_data.monitor_connected(True)
    assert told == ["back", "back"]
    await _unload(hass, entry)


async def test_LN23_a_refused_registration_is_a_repair(hass, box, entry, fritz, monkeypatch):
    sip_box, _ = fritz
    sip_box.refuse = True
    assert await async_setup_component(hass, "repairs", {})
    started: list[SipLine] = []
    real_start = SipLine.start

    async def start(self):
        started.append(self)
        self.box_addr = (LOCAL, sip_box.transport.get_extra_info("sockname")[1])
        self.box, self.local_ip = LOCAL, LOCAL
        await real_start(self)

    async def source_ip(hass_, target_ip):
        return LOCAL

    monkeypatch.setattr(SipLine, "start", start)
    monkeypatch.setattr("custom_components.mira_fritz.async_get_source_ip", source_ip)
    hass.config_entries.async_update_entry(
        entry, options={CONF_PHONEBOOKS: ["Telefonbuch"], CONF_LINE_USER: "wrong", CONF_LINE_PASSWORD: "wrong"}
    )
    await setup(hass, entry)
    issue_id = f"line_refused_{entry.entry_id}"
    issues = ir.async_get(hass)
    await asyncio.wait_for(_until(lambda: issues.async_get_issue(DOMAIN, issue_id) is not None), WAIT)
    # The fix saves the right user and password; the reload registers the line, and the repair goes.
    sip_box.refuse = False
    from homeassistant.components.repairs import repairs_flow_manager

    manager = repairs_flow_manager(hass)
    flow = await manager.async_init(DOMAIN, data={"issue_id": issue_id})
    assert flow["step_id"] == "credentials"
    done = await manager.async_configure(flow["flow_id"], {CONF_LINE_USER: USER, CONF_LINE_PASSWORD: PASSWORD})
    assert done["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options[CONF_LINE_USER] == USER and entry.options[CONF_PHONEBOOKS] == ["Telefonbuch"]
    await asyncio.wait_for(_until(lambda: issues.async_get_issue(DOMAIN, issue_id) is None), WAIT)
    await _unload(hass, entry)


async def test_LN24_a_taken_calls_200_ok_is_sent_again_until_the_ack(fritz, fast_sip):
    box, media = fritz
    line = await line_at(box)
    taken: asyncio.Queue = asyncio.Queue()
    line.on_call = taken.put_nowait
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]))
    assert (await box.final()).status == 200
    assert (await box.final()).status == 200  # no ACK yet: sent again
    box.request("ACK", line)
    call = await asyncio.wait_for(taken.get(), WAIT)
    assert line._call is call
    line.stop()


async def test_LN25_no_ack_at_all_gives_the_call_up(fritz, fast_sip):
    box, media = fritz
    line = await line_at(box)
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]))
    while (msg := await box.reply()).method != "BYE":
        pass
    assert msg.get("call-id") == "call-1"
    assert not line.busy
    line.stop()


async def test_LN26_a_greeting_that_fails_refuses_the_call(fritz):
    box, media = fritz
    line = await line_at(box)

    async def on_ring(call):
        raise RuntimeError("the TTS is broken")

    line.on_ring = on_ring
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]))
    assert (await box.final()).status == 503
    await asyncio.wait_for(_until(lambda: not line.busy), WAIT)
    line.stop()


async def test_LN27_a_conversation_that_fails_hangs_up(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz

    async def accept(self, audio_stream, **kwargs):
        raise RuntimeError("the pipeline is gone")

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    await take_call(sip_box, media, line)
    bye, _ = await sip_box.request_of("BYE")
    assert bye.get("call-id") == "call-1"
    assert bye.first.startswith("BYE sip:**610@")  # to the caller's Contact, or its From
    await asyncio.wait_for(_until(lambda: not line.busy), WAIT)
    await _unload(hass, entry)


async def _ringing_line(box: FakeBox, media: FakeMedia):
    """A line whose call rings until the test lets the greeting be ready."""
    line = await line_at(box)
    ready, rang = asyncio.Event(), asyncio.Event()
    stopped: list[bool] = []

    async def on_ring(call):
        rang.set()
        try:
            await ready.wait()
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    line.on_ring = on_ring
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]))
    assert (await box.reply()).status == 180
    await asyncio.wait_for(rang.wait(), WAIT)
    return line, ready, stopped


async def test_LN28_a_second_call_while_one_rings_is_busy(fritz):
    box, media = fritz
    line, ready, _ = await _ringing_line(box, media)
    box.request("INVITE", line, call_id="call-2", body=offer(media.transport.get_extra_info("sockname")[1]))
    busy = await box.reply()
    assert (busy.status, busy.get("call-id")) == (486, "call-2")
    ready.set()
    assert (await box.final()).status == 200
    line.stop()


async def test_LN29_a_call_cancelled_while_it_rings_is_not_taken(fritz):
    box, media = fritz
    line, _, stopped = await _ringing_line(box, media)
    box.request("CANCEL", line)
    answers = {(await box.reply()).first for _ in range(2)}
    assert answers == {"SIP/2.0 200 OK", "SIP/2.0 487 Request Terminated"}
    await asyncio.wait_for(_until(lambda: not line.busy), WAIT)
    assert stopped == [True]  # the greeting was stopped
    line.stop()


def _reinvite(box: FakeBox, line: SipLine, to: str, body: str) -> None:
    """A re-INVITE of the box in call-1: `to` with the line's tag."""
    head = [
        ("via", f"SIP/2.0/UDP {LOCAL}:{box.transport.get_extra_info('sockname')[1]};branch=z9hG4bKre"),
        ("from", "<sip:**610@fritz.box>;tag=caller"),
        ("to", to),
        ("call-id", "call-1"),
        ("cseq", "2 INVITE"),
        ("content-type", "application/sdp"),
    ]
    box.transport.sendto(Message(f"INVITE sip:{USER}@{LOCAL}:{line.port} SIP/2.0", head, body).encode(), (LOCAL, line.port))


async def test_LN30_a_reinvite_moves_the_calls_audio(fritz):
    box, media = fritz
    line = await line_at(box)
    taken: asyncio.Queue = asyncio.Queue()
    line.on_call = taken.put_nowait
    ok = await take_call(box, media, line)
    call = await asyncio.wait_for(taken.get(), WAIT)
    loop = asyncio.get_running_loop()
    _, moved = await loop.create_datagram_endpoint(FakeMedia, local_addr=(LOCAL, 0))
    port = moved.transport.get_extra_info("sockname")[1]
    to = ok.get("to")  # with the line's tag: a re-INVITE in the call

    def reinvite(body):
        _reinvite(box, line, to, body)

    reinvite(f"v=0\r\nc=IN IP4 {LOCAL}\r\nm=audio {port} RTP/AVP 0\r\n")
    ok = await box.final()
    assert ok.status == 200 and re.search(r"m=audio \d+ RTP/AVP 0\r\n", ok.body)
    await call.rtp.play(b"\x00\x10" * 320)  # 20 ms
    packet = await asyncio.wait_for(moved.packets.get(), WAIT)
    assert packet[1] & 0x7F == g711.PCMU
    reinvite(f"v=0\r\nc=IN IP4 {LOCAL}\r\nm=audio {port} RTP/AVP 18\r\n")  # G.729 only
    assert (await box.final()).status == 488
    assert call.rtp.codec == g711.PCMU and line._call is call
    moved.transport.close()
    line.stop()


async def test_LN31_a_call_outs_200_ok_again_is_acknowledged_again(fritz):
    box, media = fritz
    line = await line_at(box)
    task = asyncio.get_running_loop().create_task(line.dial("01711234567", "Stefan"))
    invite, addr = await box.request_of("INVITE")
    answer = offer(media.transport.get_extra_info("sockname")[1])
    box.respond(invite, addr, "200 OK", answer, [("contact", f"<sip:callee@{LOCAL}:5060>")])
    await box.request_of("ACK")
    assert await asyncio.wait_for(task, WAIT) is not None
    box.respond(invite, addr, "200 OK", answer, [("contact", f"<sip:callee@{LOCAL}:5060>")])
    ack, _ = await box.request_of("ACK")
    assert ack.get("cseq") == invite.get("cseq").replace("INVITE", "ACK")
    line.stop()


async def test_LN32_unloading_while_dialing_cancels_the_call_out(fritz):
    box, _ = fritz
    line = await line_at(box)
    task = asyncio.get_running_loop().create_task(line.dial("01711234567", "Stefan"))
    invite, addr = await box.request_of("INVITE")
    box.respond(invite, addr, "180 Ringing")
    line.stop()
    cancel, _ = await box.request_of("CANCEL")
    assert cancel.get("call-id") == invite.get("call-id")
    assert await asyncio.wait_for(task, WAIT) is None


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.01)


async def test_LN33_the_time_granted_is_that_of_the_lines_own_binding(fritz):
    box, _ = fritz
    box.older = f"<sip:{USER}@{LOCAL}:1>;expires=7"  # the old process's port
    line = await line_at(box)
    # The refresh at half of its own 1800 s, not of the older binding's 7 s.
    assert line._refresh.when() - asyncio.get_running_loop().time() > 800
    line.stop()


async def test_LN37_held_the_line_stops_listening_taken_back_it_listens_again(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    turns: list[asyncio.Event] = []

    async def accept(self, audio_stream, **kwargs):
        turns.append(asyncio.Event())
        # As Home Assistant's: the pipeline runs as a task, which a hold stops.
        self._pipeline_task = asyncio.get_running_loop().create_future()
        try:
            await self._pipeline_task
        finally:
            self._pipeline_task = None

    said: list[str] = []

    async def announcement(self, message, media_id, preannounce_media_id=None):
        said.append(message)
        return SimpleNamespace(tts_token="back")

    monkeypatch.setattr(LineSatellite, "_resolve_announcement_media_id", announcement)
    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    satellite = entry.runtime_data.satellite
    ok = await take_call(sip_box, media, line)
    await asyncio.wait_for(_until(lambda: len(turns) == 1 and satellite._listening), WAIT)
    port = media.transport.get_extra_info("sockname")[1]
    _reinvite(sip_box, line, ok.get("to"), f"v=0\r\nc=IN IP4 {LOCAL}\r\nm=audio {port} RTP/AVP 8\r\na=sendonly\r\n")
    assert (await sip_box.final()).status == 200
    await asyncio.wait_for(_until(lambda: not satellite._listening), WAIT)
    assert line._call.held and len(turns) == 1  # the turn ended, none begun while held
    while not media.packets.empty():
        media.packets.get_nowait()
    _reinvite(sip_box, line, ok.get("to"), f"v=0\r\nc=IN IP4 {LOCAL}\r\nm=audio {port} RTP/AVP 8\r\na=sendrecv\r\n")
    assert (await sip_box.final()).status == 200
    await asyncio.wait_for(_until(lambda: len(turns) == 2), WAIT)
    # The sentence, made while held (0.1 s: 5 packets, the fake TTS's even audio), before the new turn.
    assert said == ["There you are again."]  # the test's pipeline speaks English
    back = [await asyncio.wait_for(media.packets.get(), WAIT) for _ in range(5)]
    assert all(len(set(p[12:])) == 1 for p in back)
    line._call.end()
    await _unload(hass, entry)


async def test_LN38_home_assistant_stopping_cancels_a_call_out(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    task = _call_out(hass)
    invite, addr = await sip_box.request_of("INVITE")
    sip_box.respond(invite, addr, "180 Ringing")
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    cancel, _ = await sip_box.request_of("CANCEL")
    assert cancel.get("call-id") == invite.get("call-id")
    _dialing(await task)
    await asyncio.wait_for(_until(lambda: ended), WAIT)
    assert ended[0]["reason"] == "not_reached"
    assert line._stopped
    await _unload(hass, entry)  # stopping again does nothing


async def test_LN39_stopping_hangs_up_a_call_on_the_line(fritz):
    box, media = fritz
    line = await line_at(box)
    taken: asyncio.Queue = asyncio.Queue()
    line.on_call = taken.put_nowait
    await take_call(box, media, line)
    call = await asyncio.wait_for(taken.get(), WAIT)
    line.stop()
    bye, _ = await box.request_of("BYE")
    assert bye.get("call-id") == "call-1" and bye.first.startswith("BYE sip:**610@")
    assert call.ended.is_set()


async def test_LN40_stopping_refuses_a_call_that_rings(fritz):
    box, media = fritz
    line, _ready, stopped = await _ringing_line(box, media)
    line.stop()
    assert (await box.final()).status == 503
    await asyncio.wait_for(_until(lambda: stopped), WAIT)  # the greeting stopped


async def test_LN41_the_response_comes_when_dialed(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    task = _call_out(hass)
    await sip_box.request_of("INVITE")
    # Answered before the box has answered the INVITE at all.
    response = await asyncio.wait_for(task, WAIT)
    _dialing(response)
    assert response["conversation_id"] == "conversation-1" and line.busy
    line.stop()
    await _unload(hass, entry)


async def test_LN42_the_callee_hangs_up_one_call_ended_without_number_or_name(
    hass, box, entry, fritz, monkeypatch, speaks_first
):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    task = _call_out(hass, conversation=True)
    invite = await _answer(sip_box, media)
    call_id = _dialing(await task)
    sip_box.request("BYE", line, call_id=invite.get("call-id"))
    await asyncio.wait_for(_until(lambda: ended and not line.busy), WAIT)
    assert ended == [{"call_id": call_id, "direction": "out", "reason": "hung_up", "seconds": 0}]
    state = hass.states.get(er.async_get(hass).async_get_entity_id("event", DOMAIN, f"{entry.entry_id}_line-calls"))
    assert "1711234567" not in str(state.attributes) and "Stefan" not in str(state.attributes)
    await _unload(hass, entry)
    assert len(ended) == 1  # once, also when the line stops after


async def test_LN43_the_lines_own_hang_ups_name_their_reason(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, media = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])
    answer = {"now": False}

    async def accept(self, audio_stream, **kwargs):
        if answer["now"]:
            self.on_pipeline_event(PipelineEvent(PipelineEventType.TTS_END, {"tts_output": {"token": "t"}}))
        self.on_pipeline_event(PipelineEvent(PipelineEventType.RUN_END))

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    task = _call_out(hass, conversation=True)  # nothing said after the message
    await _answer(sip_box, media)
    await task
    await sip_box.request_of("BYE")
    await asyncio.wait_for(_until(lambda: len(ended) == 1 and not line.busy), WAIT)
    answer["now"] = True
    task = _call_out(hass)  # an answer, without a conversation
    await _answer(sip_box, media)
    await task
    await sip_box.request_of("BYE")
    await asyncio.wait_for(_until(lambda: len(ended) == 2), WAIT)
    assert [e["reason"] for e in ended] == ["silence", "done"]
    await _unload(hass, entry)


async def test_LN44_a_call_taken_ends_with_its_own_call_id(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz
    fail = {"now": False}

    async def accept(self, audio_stream, **kwargs):
        if fail["now"]:
            raise RuntimeError("the pipeline is gone")
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    await take_call(sip_box, media, line)
    await asyncio.wait_for(_until(lambda: line._call is not None), WAIT)
    sip_box.request("BYE", line)
    await asyncio.wait_for(_until(lambda: ended and not line.busy), WAIT)
    fail["now"] = True
    while not sip_box.inbox.empty():
        sip_box.inbox.get_nowait()  # the 200 OK to the BYE
    await take_call(sip_box, media, line)
    await sip_box.request_of("BYE")
    await asyncio.wait_for(_until(lambda: len(ended) == 2), WAIT)
    assert [(e["direction"], e["reason"]) for e in ended] == [("in", "hung_up"), ("in", "failed")]
    assert all(re.fullmatch(r"[0-9a-f]{32}", e["call_id"]) for e in ended) and ended[0]["call_id"] != ended[1]["call_id"]
    await _unload(hass, entry)


async def test_LN45_stopping_ends_a_call_with_reason_stopped(hass, box, entry, fritz, monkeypatch):
    sip_box, media = fritz

    async def accept(self, audio_stream, **kwargs):
        await anext(audio_stream)

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    await take_call(sip_box, media, line)
    await asyncio.wait_for(_until(lambda: line._call is not None), WAIT)
    await _unload(hass, entry)
    assert [e["reason"] for e in ended] == ["stopped"]


async def test_LN46_a_call_out_not_reached_ends_with_not_reached(hass, box, entry, fritz, monkeypatch, speaks_first):
    sip_box, _ = fritz
    box.books[0] = ("Telefonbuch", [STEFAN])

    async def accept(self, audio_stream, **kwargs):
        pass

    line = await _line_entry(hass, entry, sip_box, accept, monkeypatch)
    ended = _ended(hass, entry)
    task = _call_out(hass)
    invite, addr = await sip_box.request_of("INVITE")
    sip_box.respond(invite, addr, "486 Busy Here")
    call_id = _dialing(await task)
    await asyncio.wait_for(_until(lambda: ended and not line.busy), WAIT)
    assert ended == [{"call_id": call_id, "direction": "out", "reason": "not_reached", "seconds": 0}]
    await _unload(hass, entry)
