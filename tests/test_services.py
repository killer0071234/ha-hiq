"""Tests for the HIQ-Home services."""

from __future__ import annotations

from unittest.mock import patch

import pytest
import probatio as vol
from cybro import CybroError
from homeassistant.config_entries import SOURCE_IGNORE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hiq.const import DOMAIN

from .const import HOST, OPTIONS, PORT
from .fake_controller import HIQ_TAGS, FakeController

LIGHT = "light.lights_light_c1000_lc00_qx00_light"


async def add_controller(
    hass: HomeAssistant, controller: FakeController, nad: int
) -> MockConfigEntry:
    """Set up a second controller on the same scgi server."""
    controller.add_controller(nad, HIQ_TAGS)
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=f"c{nad}@{HOST}:{PORT}",
        unique_id=f"c{nad}",
        options={**OPTIONS, "address": nad},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.mark.parametrize(
    ("service", "tag"),
    [
        ("presence_signal", "smartphone_presence_signal"),
        ("charge_on_event", "smartphone_charge_on_event"),
        ("charge_off_event", "smartphone_charge_off_event"),
        ("home_event", "smartphone_home_event"),
        ("alarm_event", "smartphone_alarm_event"),
    ],
)
async def test_smartphone_events(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    service: str,
    tag: str,
) -> None:
    """Test smartphone events set their trigger on the targeted controller."""
    await hass.services.async_call(
        DOMAIN, service, {"entity_id": [LIGHT]}, blocking=True
    )

    assert controller.writes == [(f"c1000.{tag}", "1")]


