"""Which Assist pipeline answers the phone line (docs/spec/line.md):
Home Assistant's own pipeline select."""

from __future__ import annotations

from homeassistant.components.assist_pipeline import AssistPipelineSelect
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .assist_satellite import line_device
from .const import DOMAIN
from .coordinator import FritzConfigEntry


async def async_setup_entry(
    hass: HomeAssistant, entry: FritzConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    if entry.runtime_data.line is not None:
        select = AssistPipelineSelect(hass, DOMAIN, f"{entry.entry_id}_line")
        select._attr_device_info = line_device(entry)
        select._attr_has_entity_name = True
        async_add_entities([select])
