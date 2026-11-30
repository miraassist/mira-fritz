"""The phone line (docs/spec/line.md, step 1): a FRITZ!Box played over UDP on
localhost registers the line, calls it, speaks into it and hangs up."""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import wave

from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.mira_fritz import g711
from custom_components.mira_fritz.assist_satellite import LineSatellite
from custom_components.mira_fritz.const import CONF_LINE_PASSWORD, CONF_LINE_USER, CONF_PHONEBOOKS
from custom_components.mira_fritz.sip import Message, SipLine

from .conftest import setup

LOCAL = "127.0.0.1"
USER, PASSWORD = "mira620", "geheim"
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

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data, addr) -> None:
        msg = Message.parse(data)
        if msg.method == "REGISTER":
            self._register(msg, addr)
        else:
            self.inbox.put_nowait((msg, addr))

    def _register(self, msg: Message, addr) -> None:
        head = [("via", msg.get("via")), ("from", msg.get("from")), ("to", msg.get("to") + ";tag=box")]
        head += [("call-id", msg.get("call-id")), ("cseq", msg.get("cseq"))]
        auth = msg.get("authorization")
        if not auth:
            head.append(("www-authenticate", 'Digest realm="fritz.box", nonce="n0nce", qop="auth"'))
            self.transport.sendto(Message("SIP/2.0 401 Unauthorized", head).encode(), addr)
            return
        p = dict(re.findall(r'(\w+)="?([^",]*)"?', auth))
        ha1, ha2 = md5(f"{USER}:fritz.box:{PASSWORD}"), md5(f"REGISTER:{p['uri']}")
        self.digest_ok = p["response"] == md5(f"{ha1}:n0nce:{p['nc']}:{p['cnonce']}:auth:{ha2}")
        head.append(("contact", msg.get("contact") + ";expires=1800"))
        self.transport.sendto(Message("SIP/2.0 200 OK", head).encode(), addr)

    def request(self, method: str, line: SipLine, call_id: str = "call-1", body: str = "") -> None:
        head = [
            ("via", f"SIP/2.0/UDP {LOCAL}:{self.transport.get_extra_info('sockname')[1]};branch=z9hG4bK{method}"),
            ("from", "<sip:**610@fritz.box>;tag=caller"),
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


async def line_at(box: FakeBox) -> SipLine:
    line = SipLine(LOCAL, USER, PASSWORD, LOCAL, box_port=box.transport.get_extra_info("sockname")[1])
    await line.start()
    await asyncio.wait_for(line.registered.wait(), WAIT)
    return line


async def take_call(box: FakeBox, media: FakeMedia, line: SipLine) -> Message:
    box.request("INVITE", line, body=offer(media.transport.get_extra_info("sockname")[1]))
    ok = await box.reply()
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


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.01)
