"""Tests for the diagnostics of a config entry."""

from __future__ import annotations

from homeassistant.components.diagnostics import REDACTED
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.diagnostics import (
    get_diagnostics_for_config_entry,
)
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.hiq.const import DOMAIN

from .const import NAD, OPTIONS, TITLE, UNIQUE_ID
from .fake_controller import FakeController

PRIVATE = {"password": 1234, "presence_persons": ["person.anna"]}


async def test_diagnostics(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    controller: FakeController,
    enable_all_entities: None,
) -> None:
    """Test the diagnostics show the connection, without the private options."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=TITLE,
        unique_id=UNIQUE_ID,
        options={**OPTIONS, **PRIVATE, "presence_zones": ["zone.home"]},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # entities register their variables during setup, the next poll reads them
    await entry.runtime_data.async_refresh()

    diagnostics = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    assert diagnostics["entry"]["title"] == TITLE
    options = diagnostics["entry"]["options"]
    assert options["password"] == REDACTED
    assert options["presence_persons"] == REDACTED
    assert options["presence_zones"] == ["zone.home"]
    assert options["address"] == NAD

    coordinator = diagnostics["coordinator"]
    assert coordinator["target"] == "Cybro scgi server"
    assert coordinator["last_update_success"] is True
    assert coordinator["last_exception"] is None
    plc_info = coordinator["plc_info"]
    assert plc_info["nad"] == NAD
    # summarized, the full allocation file is too long
    assert plc_info["alc_file"].endswith(" lines")
    assert plc_info["plc_vars"].endswith(" variables")
    # the polled values of the entities
    assert coordinator["values"]
    assert all(name.startswith(f"c{NAD}.") for name in coordinator["values"])
    assert "1234" not in str(diagnostics)


async def test_diagnostics_without_allocation_file(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Test a controller without allocation file (eg: no program) is reported."""
    init_integration.runtime_data.data.plc_info.alc_file = None

    diagnostics = await get_diagnostics_for_config_entry(
        hass, hass_client, init_integration
    )

    assert diagnostics["coordinator"]["plc_info"]["alc_file"] == "0 lines"
