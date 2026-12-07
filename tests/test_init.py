"""Tests for setting up and unloading the HIQ-Home integration."""

from __future__ import annotations

import logging
from unittest.mock import patch

import pytest
from cybro import CybroConnectionTimeoutError
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.hiq import _new_identifier, get_write_req_th
from custom_components.hiq.const import DOMAIN
from custom_components.hiq.coordinator import HiqDataUpdateCoordinator

from .common import refresh, setup_with_tags
from .const import HOST, NAD, OPTIONS, PORT, TITLE, UNIQUE_ID, USER_INPUT
from .fake_controller import HIQ_TAGS, FakeController

LIGHT = "light.lights_light_c1000_lc00_qx00_light"
SERVICES = (
    "presence_signal",
    "charge_on_event",
    "charge_off_event",
    "home_event",
    "alarm_event",
    "precede_event",
    "write_tag",
)


async def test_setup_and_unload(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the entry loads, registers services and cleans up on unload.

    The services stay registered, they belong to the integration.
    """
    assert init_integration.state is ConfigEntryState.LOADED
    for service in SERVICES:
        assert hass.services.has_service(DOMAIN, service)

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert init_integration.state is ConfigEntryState.NOT_LOADED
    assert DOMAIN not in hass.data
    for service in SERVICES:
        assert hass.services.has_service(DOMAIN, service)


async def test_setup_retry_when_offline(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried when the SCGI server can not be reached."""
    controller.online = False
    mock_config_entry.add_to_hass(hass)

    await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_retry_when_module_states_unreadable(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test setup is retried when the module states can not be read.

    They are read in a second poll, as they decide which entities are created.
    """
    refresh = HiqDataUpdateCoordinator.async_refresh

    async def _offline_refresh(coordinator: HiqDataUpdateCoordinator) -> None:
        controller.online = False
        await refresh(coordinator)

    mock_config_entry.add_to_hass(hass)
    with patch.object(HiqDataUpdateCoordinator, "async_refresh", _offline_refresh):
        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_entities_unavailable_on_timeout(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a timeout of the SCGI server makes the entities unavailable."""
    coordinator = hass.data[DOMAIN][init_integration.entry_id]

    with patch.object(
        coordinator.cybro, "update", side_effect=CybroConnectionTimeoutError
    ):
        await coordinator.async_refresh()
        await hass.async_block_till_done()

    assert hass.states.get(LIGHT).state == STATE_UNAVAILABLE
    assert "Could not connect" in str(coordinator.last_exception)


@pytest.mark.parametrize(
    ("tag", "request_tag"),
    [
        ("fan_options", "config1_req"),
        ("setpoint_idle", "config2_req"),
        ("beep_enable", "config3_req"),
        ("dndmmr_enable", "config4_req"),
        ("setpoint", None),
    ],
)
def test_thermostat_write_request(tag: str, request_tag: str | None) -> None:
    """Test thermostat config tags are written together with their request."""
    expected = request_tag and f"c1000.th00_{request_tag}"
    assert get_write_req_th(f"c1000.th00_{tag}", "c1000.th00") == expected


async def test_module_info_read_before_platforms(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test module card id and firmware are polled before the platforms are set up."""
    polled_at_platform_setup: list[str] = []
    forward = hass.config_entries.async_forward_entry_setups

    async def _forward(entry, platforms) -> None:
        coordinator = hass.data[DOMAIN][entry.entry_id]
        polled_at_platform_setup.extend(
            name
            for name in ("c1000.th00_iex_card_id", "c1000.th00_firmware_version")
            if name in coordinator.data.vars
        )
        await forward(entry, platforms)

    mock_config_entry.add_to_hass(hass)
    with patch.object(hass.config_entries, "async_forward_entry_setups", _forward):
        assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

    assert polled_at_platform_setup == [
        "c1000.th00_iex_card_id",
        "c1000.th00_firmware_version",
    ]


async def test_module_info_not_requested_if_not_listed(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test older controllers are not asked for module card id and firmware."""
    await setup_with_tags(
        hass, aioclient_mock, mock_config_entry, {"th00_general_error": "0"}
    )

    requested = " ".join(str(call[1]) for call in aioclient_mock.mock_calls)
    assert "_iex_card_id" not in requested
    assert "_firmware_version" not in requested


STARTUP_TAGS = {
    "th00_general_error": "0",
    "th00_iex_card_id": "66",
    "th00_firmware_version": "1000",
    "ld10_general_error": "0",
    "ld10_qw00": "40",
    "ld10_rgb_mode": "1",
    "ld11_general_error": "0",
    "ld11_qw00": "40",
    "ld11_rgb_index": "0",
    "ld11_color_mode_00": "1",
}


async def _polled_after_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    entry: MockConfigEntry,
) -> str:
    """Return the variables requested by a poll after setup."""
    calls = len(aioclient_mock.mock_calls)
    await hass.data[DOMAIN][entry.entry_id].async_refresh()
    await hass.async_block_till_done()
    return " ".join(str(call[1]) for call in aioclient_mock.mock_calls[calls:])


async def test_startup_tags_not_polled_after_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test tags only needed to set up the entities are not polled afterwards."""
    await setup_with_tags(hass, aioclient_mock, mock_config_entry, STARTUP_TAGS)

    polled = await _polled_after_setup(hass, aioclient_mock, mock_config_entry)

    # its binary sensor is disabled by default
    assert "c1000.th00_general_error" not in polled
    assert "_iex_card_id" not in polled
    assert "_firmware_version" not in polled
    assert "c1000.ld10_rgb_mode" not in polled
    # polled by its light, a changed color mode reloads the entry
    assert "c1000.ld11_color_mode_00" in polled


async def test_startup_tag_polled_by_enabled_entity(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test a startup tag stays polled when an enabled entity uses it."""
    await setup_with_tags(hass, aioclient_mock, mock_config_entry, STARTUP_TAGS)

    polled = await _polled_after_setup(hass, aioclient_mock, mock_config_entry)

    assert "c1000.th00_general_error" in polled  # used by its binary sensor


async def test_startup_tags_used_during_setup(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the startup tags still decide the device info and rgb lights."""
    await setup_with_tags(hass, aioclient_mock, mock_config_entry, STARTUP_TAGS)

    device = dr.async_get(hass).async_get(
        er.async_get(hass).async_get("climate.climate_c1000_th00_thermostat").device_id
    )
    assert (device.model, device.sw_version) == ("TH-2-IQ", "1.0.0.0")
    light = hass.states.get("light.lights_light_c1000_ld10_qw00_light")
    assert light.attributes["supported_color_modes"] == ["hs"]
    light = hass.states.get("light.lights_light_c1000_ld11_qw00_light")
    assert light.attributes["supported_color_modes"] == ["hs"]


async def test_startup_tag_of_custom_sensor_still_polled(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Test a custom sensor on a startup tag keeps being updated."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=TITLE,
        unique_id=UNIQUE_ID,
        options={
            **OPTIONS,
            "sensor": [
                {"tag": "th00_firmware_version", "name": "Firmware", "unique_id": "fw"}
            ],
        },
    )
    controller = await setup_with_tags(hass, aioclient_mock, entry, STARTUP_TAGS)
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, "fw")

    controller.values["c1000.th00_firmware_version"] = "1001"
    await refresh(hass, entry)

    assert hass.states.get(entity_id).state == "1001"


async def test_entities_unavailable_while_offline(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test entities become unavailable and recover with the controller."""
    coordinator = hass.data[DOMAIN][init_integration.entry_id]
    assert hass.states.get(LIGHT).state == "on"

    controller.online = False
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == STATE_UNAVAILABLE

    controller.online = True
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(LIGHT).state == "on"


async def test_migrate_entry_v1(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test version 1 entries are migrated to version 3."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        title="old title",
        data={"host": HOST, "port": PORT, "address": NAD},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 3
    assert entry.data == {}
    assert entry.options == OPTIONS
    assert entry.title == TITLE
    assert entry.unique_id == UNIQUE_ID


@pytest.mark.parametrize("unique_id", [TITLE, None])
async def test_migrate_entry_v2(
    hass: HomeAssistant, controller: FakeController, unique_id: str | None
) -> None:
    """Test version 2 entries get the scgi connection and the NAD as unique id."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=TITLE,
        unique_id=unique_id,
        options={**USER_INPUT, "sensor": []},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.version == 3
    assert entry.unique_id == UNIQUE_ID
    assert entry.options == {**OPTIONS, "sensor": []}


async def test_migrate_entry_v2_keeps_unique_id_in_use(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test the second entry of the same controller keeps its old unique id."""
    first = MockConfigEntry(
        domain=DOMAIN, version=3, title=TITLE, unique_id=UNIQUE_ID, options=OPTIONS
    )
    first.add_to_hass(hass)
    second_id = f"c{NAD}@x{HOST}:{PORT}"
    second = MockConfigEntry(
        domain=DOMAIN,
        version=2,
        title=second_id,
        unique_id=second_id,
        options={**USER_INPUT, "host": f"x{HOST}"},
    )
    second.add_to_hass(hass)

    assert await second.async_migrate(hass)
    assert second.version == 3
    assert second.unique_id == second_id
    assert second.options["connection"] == "scgi"


async def test_devices_linked_to_controller(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test every device of the entry is linked to the controller device."""
    device_registry = dr.async_get(hass)
    devices = dr.async_entries_for_config_entry(
        device_registry, init_integration.entry_id
    )
    controller = next(d for d in devices if (DOMAIN, f"c{NAD}") in d.identifiers)
    children = [d for d in devices if d.id != controller.id]

    assert controller.name == f"c{NAD} diagnostic"
    assert controller.via_device_id is None
    assert len(children) >= 5
    assert {d.name: d.via_device_id for d in children} == {
        d.name: controller.id for d in children
    }


async def test_unload_one_of_two_controllers(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test unloading one controller keeps the other one working."""
    controller.add_controller(1001, HIQ_TAGS)
    second = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=f"c1001@{HOST}:{PORT}",
        unique_id="c1001",
        options={**OPTIONS, "address": 1001},
    )
    second.add_to_hass(hass)
    assert await hass.config_entries.async_setup(second.entry_id)
    await hass.async_block_till_done()

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    assert second.state is ConfigEntryState.LOADED
    coordinator = hass.data[DOMAIN][second.entry_id]
    await coordinator.async_refresh()
    assert coordinator.last_update_success

    await hass.services.async_call(
        DOMAIN,
        "write_tag",
        {
            "entity_id": ["light.lights_light_c1001_lc00_qx00_light"],
            "tag": "lc00_qx00",
            "value": "0",
        },
        blocking=True,
    )
    assert controller.written("c1001.lc00_qx00") == ["0"]

    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()
    assert DOMAIN not in hass.data
    assert hass.services.has_service(DOMAIN, "write_tag")


async def test_no_warnings_on_setup(
    hass: HomeAssistant,
    caplog: pytest.LogCaptureFixture,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test setup logs no warnings, e.g. deprecated Home Assistant API usage."""
    caplog.set_level(logging.DEBUG)
    mock_config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    problems = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and "has not been tested by Home Assistant" not in record.getMessage()
        # asyncio debug mode reports slow steps, which depends on the runner
        and not (
            record.name == "asyncio" and record.getMessage().startswith("Executing")
        )
    ]
    assert problems == []


# device identifiers before 3.2 -> after
OLD_IDENTIFIERS = {
    (DOMAIN, NAD): (DOMAIN, f"c{NAD}"),
    (NAD, f"c{NAD}.th00 thermostat"): (DOMAIN, f"c{NAD}.th00 thermostat"),
    (NAD, f"c{NAD} HVAC"): (DOMAIN, f"c{NAD} HVAC"),
    (DOMAIN, NAD, "weather"): (DOMAIN, f"c{NAD} weather"),
}


async def test_migrate_device_identifiers(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
    enable_all_entities: None,
) -> None:
    """Test the devices keep their id, area and entities with new identifiers."""
    mock_config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    old_devices = {
        old: registry.async_get_or_create(
            config_entry_id=mock_config_entry.entry_id, identifiers={old}
        ).id
        for old in OLD_IDENTIFIERS
    }
    thermostat = old_devices[(NAD, f"c{NAD}.th00 thermostat")]
    registry.async_update_device(thermostat, area_id="bedroom", name_by_user="Bed")

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert mock_config_entry.minor_version == 2
    for old, new in OLD_IDENTIFIERS.items():
        device = registry.async_get_device_by_identifier(
            new, mock_config_entry.entry_id
        )
        assert device is not None
        assert device.id == old_devices[old]
        assert device.identifiers == {new}
    device = registry.async_get(thermostat)
    assert (device.area_id, device.name_by_user) == ("bedroom", "Bed")
    # the entities are on the kept devices, no device was added for them
    climate = er.async_get(hass).async_get(
        er.async_get(hass).async_get_entity_id(
            "climate", DOMAIN, f"c{NAD}.th00_thermostat"
        )
    )
    assert climate.device_id == thermostat
    assert all(
        identifier[0] == DOMAIN and isinstance(identifier[1], str)
        for device in dr.async_entries_for_config_entry(
            registry, mock_config_entry.entry_id
        )
        for identifier in device.identifiers
    )


async def test_migrate_device_identifier_taken(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device whose new identifier exists already is left as it is."""
    mock_config_entry.add_to_hass(hass)
    registry = dr.async_get(hass)
    old = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(NAD, f"c{NAD} HVAC")},
    )
    new = registry.async_get_or_create(
        config_entry_id=mock_config_entry.entry_id,
        identifiers={(DOMAIN, f"c{NAD} HVAC")},
    )

    assert await hass.config_entries.async_setup(mock_config_entry.entry_id)
    await hass.async_block_till_done()

    assert registry.async_get(old.id).identifiers == {(NAD, f"c{NAD} HVAC")}
    assert registry.async_get(new.id).identifiers == {(DOMAIN, f"c{NAD} HVAC")}
    assert "keeps its identifiers" in caplog.text


async def test_new_entry_needs_no_migration(hass: HomeAssistant) -> None:
    """Test entries of the config flow are created with the current version."""
    from custom_components.hiq.config_flow import HiqFlowHandler

    assert (HiqFlowHandler.VERSION, HiqFlowHandler.MINOR_VERSION) == (3, 2)


@pytest.mark.parametrize(
    "identifier",
    [
        (DOMAIN, f"c{NAD}"),
        (DOMAIN, f"c{NAD}.lc00_qx00"),
        (DOMAIN, f"{NAD} scenes"),
        (DOMAIN, f"{NAD} custom"),
        (DOMAIN, f"c{NAD}.power_meter"),
        (DOMAIN, 1001),
        (1001, "c1001 HVAC"),
        ("other", NAD),
        (DOMAIN,),
    ],
)
def test_new_identifier_keeps_others(identifier: tuple) -> None:
    """Test current identifiers and those of other controllers are kept."""
    assert _new_identifier(identifier, NAD) == identifier
