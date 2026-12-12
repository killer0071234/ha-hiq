"""Tests for adding units that work again after setup."""

from __future__ import annotations

from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hiq.const import SKIPPED_UNIT_OK_POLLS

from .common import refresh
from .const import NAD
from .fake_controller import FakeController

# lc01 has a general error in the fake controller
ERROR_FLAG = f"c{NAD}.lc01_general_error"
LIGHT = "light.lights_light_c1000_lc01_qx00_light"


async def _poll(
    hass: HomeAssistant,
    controller: FakeController,
    entry: MockConfigEntry,
    *values: str,
) -> None:
    """Poll once for each value of the error flag."""
    for value in values:
        controller.values[ERROR_FLAG] = value
        await refresh(hass, entry)


async def test_unit_added_when_it_works(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a unit skipped for its error gets its entities once it works."""
    assert hass.states.get(LIGHT) is None

    await _poll(hass, controller, init_integration, *["0"] * SKIPPED_UNIT_OK_POLLS)
    await hass.async_block_till_done()

    assert hass.states.get(LIGHT) is not None
    # its variables are read with the next poll
    await refresh(hass, init_integration)
    assert hass.states.get(LIGHT).state == "off"
    # with its device, of this entry
    device_id = er.async_get(hass).async_get(LIGHT).device_id
    device = dr.async_get(hass).async_get(device_id)
    assert device.config_entry_id == init_integration.entry_id
    # it works now, so it isn't watched anymore
    assert (
        ERROR_FLAG
        not in init_integration.runtime_data.as_diagnostics()["skipped_units"]
    )


async def test_flapping_unit_not_reloaded(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the entry reloads only after the unit worked a few polls in a row."""
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await _poll(hass, controller, init_integration, "0", "0", "1", "0", "0")
        reload.assert_not_called()
        await _poll(hass, controller, init_integration, "0")

    reload.assert_called_once_with(init_integration.entry_id)


async def test_working_unit_not_watched(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a unit that had no error at setup doesn't reload the entry."""
    controller.values[f"c{NAD}.lc00_general_error"] = "1"
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await refresh(hass, init_integration)
        controller.values[f"c{NAD}.lc00_general_error"] = "0"
        for _ in range(SKIPPED_UNIT_OK_POLLS + 1):
            await refresh(hass, init_integration)

    reload.assert_not_called()


async def test_skipped_units_in_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the diagnostics list the skipped units and their working polls."""
    await _poll(hass, controller, init_integration, "0")

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics["coordinator"]["skipped_units"] == {ERROR_FLAG: 1}


async def test_power_meter_added_when_it_works(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test a power meter skipped for its meter error is added once it works."""
    meter_error = f"c{NAD}.power_meter_error"
    power = "sensor.energy_c1000_power_meter_power"
    controller.values[meter_error] = "1"
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(power) is None

    controller.values[meter_error] = "0"
    for _ in range(SKIPPED_UNIT_OK_POLLS):
        await refresh(hass, mock_config_entry)
    await hass.async_block_till_done()
    await refresh(hass, mock_config_entry)

    assert hass.states.get(power).state == "1200"
