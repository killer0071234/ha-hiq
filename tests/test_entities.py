"""Tests for HIQ-Home sensors, numbers, selects, switches, buttons and weather."""

from __future__ import annotations

from collections import Counter
import logging
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.hiq import button
from custom_components.hiq import select
from custom_components.hiq.const import DOMAIN

from .common import call_service, refresh, setup_with_tags
from .fake_controller import FakeController

TH = "climate_c1000_th00_thermostat"
DIAG = "system_c1000_diagnostic"


@pytest.mark.parametrize(
    ("entity_id", "state", "unit"),
    [
        (f"sensor.{TH}_temperature", "21.5", "°C"),
        (f"sensor.{TH}_external_temperature", "21.0", "°C"),
        (f"sensor.{TH}_humidity", "45", "%"),
        ("sensor.climate_c1000_hvac_outdoor_temperature", "12.5", "°C"),
        (f"sensor.{DIAG}_scan_time", "5", "ms"),
        (f"sensor.{DIAG}_scan_time_maximum", "9", "ms"),
        (f"sensor.{DIAG}_controller_program_cycles", "200", "Hz"),
        (f"sensor.{DIAG}_controller_supply_voltage", "24.0", "V"),
        (f"sensor.{DIAG}_iex_voltage", "24.0", "V"),
        (f"sensor.{DIAG}_controller_operation_hours", "10", "h"),
        (f"sensor.{DIAG}_controller_address", "192.168.1.10:8442", None),
    ],
)
async def test_sensors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    entity_id: str,
    state: str,
    unit: str | None,
) -> None:
    """Test sensor values are scaled and have units."""
    sensor = hass.states.get(entity_id)
    assert sensor.state == state
    assert sensor.attributes.get("unit_of_measurement") == unit


