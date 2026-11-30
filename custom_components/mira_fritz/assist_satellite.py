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
from .sip import Call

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

    @property
    def pipeline_entity_id(self) -> str | None:
        return er.async_get(self.hass).async_get_entity_id("select", DOMAIN, f"{self._entry.entry_id}_line-pipeline")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._entry.runtime_data.line.on_call = self._call_taken
        self._entry.runtime_data.line.on_ring = self._ringing

    async def async_will_remove_from_hass(self) -> None:
        self._entry.runtime_data.line.on_call = lambda _call: None
        self._entry.runtime_data.line.on_ring = _no_greeting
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

    @callback
    def _call_taken(self, call: Call) -> None:
        self._call = call
        self._task = self._entry.async_create_background_task(self.hass, self._converse(call), "mira_fritz line")
        call.on_end.append(self._hung_up)

    @callback
    def _hung_up(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None
        self._call = None

    async def _converse(self, call: Call) -> None:
        first, self._greeting = self._greeting, None
        while not call.ended.is_set():
            heard: asyncio.Queue[bytes] = asyncio.Queue()
            call.rtp.heard = lambda pcm: None  # nothing while the greeting or the tone plays
            audio = first or TONE
            # When each sound starts and ends, to see in the log what the caller hears when (line.md, Real time).
            _LOGGER.debug("%s: %.1f s, sending", "greeting" if first else "tone", _seconds(audio))
            await call.rtp.play(audio)
            first = None
            _LOGGER.debug("listening")
            call.rtp.heard = heard.put_nowait
            self._turn_done.clear()
            self._speaking = False
            await self.async_accept_pipeline_from_satellite(audio_stream=_stream(heard))
            await self._turn_done.wait()
            call.rtp.heard = lambda pcm: None

    def on_pipeline_event(self, event: PipelineEvent) -> None:
        if event.type in (PipelineEventType.TTS_END, PipelineEventType.RUN_END):
            _LOGGER.debug("pipeline %s (speaking: %s)", event.type, self._speaking)
        if event.type is PipelineEventType.TTS_END:
            output = (event.data or {}).get("tts_output") or {}
            stream = tts.async_get_stream(self.hass, output["token"]) if output.get("token") else None
            if stream is not None and self._call is not None:
                self._speaking = True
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
