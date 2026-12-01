"""The repair of a refused registration of the phone line (docs/spec/line.md,
decision 18): its fix asks for the IP phone's user name and password and saves
them in the options, which reloads the line."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import CONF_LINE_PASSWORD, CONF_LINE_USER


class LineRefusedFlow(RepairsFlow):
    def __init__(self, entry_id: str) -> None:
        self._entry_id = entry_id

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        # Home Assistant starts a fix with the issue's data here, not with an answer.
        return await self.async_step_credentials()

    async def async_step_credentials(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        entry = self.hass.config_entries.async_get_entry(self._entry_id)
        if entry is None:
            return self.async_abort(reason="entry_gone")
        if user_input is not None:
            # Saving the options reloads the entry, and with it the line.
            self.hass.config_entries.async_update_entry(entry, options={**entry.options, **user_input})
            return self.async_create_entry(data={})
        schema = vol.Schema(
            {
                vol.Required(CONF_LINE_USER, default=entry.options.get(CONF_LINE_USER, "")): str,
                vol.Required(CONF_LINE_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )
        return self.async_show_form(step_id="credentials", data_schema=schema)


async def async_create_fix_flow(hass: HomeAssistant, issue_id: str, data: dict[str, Any] | None) -> RepairsFlow:
    return LineRefusedFlow((data or {})["entry_id"])
