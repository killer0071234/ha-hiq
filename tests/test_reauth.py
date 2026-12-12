"""Tests for asking again for the A-bus password the controller refused."""

from __future__ import annotations

from unittest.mock import patch

from cybro.abus import AbusResponseError
from cybro.abus.frame import Direction
from cybro.testing import FakeAbusController
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hiq.const import DOMAIN

from .const import NAD
from .fake_abus import direct_entry


def _reauth_flows(hass: HomeAssistant) -> list[dict]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        if flow["context"]["source"] == config_entries.SOURCE_REAUTH
    ]


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _configure(hass: HomeAssistant, flow_id: str, user_input: dict) -> dict:
    result = await hass.config_entries.flow.async_configure(flow_id, user_input)
    await hass.async_block_till_done()
    return result


async def test_wrong_password_at_setup(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a refused setup asks for the password, a wrong one is shown."""
    abus_controller.password = 1234
    entry = direct_entry(password=4321)
    await _setup(hass, entry)

    assert entry.state is ConfigEntryState.SETUP_ERROR
    [flow] = _reauth_flows(hass)
    assert flow["step_id"] == "reauth_confirm"
    assert flow["context"]["entry_id"] == entry.entry_id

    result = await _configure(hass, flow["flow_id"], {"password": 1111})
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "access_denied"}
    assert result["description_placeholders"]["nad"] == str(NAD)

    result = await _configure(hass, flow["flow_id"], {"password": 1234})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.options["password"] == 1234
    assert entry.state is ConfigEntryState.LOADED


async def test_password_set_while_running(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a password set in a running controller asks for it."""
    entry = direct_entry()
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED

    abus_controller.password = 1234
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()

    assert not entry.runtime_data.last_update_success
    [flow] = _reauth_flows(hass)
    result = await _configure(hass, flow["flow_id"], {"password": 1234})

    assert result["reason"] == "reauth_successful"
    assert entry.options["password"] == 1234
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.last_update_success


async def test_password_removed(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test an empty password removes it from the entry."""
    abus_controller.password = 1234
    entry = direct_entry(password=4321)
    await _setup(hass, entry)
    [flow] = _reauth_flows(hass)

    # the password was removed from the controller in the meantime
    abus_controller.password = None
    result = await _configure(hass, flow["flow_id"], {})

    assert result["reason"] == "reauth_successful"
    assert "password" not in entry.options
    assert entry.state is ConfigEntryState.LOADED


async def test_other_refusal_not_reauth(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a refusal for another reason than the password doesn't ask for it."""
    entry = direct_entry()
    await _setup(hass, entry)
    coordinator = entry.runtime_data

    with patch.object(
        coordinator.cybro,
        "update",
        side_effect=AbusResponseError(NAD, Direction.NOT_READY),
    ):
        await coordinator.async_refresh()
    await hass.async_block_till_done()

    assert not coordinator.last_update_success
    assert _reauth_flows(hass) == []
