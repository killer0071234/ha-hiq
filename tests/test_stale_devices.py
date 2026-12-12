"""Tests for deleting devices the controller program no longer has."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.hiq.const import DOMAIN
from custom_components.hiq.models import controller_identifier

from .const import NAD

LIGHT = "light.lights_light_c1000_lc00_qx00_light"


async def _remove(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    entry: MockConfigEntry,
    device: dr.DeviceEntry,
) -> bool:
    """Delete the device like the device page does, return if it worked."""
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": entry.entry_id,
            "device_id": device.id,
        }
    )
    response = await client.receive_json()
    await hass.async_block_till_done()
    return response["success"]


def _stale_device(hass: HomeAssistant, entry: MockConfigEntry) -> dr.DeviceEntry:
    """Return a device of a unit that isn't in the program (anymore)."""
    return dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, f"c{NAD}.lc09 light")},
        name=f"c{NAD}.lc09 light",
    )


async def test_stale_device_deleted(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test a device of a unit the program doesn't have can be deleted."""
    device = _stale_device(hass, init_integration)

    assert await _remove(hass, hass_ws_client, init_integration, device)
    assert dr.async_get(hass).async_get(device.id) is None


async def test_current_devices_kept(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test no device of the current program, nor the controller, is deleted."""
    registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(registry, init_integration.entry_id)
    assert devices
    assert any(controller_identifier(NAD) in d.identifiers for d in devices)

    for device in devices:
        assert not await _remove(hass, hass_ws_client, init_integration, device)
        assert registry.async_get(device.id) is not None


async def test_device_of_disabled_entities_kept(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test a device whose entities are all disabled is still provided."""
    entities = er.async_get(hass)
    device_id = entities.async_get(LIGHT).device_id
    for entity in er.async_entries_for_device(entities, device_id):
        entities.async_update_entity(
            entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    assert await hass.config_entries.async_reload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT) is None

    device = dr.async_get(hass).async_get(device_id)
    assert not await _remove(hass, hass_ws_client, init_integration, device)
    assert dr.async_get(hass).async_get(device_id) is not None


async def test_not_loaded_kept(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test nothing is deleted while the entry isn't loaded (program unknown)."""
    device = _stale_device(hass, init_integration)
    assert await hass.config_entries.async_unload(init_integration.entry_id)

    assert not await _remove(hass, hass_ws_client, init_integration, device)
    assert dr.async_get(hass).async_get(device.id) is not None


async def test_not_fully_loaded_kept(
    hass: HomeAssistant,
    hass_ws_client: WebSocketGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test nothing is deleted while the entry has runtime data but isn't loaded."""
    device = _stale_device(hass, init_integration)
    # eg: a platform failed after the coordinator was stored
    init_integration.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    assert init_integration.runtime_data is not None

    assert not await _remove(hass, hass_ws_client, init_integration, device)
    assert dr.async_get(hass).async_get(device.id) is not None
