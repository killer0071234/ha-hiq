"""Tests of the update interval set in the options."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hiq.const import (
    DEFAULT_HOST,
    SCAN_INTERVAL,
    SCAN_INTERVAL_ADDON,
    SCAN_INTERVAL_DIRECT,
)
from custom_components.hiq.coordinator import scan_interval

from .const import OPTIONS
from .fake_controller import FakeController


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (OPTIONS, SCAN_INTERVAL),
        ({**OPTIONS, "host": DEFAULT_HOST}, SCAN_INTERVAL_ADDON),
        ({**OPTIONS, "host": "localhost"}, SCAN_INTERVAL_ADDON),
        ({"address": 1000, "connection": "direct"}, SCAN_INTERVAL_DIRECT),
        ({**OPTIONS, "scan_interval": 30}, timedelta(seconds=30)),
        ({**OPTIONS, "host": DEFAULT_HOST, "scan_interval": 2}, timedelta(seconds=2)),
        (
            {"address": 1000, "connection": "direct", "scan_interval": 60},
            timedelta(seconds=60),
        ),
    ],
)
def test_scan_interval(options: dict[str, Any], expected: timedelta) -> None:
    """Test the option replaces the default interval of each connection."""
    assert scan_interval(options) == expected


def _suggested(result: dict[str, Any]) -> Any:
    """Return the suggested value of the interval field of a form."""
    for key in result["data_schema"].schema:
        if key == "scan_interval":
            return key.description["suggested_value"]
    raise AssertionError("no scan_interval field")


async def _open_polling(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert "polling" in result["menu_options"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "polling"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "polling"
    return result


async def test_options_flow_polling(
    hass: HomeAssistant, controller: FakeController, init_integration: MockConfigEntry
) -> None:
    """Test the interval is stored, applied by a reload and cleared again."""
    entry = init_integration
    assert entry.runtime_data.update_interval == SCAN_INTERVAL

    result = await _open_polling(hass, entry)
    # the default of the connection (remote scgi server) is suggested
    assert _suggested(result) == SCAN_INTERVAL.total_seconds()

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 30.0}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["scan_interval"] == 30
    assert isinstance(entry.options["scan_interval"], int)
    # the options flow reloads the entry, the new coordinator uses the option
    assert entry.runtime_data.update_interval == timedelta(seconds=30)

    result = await _open_polling(hass, entry)
    assert _suggested(result) == 30

    # an empty field restores the default of the connection
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert "scan_interval" not in entry.options
    assert entry.runtime_data.update_interval == SCAN_INTERVAL
    # the connection options are kept
    assert {key: entry.options[key] for key in OPTIONS} == OPTIONS


@pytest.mark.parametrize("seconds", [0, 121])
async def test_options_flow_polling_range(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    seconds: int,
) -> None:
    """Test an interval outside 1..120 s is refused."""
    result = await _open_polling(hass, init_integration)
    with pytest.raises(InvalidData):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"scan_interval": seconds}
        )
    assert "scan_interval" not in init_integration.options
