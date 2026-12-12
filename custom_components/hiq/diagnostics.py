"""Diagnostics of HIQ-Home."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant

from .const import CONF_PRESENCE_PERSONS
from .coordinator import HiqConfigEntry

# the A-bus password, and persons, whose entity IDs are often their names
TO_REDACT = {CONF_PASSWORD, CONF_PRESENCE_PERSONS}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HiqConfigEntry
) -> dict[str, Any]:
    """Return the diagnostics of a config entry."""
    return {
        "entry": {
            "title": entry.title,
            "version": entry.version,
            "minor_version": entry.minor_version,
            "options": async_redact_data(entry.options, TO_REDACT),
        },
        "coordinator": entry.runtime_data.as_diagnostics(),
    }
