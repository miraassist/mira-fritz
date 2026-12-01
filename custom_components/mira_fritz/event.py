"""A new message or a missed call as an event, for automations; and the end
of a call on the line (docs/spec/line.md, The end of a call)."""

from __future__ import annotations

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .assist_satellite import line_device
from .const import EVENT_CALL_ENDED, EVENT_MISSED_CALL, EVENT_NEW_MESSAGE
from .coordinator import FritzConfigEntry
from .entity import FritzEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: FritzConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    entities: list[EventEntity] = [CallEvents(entry.runtime_data, "calls")]
    if entry.runtime_data.line is not None:
        entities.append(LineCalls(entry))
    async_add_entities(entities)


class CallEvents(FritzEntity, EventEntity):
    _attr_event_types = [EVENT_NEW_MESSAGE, EVENT_MISSED_CALL]

    @callback
    def _handle_coordinator_update(self) -> None:
        for event_type, data in self.coordinator.fresh:
            self._trigger_event(event_type, data)
        super()._handle_coordinator_update()


class LineCalls(EventEntity):
    """The end of every call dialed or taken on the line, once (line.md,
    decisions 34 to 39): its id, direction, reason and length; no number, no
    name, as they would go into the logbook."""

    _attr_has_entity_name = True
    _attr_translation_key = "line_calls"
    _attr_event_types = [EVENT_CALL_ENDED]

    def __init__(self, entry: FritzConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_line-calls"
        self._attr_device_info = line_device(entry)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._entry.runtime_data.line.on_ended = self._ended

    async def async_will_remove_from_hass(self) -> None:
        self._entry.runtime_data.line.on_ended = lambda _call: None
        await super().async_will_remove_from_hass()

    @callback
    def _ended(self, data: dict[str, str | int]) -> None:
        self._trigger_event(EVENT_CALL_ENDED, data)
        self.async_write_ha_state()