async def test_precede_event(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the precede minutes are written before the event trigger."""
    await hass.services.async_call(
        DOMAIN, "precede_event", {"entity_id": [LIGHT], "time": 15}, blocking=True
    )

    assert controller.writes == [
        ("c1000.smartphone_precede_minutes", "15"),
        ("c1000.smartphone_precede_event", "1"),
    ]


async def test_write_tag_by_device(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a device target resolves to the controller of its config entry."""
    device_id = er.async_get(hass).async_get(LIGHT).device_id

    await hass.services.async_call(
        DOMAIN,
        "write_tag",
        {"device_id": [device_id], "tag": "lc00_qx00", "value": "0"},
        blocking=True,
    )

    assert controller.writes == [("c1000.lc00_qx00", "0")]
    # DeviceEntry.config_entries is deprecated, config_entry_id is read instead
    assert "deprecated" not in caplog.text


async def test_write_tag_failed(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a failed write of the action raises a translated error."""
    with (
        patch.object(
            init_integration.runtime_data.cybro,
            "write_var",
            side_effect=CybroError("timeout"),
        ),
        pytest.raises(HomeAssistantError) as error,
    ):
        await hass.services.async_call(
            DOMAIN,
            "write_tag",
            {"entity_id": [LIGHT], "tag": "lc00_qx00", "value": "0"},
            blocking=True,
        )

    assert error.value.translation_key == "write_failed"


async def test_write_tag_with_ignored_entry(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test an ignored (discovered) controller, which has no options, is skipped."""
    MockConfigEntry(domain=DOMAIN, source=SOURCE_IGNORE, unique_id="c2000").add_to_hass(
        hass
    )

    await hass.services.async_call(
        DOMAIN,
        "write_tag",
        {"entity_id": [LIGHT], "tag": "lc00_qx00", "value": "0"},
        blocking=True,
    )

    assert controller.writes == [("c1000.lc00_qx00", "0")]


@pytest.mark.parametrize(
    ("value", "written"),
    [(-5, "-5"), (100000, "100000"), (1.5, "1.5")],
)
async def test_write_tag_value_range(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    value: float,
    written: str,
) -> None:
    """Test negative, large and decimal values (as sent by the UI) are written."""
    await hass.services.async_call(
        DOMAIN,
        "write_tag",
        {"entity_id": [LIGHT], "tag": "lc00_qx00", "value": value},
        blocking=True,
    )

    assert controller.writes == [("c1000.lc00_qx00", written)]


async def test_write_tag_without_target(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test nothing is written without a target."""
    await hass.services.async_call(
        DOMAIN, "write_tag", {"tag": "lc00_qx00", "value": "0"}, blocking=True
    )

    assert controller.writes == []


async def test_service_single_entity_id(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a single entity id (as used in YAML) is accepted."""
    await hass.services.async_call(
        DOMAIN, "home_event", {"entity_id": LIGHT}, blocking=True
    )

    assert controller.writes == [("c1000.smartphone_home_event", "1")]


async def test_precede_event_time_as_float(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the number selector value (a float) is written as whole minutes."""
    await hass.services.async_call(
        DOMAIN, "precede_event", {"entity_id": LIGHT, "time": 10.0}, blocking=True
    )

    assert controller.written("c1000.smartphone_precede_minutes") == ["10"]


@pytest.mark.parametrize(
    ("service", "data"),
    [
        ("precede_event", {}),
        ("precede_event", {"time": 0}),
        ("write_tag", {"tag": "lc00_qx00"}),
        ("home_event", {"entity_id": "not an entity"}),
    ],
)
async def test_service_invalid_data(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    service: str,
    data: dict,
) -> None:
    """Test invalid service data is rejected."""
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)

    assert controller.writes == []


async def test_target_of_similar_address(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test an entity of c10000 is not also taken for c1000."""
    await add_controller(hass, controller, 10000)

    await hass.services.async_call(
        DOMAIN,
        "write_tag",
        {
            "entity_id": ["light.lights_light_c10000_lc00_qx00_light"],
            "tag": "lc00_qx00",
            "value": "0",
        },
        blocking=True,
    )

    assert controller.writes == [("c10000.lc00_qx00", "0")]


async def test_renamed_entity(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test an entity id without the controller address still finds it."""
    er.async_get(hass).async_update_entity(LIGHT, new_entity_id="light.kitchen")

    await hass.services.async_call(
        DOMAIN, "home_event", {"entity_id": "light.kitchen"}, blocking=True
    )

    assert controller.writes == [("c1000.smartphone_home_event", "1")]


async def test_writes_through_targeted_controller(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test each controller is written through its own connection."""
    second = await add_controller(hass, controller, 1001)
    first_cybro = init_integration.runtime_data.cybro
    second_cybro = second.runtime_data.cybro

    with (
        patch.object(first_cybro, "write_var", wraps=first_cybro.write_var) as first,
        patch.object(
            second_cybro, "write_var", wraps=second_cybro.write_var
        ) as second_write,
    ):
        await hass.services.async_call(
            DOMAIN, "home_event", {"entity_id": LIGHT}, blocking=True
        )

    first.assert_called_once_with("c1000.smartphone_home_event", "1")
    second_write.assert_not_called()


async def test_target_after_other_controller_unloaded(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the actions keep working when the last set up controller unloads."""
    second = await add_controller(hass, controller, 1001)
    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()

    await hass.services.async_call(
        DOMAIN, "home_event", {"entity_id": LIGHT}, blocking=True
    )

    assert controller.writes == [("c1000.smartphone_home_event", "1")]


async def test_target_not_loaded(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a target whose controller isn't loaded is an error, not ignored."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, "home_event", {"entity_id": LIGHT}, blocking=True
        )

    assert controller.writes == []


async def test_target_partly_not_loaded(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test nothing is written if one of the targeted controllers isn't loaded."""
    second = await add_controller(hass, controller, 1001)
    device_id = (
        er.async_get(hass)
        .async_get("light.lights_light_c1001_lc00_qx00_light")
        .device_id
    )
    assert await hass.config_entries.async_unload(second.entry_id)
    await hass.async_block_till_done()

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "home_event",
            {"entity_id": LIGHT, "device_id": device_id},
            blocking=True,
        )

    assert controller.writes == []


async def test_target_of_other_integration(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test an entity of another integration doesn't stop the write."""
    er.async_get(hass).async_get_or_create("light", "demo", "other")

    await hass.services.async_call(
        DOMAIN,
        "home_event",
        {"entity_id": [LIGHT, "light.demo_other"]},
        blocking=True,
    )

    assert controller.writes == [("c1000.smartphone_home_event", "1")]
