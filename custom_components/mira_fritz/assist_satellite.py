"""The phone line as an Assist satellite (docs/spec/line.md): each call rings
while its greeting is made, is greeted, then runs the satellite's pipeline on
the caller's voice and speaks the answer into the call, turn after turn, until
the caller hangs up."""

from __future__ import annotations

import asyncio
from array import array
from collections.abc import AsyncIterator
import io
import logging
import math
import sys
import uuid
import wave

from homeassistant.components import tts
from homeassistant.components.assist_pipeline import PipelineEvent, PipelineEventType, async_get_pipeline
from homeassistant.components.assist_satellite import (
    AssistSatelliteAnnouncement,
    AssistSatelliteConfiguration,
    AssistSatelliteEntity,
    AssistSatelliteEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import FritzConfigEntry
from .sip import Call, ended

_LOGGER = logging.getLogger(__name__)


def line_device(entry: FritzConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}_line")},
        translation_key="line",
        manufacturer="Mira",
        via_device=(DOMAIN, entry.entry_id),
    )


def _tone() -> bytes:
    """"Speak now": 120 ms of 440 Hz at 16 kHz."""
    samples = array("h", (int(6000 * math.sin(2 * math.pi * 440 * i / 16000)) for i in range(1920)))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


TONE = _tone()

# What the line says when it takes a call, in the pipeline's language
# (line.md, Ringing and greeting); {name} with a space before it, or nothing.
GREETINGS = {
    "de": "Hallo{name}, was kann ich für dich tun?",
    "en": "Hello{name}, what can I do for you?",
}

# What the line says when a held call is taken back (line.md, decision 32).
BACK = {
    "de": "Da bist du ja wieder.",
    "en": "There you are again.",
}


# What the conversation agent is told of a call out (line.md, Calling out, decisions 27 and 28):
# the line has said the message as soon as the call was answered; a mailbox played its greeting over it.
CALL_OUT = (
    'You called {name} on the phone, and when they answered you said: "{message}"\n'
    "What you hear next is them, or the end of their mailbox's greeting: answer to it. If it is a mailbox, "
    "say the message again, briefly. Promise nothing you cannot do yourself, such as calling back. {end}"
)
# The pause between a call out's being answered and its message (line.md, decision 30): no signal
# tells when the callee can hear; a mobile network sends audio already while it rings.
ANSWERED_PAUSE = 1.5

CALL_OUT_END = {
    False: "The line hangs up after your answer, so say everything in it.",
    True: "The call goes on until they hang up.",
}


def back(language: str) -> str:
    """What is said when a held call is taken back, in the language as the greeting."""
    return BACK.get(language[:2].lower(), BACK["en"])


def greeting(language: str, name: str) -> str:
    """The greeting in the language (German or English, by its first two
    letters; English for any other), with the caller's name when there is one."""
    text = GREETINGS.get(language[:2].lower(), GREETINGS["en"])
    return text.format(name=f" {name}" if name else "")


