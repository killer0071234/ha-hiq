"""Tests for value conversion of the HIQ-Home coordinator."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from cybro.abus import SocketMessage
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hiq.const import DOMAIN
from custom_components.hiq.coordinator import HiqDataUpdateCoordinator

from .const import NAD, OPTIONS
from .fake_controller import FakeController

VAR = "c1000.scan_time"


@pytest.fixture
async def coordinator(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> HiqDataUpdateCoordinator:
    """Return the coordinator with scan_time polled."""
    coordinator = init_integration.runtime_data
    coordinator.data.add_var(VAR)
    await coordinator.async_refresh()
    return coordinator


async def _value(
    coordinator: HiqDataUpdateCoordinator,
    controller: FakeController,
    raw: str,
) -> None:
    controller.values[VAR] = raw
    await coordinator.async_refresh()


@pytest.mark.parametrize(
    ("raw", "factor", "precision", "expected"),
    [
        ("215", 1.0, 0, 215),
        ("215", 0.1, 1, 21.5),
        ("-5", 0.1, 1, -0.5),
        ("1,234", 1.0, 1, 1234.0),
        ("12.4", 1.0, 0, 12.0),
        ("12.6", 1.0, 0, 13.0),
        ("1,234", 1.0, 0, 1234.0),
        ("15787.1826171875", 1.0, 0, 15787.0),
        ("0", 0.1, 1, 0.0),
        ("abc", 1.0, 0, "abc"),
        ("12.5", 1.0, None, "12.5"),
    ],
)
async def test_get_value(
    coordinator: HiqDataUpdateCoordinator,
    controller: FakeController,
    raw: str,
    factor: float,
    precision: int | None,
    expected: object,
) -> None:
    """Test values are scaled, rounded and converted."""
    await _value(coordinator, controller, raw)

    assert coordinator.get_value(VAR, factor, precision) == expected


async def test_get_value_unknown(
    coordinator: HiqDataUpdateCoordinator, controller: FakeController
) -> None:
    """Test unknown or missing values return the default."""
    await _value(coordinator, controller, "?")

    assert coordinator.get_value(VAR, def_val=7) == 7
    assert coordinator.get_value("c1000.not_polled", def_val=8) == 8


@pytest.mark.parametrize(
    ("raw", "expected"),
    # rounded to the precision like get_value(), 0 digits by default
    [("21", 21.0), ("21.4", 21.0), ("21.6", 22.0), ("?", 7.0), ("abc", 7.0)],
)
async def test_get_number(
    coordinator: HiqDataUpdateCoordinator,
    controller: FakeController,
    raw: str,
    expected: float,
) -> None:
    """Test only numbers are returned, the default for anything else."""
    await _value(coordinator, controller, raw)

    assert coordinator.get_number(VAR, def_val=7.0) == expected
    assert coordinator.get_number(VAR) == (None if expected == 7.0 else expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    # rounded like get_value(): a value written as 3.0 is 3 too
    [("3", 3), ("3.0", 3), ("3.6", 4), ("?", 7), ("abc", 7)],
)
async def test_get_int(
    coordinator: HiqDataUpdateCoordinator,
    controller: FakeController,
    raw: str,
    expected: int,
) -> None:
    """Test only whole numbers are returned, the default for anything else."""
    await _value(coordinator, controller, raw)

    assert coordinator.get_int(VAR, def_val=7) == expected
    value = coordinator.get_int(VAR)
    assert value == (None if expected == 7 else expected)
    assert value is None or type(value) is int


async def test_get_template_value(
    hass: HomeAssistant,
    coordinator: HiqDataUpdateCoordinator,
    controller: FakeController,
) -> None:
    """Test values are rendered with a template."""
    await _value(coordinator, controller, "21")

    assert coordinator.get_template_value(VAR) == "21"
    assert (
        coordinator.get_template_value(VAR, Template("{{ value | int + 1 }}", hass))
        == "22"
    )

    await _value(coordinator, controller, "?")
    assert coordinator.get_template_value(VAR, def_val="x") == "x"


async def test_listeners_updated_once_with_new_data(
    coordinator: HiqDataUpdateCoordinator, controller: FakeController
) -> None:
    """Test a poll notifies the entities once, with the new values."""
    seen: list[object] = []
    unsub = coordinator.async_add_listener(
        lambda: seen.append(coordinator.get_value(VAR))
    )

    await _value(coordinator, controller, "42")
    unsub()

    assert seen == [42]


async def test_shared_variable_polled_until_last_user_removed(
    coordinator: HiqDataUpdateCoordinator,
) -> None:
    """Test a variable used by two entities stays polled until both are gone."""
    var = "c1000.th00_outputsdf"  # not used by an entity
    coordinator.add_vars({var: 0})
    coordinator.add_vars({var: 0})

    coordinator.remove_vars([var])
    assert var in coordinator.data.user_vars

    coordinator.remove_vars([var])
    assert var not in coordinator.data.user_vars


async def test_direct_needs_transport(hass: HomeAssistant) -> None:
    """Test a direct connection can't be made without the A-bus transport."""
    entry = MockConfigEntry(domain=DOMAIN, options={**OPTIONS, "connection": "direct"})

    with pytest.raises(ValueError, match="transport"):
        HiqDataUpdateCoordinator(hass, entry=entry)


async def test_no_via_device_before_setup(
    coordinator: HiqDataUpdateCoordinator,
) -> None:
    """Test devices aren't linked to the controller before it is registered."""
    coordinator.device_id = None

    assert coordinator.via_device_info == {}


async def test_socket_of_scgi_controller_ignored(
    coordinator: HiqDataUpdateCoordinator,
) -> None:
    """Test a socket message is only handled for a direct connection."""
    message = SocketMessage(NAD, 1, {"socket_command": 0}, ("192.0.2.1", 8442))
    with patch.object(coordinator, "async_refresh") as refresh:
        coordinator._socket_received(message)  # noqa: SLF001

    refresh.assert_not_called()


async def test_program_timestamp_from_plc_info(
    hass: HomeAssistant,
    coordinator: HiqDataUpdateCoordinator,
) -> None:
    """Test the program timestamp of the PLC info is used if not polled yet."""
    coordinator.data.vars.pop(f"c{NAD}.sys.timestamp", None)

    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        coordinator._check_program(coordinator.data)  # noqa: SLF001

    reload.assert_not_called()
