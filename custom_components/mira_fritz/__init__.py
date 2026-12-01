"""Mira FRITZ!Box: a FRITZ!Box's phone book, answering machines and missed
calls in Home Assistant (docs/spec/fritz.md); and an IP phone at the box that
answers with Assist (docs/spec/line.md)."""

from __future__ import annotations

import asyncio
import socket

from homeassistant.components.network import async_get_source_ip
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .box import Box
from .callmonitor import CallMonitor
from .const import CONF_LINE_ALLOWED, CONF_LINE_PASSWORD, CONF_LINE_USER, DOMAIN
from .coordinator import FritzConfigEntry, FritzCoordinator
from .media_source import MessageView
from .services import async_register_services
from .sip import SipLine, allowed_numbers

PLATFORMS = [Platform.ASSIST_SATELLITE, Platform.EVENT, Platform.SELECT, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_register_services(hass)
    hass.http.register_view(MessageView(hass))
    return True


async def async_setup_entry(hass: HomeAssistant, entry: FritzConfigEntry) -> bool:
    box = Box(entry.data[CONF_HOST], entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD])
    coordinator = FritzCoordinator(hass, entry, box)
    await coordinator.async_load()
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    if entry.options.get(CONF_LINE_USER) and entry.options.get(CONF_LINE_PASSWORD):
        coordinator.line = line = await _start_line(hass, entry)
        entry.async_on_unload(line.stop)

        @callback
        def stopping(_event: Event) -> None:
            # Home Assistant unloads nothing when it stops; the line ends its calls then too (line.md, decision 33).
            line.stop()

        entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, stopping))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Told after a call instead of asking every minute (fritz.md).
    monitor = CallMonitor(entry.data[CONF_HOST], coordinator.monitor_connected, coordinator.call_ended)
    monitor.start(hass)
    entry.async_on_unload(monitor.stop)
    entry.async_on_unload(entry.add_update_listener(_options_changed))
    return True


async def _start_line(hass: HomeAssistant, entry: FritzConfigEntry) -> SipLine:
    """Registers the box's IP phone (line.md, Registering)."""
    host = entry.data[CONF_HOST]
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, family=socket.AF_INET)
    box_ip = infos[0][4][0]
    local_ip = await async_get_source_ip(hass, target_ip=box_ip)
    allowed = allowed_numbers(entry.options.get(CONF_LINE_ALLOWED, ""))
    line = SipLine(box_ip, entry.options[CONF_LINE_USER], entry.options[CONF_LINE_PASSWORD], local_ip, allowed)
    line.on_state = lambda state: _line_state(hass, entry, state)
    await line.start()
    return line


def _line_state(hass: HomeAssistant, entry: FritzConfigEntry, state: str) -> None:
    """A refused registration is a repair until the line is registered (line.md, decision 18)."""
    issue_id = f"line_refused_{entry.entry_id}"
    if state == "refused":
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=True,
            severity=ir.IssueSeverity.ERROR,
            translation_key="line_refused",
            data={"entry_id": entry.entry_id},
        )
    elif state == "registered":
        ir.async_delete_issue(hass, DOMAIN, issue_id)


async def _options_changed(hass: HomeAssistant, entry: FritzConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: FritzConfigEntry) -> bool:
    if entry.runtime_data.line is not None:
        # Before its entities go, so the end of a call is still told (line.md, decision 38).
        entry.runtime_data.line.stop()
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await hass.async_add_executor_job(entry.runtime_data.box.close)
    return unloaded