async def test_sensor_unknown_value(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test '?' from the SCGI server (unknown value) results in unknown state."""
    controller.values["c1000.th00_temperature"] = "?"
    await refresh(hass, init_integration)

    assert hass.states.get(f"sensor.{TH}_temperature").state == "unknown"


@pytest.mark.parametrize(
    ("entity_id", "variable", "values"),
    [
        (f"binary_sensor.{DIAG}_lc00_general_error", "lc00_general_error", ("0", "1")),
        (
            f"binary_sensor.{DIAG}_controller_retentive_memory_failure",
            "retentive_fail",
            ("0", "1"),
        ),
        (f"binary_sensor.{DIAG}_presence", "presence_indicator", ("0", "1")),
        (f"binary_sensor.{DIAG}_nighttime", "low_light_indicator", ("0", "1")),
        (f"binary_sensor.{TH}_output", "th00_output", ("0", "1")),
        # window contact is closed (1) when the window is closed
        (f"binary_sensor.{TH}_window", "th00_ix00", ("1", "0")),
    ],
)
async def test_binary_sensors(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    entity_id: str,
    variable: str,
    values: tuple[str, str],
) -> None:
    """Test binary sensors follow their variable."""
    off, on = values
    for value, expected in ((off, "off"), (on, "on")):
        controller.values[f"c1000.{variable}"] = value
        await refresh(hass, init_integration)
        assert hass.states.get(entity_id).state == expected


async def test_number_with_write_request(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test thermostat settings are written together with their write request."""
    entity_id = f"number.{TH}_setpoint_eco"
    assert hass.states.get(entity_id).state == "18.0"

    await call_service(hass, "number", "set_value", entity_id, value=19.5)

    assert controller.writes == [
        ("c1000.th00_setpoint_idle", "195"),
        ("c1000.th00_config2_req", "1"),
    ]
    assert hass.states.get(entity_id).state == "19.5"


async def test_number_int(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test integer settings are written as integer."""
    entity_id = f"number.{TH}_activation_time_max_function"
    assert hass.states.get(entity_id).state == "60"

    await call_service(hass, "number", "set_value", entity_id, value=45)

    assert controller.writes == [
        ("c1000.th00_max_time", "45"),
        ("c1000.th00_config2_req", "1"),
    ]


async def test_number_written_in_whole_tenths(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test 0.1 scaled values are written as whole numbers."""
    await call_service(
        hass, "number", "set_value", f"number.{TH}_setpoint_eco", value=21.1
    )

    assert controller.written("c1000.th00_setpoint_idle") == ["211"]


async def test_number_without_write_request(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test settings without a write request are written alone."""
    entity_id = f"number.{TH}_setpoint_offset"

    await call_service(hass, "number", "set_value", entity_id, value=-1.5)

    assert controller.writes == [("c1000.th00_setpoint_offset", "-15")]
    assert hass.states.get(entity_id).state == "-1.5"


async def test_number_temperature_offset(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test the measurement correction is written with the config1 request."""
    controller = await setup_with_tags(
        hass,
        aioclient_mock,
        mock_config_entry,
        {
            "th00_general_error": "0",
            "th00_temperature_offset": "-5",
            "th00_config1_req": "0",
        },
    )
    entity_id = f"number.{TH}_temperature_offset"
    state = hass.states.get(entity_id)
    assert state.state == "-0.5"
    assert state.attributes["unit_of_measurement"] == "°C"

    await call_service(hass, "number", "set_value", entity_id, value=1.2)

    assert controller.writes[-2:] == [
        ("c1000.th00_temperature_offset", "12"),
        ("c1000.th00_config1_req", "1"),
    ]


@pytest.mark.parametrize("suffix", ["h", "c"])
async def test_number_per_hvac_mode(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
    suffix: str,
) -> None:
    """Test thermostat settings for heating / cooling only are temperatures."""
    await setup_with_tags(
        hass,
        aioclient_mock,
        mock_config_entry,
        {"th00_general_error": "0", f"th00_setpoint_idle_{suffix}": "175"},
    )

    entity_id = er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"c1000.th00_setpoint_idle_{suffix}"
    )
    state = hass.states.get(entity_id)
    assert state.state == "17.5"
    assert state.attributes["unit_of_measurement"] == "°C"


async def test_number_limits(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test temperature setpoints are limited to 0 .. 40 °C."""
    state = hass.states.get(f"number.{TH}_setpoint_eco")

    assert (state.attributes["min"], state.attributes["max"]) == (0.0, 40.0)


async def test_select(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a select maps options to controller values."""
    entity_id = f"select.{TH}_fan_mode_limit"
    state = hass.states.get(entity_id)
    assert state.state == "off"
    assert state.attributes["options"] == ["off", "fan1", "fan2", "fan3", "max"]

    await call_service(hass, "select", "select_option", entity_id, option="fan2")

    assert controller.written("c1000.th00_fan_limit") == ["2"]
    assert hass.states.get(entity_id).state == "fan2"


async def test_select_with_write_request(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test thermostat config selects also set their write request."""
    entity_id = f"select.{TH}_temperature_source_sensor"
    assert hass.states.get(entity_id).state == "internal_sensor"

    await call_service(
        hass, "select", "select_option", entity_id, option="external_sensor"
    )

    assert controller.writes == [
        ("c1000.th00_temperature_source", "1"),
        ("c1000.th00_config1_req", "1"),
    ]


async def test_hvac_temperature_source_select(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the global temperature source of the controller is a select."""
    entity_id = er.async_get(hass).async_get_entity_id(
        "select", DOMAIN, "c1000.hvac_temperature_source"
    )
    assert entity_id is not None
    assert hass.states.get(entity_id).state == "internal_sensor"

    await call_service(
        hass, "select", "select_option", entity_id, option="remote_sensor"
    )

    assert controller.written("c1000.hvac_temperature_source") == ["2"]


async def test_select_unknown_value(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a value without option results in an unknown state."""
    controller.values["c1000.hvac_mode"] = "7"
    await refresh(hass, init_integration)

    assert hass.states.get("select.climate_c1000_hvac_operation_mode_hvac").state == (
        "unknown"
    )


async def test_switch(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a switch is written as 0 / 1."""
    entity_id = "switch.climate_c1000_hvac_enable_outdoor_temperature"
    assert hass.states.get(entity_id).state == "on"

    await call_service(hass, "switch", "turn_off", entity_id)
    assert hass.states.get(entity_id).state == "off"
    await call_service(hass, "switch", "turn_on", entity_id)
    assert hass.states.get(entity_id).state == "on"

    assert controller.written("c1000.outdoor_temperature_enable") == ["0", "1"]


@pytest.mark.parametrize("value", ["?", "abc"])
async def test_switch_unknown_value(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    value: str,
) -> None:
    """Test a value that isn't a number results in an unknown state."""
    controller.values["c1000.outdoor_temperature_enable"] = value
    await refresh(hass, init_integration)

    state = hass.states.get("switch.climate_c1000_hvac_enable_outdoor_temperature")
    assert state.state == "unknown"


async def test_switch_with_write_request(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test thermostat config switches also set their write request."""
    entity_id = f"switch.{TH}_window_switch_enable"

    await call_service(hass, "switch", "turn_off", entity_id)

    assert controller.writes == [
        ("c1000.th00_window_enable", "0"),
        ("c1000.th00_config3_req", "1"),
    ]


async def test_button(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test pressing a button writes 1 to its variable."""
    await call_service(hass, "button", "press", f"button.{TH}_config_write_request")

    assert controller.writes == [("c1000.th00_config1_req", "1")]


async def test_button_debug_log(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    init_integration: MockConfigEntry,
) -> None:
    """Test pressing a button logs a valid debug message."""
    caplog.set_level(logging.DEBUG, logger="custom_components.hiq")

    await call_service(hass, "button", "press", f"button.{TH}_config_write_request")

    for record in caplog.records:
        record.getMessage()


@pytest.mark.parametrize(
    "tags",
    [
        # thermostat with a general error
        {
            "th00_general_error": "1",
            "th00_config1_req": "0",
            "hvac_temperature_source": "0",
        },
        # hvac without global parameters
        {"th00_general_error": "0", "th00_config1_req": "0", "hvac_mode": "1"},
    ],
)
async def test_no_thermostat_buttons(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
    tags: dict[str, str],
) -> None:
    """Test config buttons need a working thermostat and global hvac parameters."""
    await setup_with_tags(hass, aioclient_mock, mock_config_entry, tags)

    assert hass.states.async_entity_ids("button") == []


async def test_thermostat_buttons_controller_id_from_hvac_tag(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the controller id is taken from the hvac tags, not the last variable."""
    coordinator = init_integration.runtime_data
    coordinator.data.plc_info.plc_vars["unrelated"] = "int"

    buttons = button.add_hvac_tags(coordinator)

    assert buttons is not None
    assert {b.entity_description.key for b in buttons} == {
        "c1000.th00_config1_req",
        "c1000.th00_options_back_req",
    }


async def test_thermostat_selects_check_only_their_module(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test the general error is only checked for thermostat select variables."""
    with patch(
        "custom_components.hiq.select.is_general_error_ok",
        wraps=select.is_general_error_ok,
    ) as general_error_ok:
        mock_config_entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    checked = sorted(call.args[1] for call in general_error_ok.call_args_list)
    assert checked == [
        "c1000.th00_display_mode",
        "c1000.th00_fan_limit",
        "c1000.th00_temperature_source",
    ]


async def test_weather(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """Test the weather station of the controller."""
    state = hass.states.get("weather.weather_c1000_weather")

    assert state.attributes["temperature"] == 15.0
    assert state.attributes["humidity"] == 60
    assert state.attributes["wind_speed"] == 1.2
    assert state.attributes["wind_bearing"] == 90
    assert state.attributes["pressure"] == 1013.0


async def test_weather_named_like_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the weather entity has the name of its device."""
    state = hass.states.get("weather.weather_c1000_weather")

    assert state.attributes["friendly_name"] == "c1000 weather"


async def test_weather_state(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the weather state is unknown, the station has no condition."""
    assert hass.states.get("weather.weather_c1000_weather").state == "unknown"


MODULE_SENSORS = {
    "sensor.weather_c1000_temperatures_op00_temperature": ("20.0", "°C"),
    "sensor.weather_c1000_temperatures_op00_humidity": ("40", "%"),
    "sensor.energy_c1000_power_meter_power": ("1200", "W"),
    "sensor.energy_c1000_power_meter_voltage": ("230.0", "V"),
    "sensor.energy_c1000_power_meter_current": ("52", "mA"),
}


async def test_module_sensors(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test sensors of temperature modules and the power meter on first setup."""
    states = {
        entity_id: (state.state, state.attributes.get("unit_of_measurement"))
        for entity_id in MODULE_SENSORS
        if (state := hass.states.get(entity_id))
    }
    assert states == MODULE_SENSORS


async def test_three_phase_power_meter_voltage(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the voltages of all phases are scaled like the mean voltage.

    The SCGI server lists all variables without a value on a full update,
    the phase voltages must be read before the sensors are set up.
    """
    entity_registry = er.async_get(hass)
    voltages = {}
    for phase in ("", "1", "2", "3"):
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"c1000.power_meter_voltage{phase}"
        )
        voltages[phase] = hass.states.get(entity_id).state
    assert voltages == {"": "230.0", "1": "242.0", "2": "239.3", "3": "239.2"}


POWER_METER_NAMES = {
    "power_meter_power": "Power",
    "power_meter_power1": "Power L1",
    "power_meter_power2": "Power L2",
    "power_meter_power3": "Power L3",
    "power_meter_voltage": "Voltage",
    "power_meter_voltage1": "Voltage L1",
    "power_meter_voltage2": "Voltage L2",
    "power_meter_voltage3": "Voltage L3",
    "power_meter_current": "Current",
    "power_meter_current1": "Current L1",
    "power_meter_current2": "Current L2",
    "power_meter_current3": "Current L3",
    "power_meter_energy": "Energy",
    "power_meter_energy_real": "Energy real",
    "power_meter_energy_watthours": "Energy (Wh)",
}


async def test_power_meter_names(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test every power meter sensor has its own name, phases are named L1..L3."""
    entity_registry = er.async_get(hass)
    names = {}
    for tag in POWER_METER_NAMES:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"c1000.{tag}"
        )
        friendly_name = hass.states.get(entity_id).attributes["friendly_name"]
        names[tag] = friendly_name.removeprefix("c1000 power meter ")
    assert names == POWER_METER_NAMES


TEMPERATURE_NAMES = {
    "op00_temperature": "op00 temperature",
    "op00_humidity": "op00 humidity",
    "ts00_temperature_0": "ts00 internal temperature",
    "ts00_temperature_1": "ts00 external temperature",
}


async def test_temperature_module_names(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test sensors of temperature modules are named after their module."""
    entity_registry = er.async_get(hass)
    names = {}
    for tag in TEMPERATURE_NAMES:
        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, f"c1000.{tag}"
        )
        friendly_name = hass.states.get(entity_id).attributes["friendly_name"]
        names[tag] = friendly_name.removeprefix("c1000 temperatures ")
    assert names == TEMPERATURE_NAMES


async def test_entity_names_unique(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test no two entities share a name (Home Assistant would number them)."""
    entity_registry = er.async_get(hass)
    names = Counter(
        hass.states.get(entry.entity_id).attributes["friendly_name"]
        for entry in er.async_entries_for_config_entry(
            entity_registry, init_integration.entry_id
        )
    )

    assert [name for name, count in names.items() if count > 1] == []


async def test_controller_hours_disabled_by_default(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the controller uptime / operating hours are disabled by default."""
    await setup_with_tags(
        hass,
        aioclient_mock,
        mock_config_entry,
        {"cybro_uptime": "1000", "operating_hours": "10"},
    )
    registry = er.async_get(hass)

    for tag in ("cybro_uptime", "operating_hours"):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"c1000.{tag}")
        assert registry.async_get(entity_id).disabled_by is (
            er.RegistryEntryDisabler.INTEGRATION
        )


async def _polled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, entry: MockConfigEntry
) -> str:
    """Return the variables requested by the next poll."""
    calls = len(aioclient_mock.mock_calls)
    await refresh(hass, entry)
    return " ".join(str(call[1]) for call in aioclient_mock.mock_calls[calls:])


async def test_disabled_entities_not_polled(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test only the variables of enabled entities are polled."""
    await setup_with_tags(
        hass,
        aioclient_mock,
        mock_config_entry,
        {
            "th00_general_error": "0",
            "th00_temperature": "215",
            "th00_max_time": "60",
            "th00_setpoint_idle": "180",
            "th00_config2_req": "0",
        },
    )

    polled = await _polled(hass, aioclient_mock, mock_config_entry)

    # climate entity (enabled)
    assert "c1000.th00_temperature" in polled
    # number only, disabled by default
    assert "c1000.th00_max_time" not in polled
    # disabled number, but also used by the climate entity
    assert "c1000.th00_setpoint_idle" in polled


async def test_entity_variables_released_when_disabled(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the variables of an entity are not polled after it is disabled."""
    await setup_with_tags(
        hass,
        aioclient_mock,
        mock_config_entry,
        {"lc00_general_error": "0", "lc00_qx00": "1", "lc00_qx01": "0"},
    )
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("light", DOMAIN, "c1000.lc00_qx01")
    assert "c1000.lc00_qx01" in await _polled(hass, aioclient_mock, mock_config_entry)

    registry.async_update_entity(entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    await hass.async_block_till_done()

    polled = await _polled(hass, aioclient_mock, mock_config_entry)
    assert "c1000.lc00_qx00" in polled
    assert "c1000.lc00_qx01" not in polled