async def async_setup_entry(
    hass: HomeAssistant, entry: FritzConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if entry.runtime_data.line is not None:
        async_add_entities([LineSatellite(entry)])


class LineSatellite(AssistSatelliteEntity):
    """The satellite behind the box's IP phone."""

    entity_description = AssistSatelliteEntityDescription(key="assist_satellite")
    _attr_has_entity_name = True
    _attr_name = None
    _attr_icon = "mdi:phone-in-talk"

    def __init__(self, entry: FritzConfigEntry) -> None:
        super().__init__()
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_line"
        self._attr_device_info = line_device(entry)
        self._attr_tts_options = {
            tts.ATTR_PREFERRED_FORMAT: "wav",
            tts.ATTR_PREFERRED_SAMPLE_RATE: 16000,
            tts.ATTR_PREFERRED_SAMPLE_CHANNELS: 1,
            tts.ATTR_PREFERRED_SAMPLE_BYTES: 2,
        }
        self._call: Call | None = None
        self._task: asyncio.Task | None = None
        self._turn_done = asyncio.Event()
        self._speaking = False
        self._greeting: bytes | None = None
        self._answered = False
        self._listening = False
        self._back: asyncio.Task[bytes | None] | None = None

    @property
    def pipeline_entity_id(self) -> str | None:
        return er.async_get(self.hass).async_get_entity_id("select", DOMAIN, f"{self._entry.entry_id}_line-pipeline")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._entry.runtime_data.line.on_call = self._call_taken
        self._entry.runtime_data.line.on_ring = self._ringing
        self._entry.runtime_data.satellite = self

    async def async_will_remove_from_hass(self) -> None:
        self._entry.runtime_data.line.on_call = lambda _call: None
        self._entry.runtime_data.line.on_ring = _no_greeting
        self._entry.runtime_data.satellite = None
        await super().async_will_remove_from_hass()

    @callback
    def async_get_configuration(self) -> AssistSatelliteConfiguration:
        raise NotImplementedError

    async def async_set_configuration(self, config: AssistSatelliteConfiguration) -> None:
        raise NotImplementedError

    async def _ringing(self, call: Call) -> None:
        """While it rings: the greeting, made by Home Assistant's own start of a
        conversation, so the conversation agent knows it has greeted."""
        self._greeting = None
        language = async_get_pipeline(self.hass, self._resolve_pipeline()).language
        try:
            await self.async_internal_start_conversation(start_message=greeting(language, call.name), preannounce=False)
        except HomeAssistantError as err:
            # The built-in agent cannot start a conversation: then the tone, as before.
            _LOGGER.info("no greeting: %s", err)

    async def async_start_conversation(self, start_announcement: AssistSatelliteAnnouncement) -> None:
        """Keeps the greeting's audio for the call about to be taken."""
        token = start_announcement.tts_token
        stream = tts.async_get_stream(self.hass, token) if token else None
        if stream is not None:
            self._greeting = await _pcm(stream)

    async def async_call_out(self, number: str, name: str, message: str, conversation: bool) -> dict[str, str]:
        """Calls someone of the phone book (line.md, Calling out): `dialing`
        as soon as it is dialed, with the call's id and its conversation's;
        its end, whatever it is, comes as `call_ended` (step 10). `line_busy`
        when the line is in use. The message is made before dialing, by Home
        Assistant's own start of a conversation (decision 27); its error fails
        the action."""
        line = self._entry.runtime_data.line
        if line.busy:
            return {"result": "line_busy"}
        self._greeting = None
        await self.async_internal_start_conversation(
            start_message=message,
            extra_system_prompt=CALL_OUT.format(name=name, message=message, end=CALL_OUT_END[conversation]),
            preannounce=False,
        )
        said, self._greeting = self._greeting, None
        conversation_id = self._conversation_id
        if line.busy:
            return {"result": "line_busy"}  # a call came in while the message was made
        call_id = uuid.uuid4().hex
        # Started at once (eagerly), so the line is busy before the action answers.
        self._task = self._entry.async_create_background_task(
            self.hass, self._dial(number, name, call_id, said, conversation), "mira_fritz call out"
        )
        return {"result": "dialing", "call_id": call_id, "conversation_id": conversation_id}

    async def _dial(self, number: str, name: str, call_id: str, said: bytes | None, conversation: bool) -> None:
        """Dials, then talks; a call not reached ends here (decision 36)."""
        line = self._entry.runtime_data.line
        try:
            call = await line.dial(number, name, call_id)
        except Exception:
            _LOGGER.exception("dialing failed")
            line.on_ended(ended(call_id, "out", "failed", 0))
            return
        if call is None:
            line.on_ended(ended(call_id, "out", "not_reached", 0))
            return
        self._call = call
        call.on_end.append(self._hung_up)
        call.on_hold = lambda held: self._held(call, held)
        await self._converse_out(call, said, conversation)

    async def _converse_out(self, call: Call, said: bytes | None, conversation: bool) -> None:
        await self._hanging_up_on_error(call, self._talk_out(call, said, conversation))

    async def _talk_out(self, call: Call, said: bytes | None, conversation: bool) -> None:
        """Says the message, then listens; hangs up when nothing was heard
        (decision 29) and, without a conversation, after the first answer;
        else turns until they hang up."""
        line = self._entry.runtime_data.line
        await asyncio.sleep(ANSWERED_PAUSE)
        answered = await self._turn(call, said, "message")
        if not answered and not call.held:
            _LOGGER.info("nothing heard after the message; hanging up")
            line.hang_up(call, "silence")
            return
        if not conversation:
            line.hang_up(call, "done")
            return
        await self._go_on(call)

    @callback
    def _call_taken(self, call: Call) -> None:
        self._call = call
        self._task = self._entry.async_create_background_task(self.hass, self._converse(call), "mira_fritz line")
        call.on_end.append(self._hung_up)
        call.on_hold = lambda held: self._held(call, held)

    @callback
    def _held(self, call: Call, held: bool) -> None:
        """Held, the line stops listening: the turn being heard ends without
        an answer, one being spoken is finished. Taken back, the next turn
        starts (line.md, decision 31)."""
        if held:
            call.rtp.heard = lambda pcm: None
            if self._listening and not self._speaking:
                self._entry.async_create_background_task(
                    self.hass, self._cancel_running_pipeline(), "mira_fritz hold"
                )
            # What is said when it is taken back, made while it is held (decision 32).
            self._back = self._entry.async_create_background_task(self.hass, self._make_back(), "mira_fritz back")

    async def _make_back(self) -> bytes | None:
        """The audio of the sentence for taking back, with the pipeline's TTS
        as Home Assistant makes an announcement's; None where it cannot."""
        language = async_get_pipeline(self.hass, self._resolve_pipeline()).language
        try:
            announcement = await self._resolve_announcement_media_id(back(language), None)
        except HomeAssistantError as err:
            _LOGGER.info("no sentence for taking back: %s", err)
            return None
        stream = tts.async_get_stream(self.hass, announcement.tts_token) if announcement.tts_token else None
        return await _pcm(stream) if stream is not None else None

    @callback
    def _hung_up(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        self._call = None

    async def _converse(self, call: Call) -> None:
        await self._hanging_up_on_error(call, self._talk(call))

    async def _hanging_up_on_error(self, call: Call, talk) -> None:
        """A conversation that fails hangs up instead of falling silent (line.md, decision 20)."""
        try:
            await talk
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("the conversation on the line failed; hanging up")
            self._entry.runtime_data.line.hang_up(call, "failed")

    async def _talk(self, call: Call) -> None:
        first, self._greeting = self._greeting, None
        await self._turn(call, first or TONE, "greeting" if first else "tone")
        await self._go_on(call)

    async def _go_on(self, call: Call) -> None:
        """Turn after turn until the call ends, none while it is held; taken
        back, the first with the sentence for it (or the tone)."""
        while not call.ended.is_set():
            if not call.held:
                await self._turn(call, TONE)
                continue
            await call.taken.wait()
            said = await self._back if self._back else None
            await self._turn(call, said or TONE, "back" if said else "tone")

    async def _turn(self, call: Call, sound: bytes | None, what: str = "tone") -> bool:
        """One turn: the sound (greeting or tone; none to listen at once),
        the caller's voice into the pipeline, the answer into the call.
        Whether an answer was spoken."""
        heard: asyncio.Queue[bytes] = asyncio.Queue()
        call.rtp.heard = lambda pcm: None  # nothing while the greeting or the tone plays
        if sound:
            # When each sound starts and ends, to see in the log what the caller hears when (line.md, Real time).
            _LOGGER.debug("%s: %.1f s, sending", what, _seconds(sound))
            await call.rtp.play(sound)
        if call.held:
            return False  # held while the sound played: a new turn when taken back
        _LOGGER.debug("listening")
        call.rtp.heard = heard.put_nowait
        self._turn_done.clear()
        self._speaking = False
        self._answered = False
        self._listening = True
        try:
            await self.async_accept_pipeline_from_satellite(audio_stream=_stream(heard))
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if not call.held or (current is not None and current.cancelling()):
                raise
            return False  # held: the pipeline was stopped, the turn ends without an answer
        finally:
            self._listening = False
        await self._turn_done.wait()
        call.rtp.heard = lambda pcm: None
        return self._answered

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        if event.type in (PipelineEventType.TTS_END, PipelineEventType.RUN_END):
            _LOGGER.debug("pipeline %s (speaking: %s)", event.type, self._speaking)
        if event.type is PipelineEventType.TTS_END:
            output = (event.data or {}).get("tts_output") or {}
            stream = tts.async_get_stream(self.hass, output["token"]) if output.get("token") else None
            if stream is not None and self._call is not None:
                self._speaking = True
                self._answered = True
                self._entry.async_create_background_task(self.hass, self._speak(self._call, stream), "mira_fritz tts")
        elif event.type is PipelineEventType.ERROR:
            _LOGGER.info("the line's pipeline ended with %s", (event.data or {}).get("code"))
        elif event.type is PipelineEventType.RUN_END and not self._speaking:
            self._turn_done.set()

    async def _speak(self, call: Call, stream: tts.ResultStream) -> None:
        try:
            pcm = await _pcm(stream)
            _LOGGER.debug("answer: %.1f s, sending", _seconds(pcm))
            await call.rtp.play(pcm)
            _LOGGER.debug("answer sent")
        finally:
            self._speaking = False
            self.tts_response_finished()
            self._turn_done.set()


async def _no_greeting(_call: Call) -> None:
    """Without the satellite a call is taken at once."""


def _seconds(pcm16k: bytes) -> float:
    return len(pcm16k) / 32000


async def _pcm(stream: tts.ResultStream) -> bytes:
    """The audio of a TTS result (WAV, 16 kHz, as tts_options ask for)."""
    data = b"".join([chunk async for chunk in stream.async_stream_result()])
    with wave.open(io.BytesIO(data), "rb") as wav:
        return wav.readframes(wav.getnframes())


async def _stream(heard: asyncio.Queue[bytes]) -> AsyncIterator[bytes]:
    while True:
        yield await heard.get()
