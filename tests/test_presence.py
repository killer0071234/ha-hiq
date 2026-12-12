"""Tests of the presence signal sent for persons in zones."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from cybro import CybroError
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.hiq.const import DOMAIN

from .const import NAD, OPTIONS, TITLE, UNIQUE_ID
from .fake_controller import HIQ_TAGS, FakeController

SIGNAL = f"c{NAD}.smartphone_presence_signal"
ENABLE = f"c{NAD}.presence_phone_enable"
ISSUE_PREFIX = "presence_phone_disabled_"
PRESENCE = {"presence_persons": ["person.anna"], "presence_zones": ["zone.home"]}


def _controller(
    aioclient_mock: AiohttpClientMocker, enabled: str = "1"
) -> FakeController:
    fake = FakeController(
        HIQ_TAGS | {"smartphone_presence_signal": "0", "presence_phone_enable": enabled}
    )
    fake.register(aioclient_mock)
    return fake


@pytest.fixture
def controller(aioclient_mock: AiohttpClientMocker) -> FakeController:
    """Return a controller of an HIQ program with smartphone presence on."""
    return _controller(aioclient_mock)


def _zone(hass: HomeAssistant, zone: str, *persons: str) -> None:
    hass.states.async_set(zone, str(len(persons)), {"persons": list(persons)})


async def _setup(hass: HomeAssistant, options: dict) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=TITLE,
        unique_id=UNIQUE_ID,
        data={},
        options=OPTIONS | options,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _issues(hass: HomeAssistant) -> list[str]:
    return [
        issue_id
        for domain, issue_id in ir.async_get(hass).issues
        if domain == DOMAIN and issue_id.startswith(ISSUE_PREFIX)
    ]


async def test_signal_written_while_present(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test every refresh writes the signal while a person is in a zone."""
    _zone(hass, "zone.home", "person.anna")
    entry = await _setup(hass, PRESENCE)
    controller.writes.clear()

    await _refresh(hass, entry)
    await _refresh(hass, entry)

    assert controller.written(SIGNAL) == ["1", "1"]


@pytest.mark.parametrize(
    ("zone", "persons"),
    [
        ("zone.home", ["person.bob"]),
        ("zone.home", []),
        ("zone.work", ["person.anna"]),
    ],
)
async def test_no_signal_while_away(
    hass: HomeAssistant, controller: FakeController, zone: str, persons: list[str]
) -> None:
    """Test nothing is written while the persons are in no chosen zone."""
    _zone(hass, zone, *persons)
    entry = await _setup(hass, PRESENCE)

    await _refresh(hass, entry)

    assert controller.written(SIGNAL) == []


async def test_any_zone_and_person(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test one of several persons in one of several zones is present."""
    _zone(hass, "zone.home")
    _zone(hass, "zone.garden", "person.bob")
    entry = await _setup(
        hass,
        {
            "presence_persons": ["person.anna", "person.bob"],
            "presence_zones": ["zone.home", "zone.garden"],
        },
    )
    controller.writes.clear()

    await _refresh(hass, entry)

    assert controller.written(SIGNAL) == ["1"]


async def test_arrival_writes_at_once(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test coming home writes the signal without waiting for the next poll."""
    _zone(hass, "zone.home")
    await _setup(hass, PRESENCE)
    assert controller.written(SIGNAL) == []

    _zone(hass, "zone.home", "person.anna")
    await hass.async_block_till_done()

    assert controller.written(SIGNAL) == ["1"]


async def test_leaving_stops_the_signal(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test leaving writes nothing: the controller's timeout turns presence off."""
    _zone(hass, "zone.home", "person.anna")
    entry = await _setup(hass, PRESENCE)
    controller.writes.clear()

    _zone(hass, "zone.home")
    await hass.async_block_till_done()
    await _refresh(hass, entry)

    assert controller.writes == []


async def test_not_set_up(hass: HomeAssistant, controller: FakeController) -> None:
    """Test without persons nothing is written and nothing is listened to."""
    _zone(hass, "zone.home", "person.anna")
    entry = await _setup(hass, {})

    await _refresh(hass, entry)

    assert controller.written(SIGNAL) == []
    assert not entry.runtime_data.async_setup_presence()


async def test_repair_when_disabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test a repair turns on presence_phone_enable, then the issue is gone."""
    controller = _controller(aioclient_mock, enabled="0")
    _zone(hass, "zone.home")
    entry = await _setup(hass, PRESENCE)
    await _refresh(hass, entry)
    [issue_id] = _issues(hass)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, issue_id)
    assert issue.is_fixable
    assert issue.translation_placeholders == {"controller": f"c{NAD}"}

    assert await async_setup_component(hass, "repairs", {})
    flows = hass.data["repairs"]["flow_manager"]
    result = await flows.async_init(DOMAIN, data={"issue_id": issue_id})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "confirm"
    result = await flows.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert controller.written(ENABLE) == ["1"]
    assert _issues(hass) == []


async def test_repair_still_disabled(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the repair aborts if the controller keeps the value off."""
    controller = _controller(aioclient_mock, enabled="0")
    entry = await _setup(hass, PRESENCE)
    await _refresh(hass, entry)
    [issue_id] = _issues(hass)
    # eg: the program resets the value at once
    controller.values = _KeepOff(controller.values, ENABLE)

    assert await async_setup_component(hass, "repairs", {})
    flows = hass.data["repairs"]["flow_manager"]
    result = await flows.async_init(DOMAIN, data={"issue_id": issue_id})
    result = await flows.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "still_disabled"
    assert _issues(hass) == [issue_id]


async def _start_repair(hass: HomeAssistant, issue_id: str) -> dict:
    assert await async_setup_component(hass, "repairs", {})
    return await hass.data["repairs"]["flow_manager"].async_init(
        DOMAIN, data={"issue_id": issue_id}
    )


async def test_repair_write_failed(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the repair aborts when the value can't be written, the issue stays."""
    _controller(aioclient_mock, enabled="0")
    entry = await _setup(hass, PRESENCE)
    await _refresh(hass, entry)
    [issue_id] = _issues(hass)
    result = await _start_repair(hass, issue_id)

    with patch.object(
        entry.runtime_data.cybro, "write_var", side_effect=CybroError("timeout")
    ):
        result = await hass.data["repairs"]["flow_manager"].async_configure(
            result["flow_id"], {}
        )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "write_failed"
    assert _issues(hass) == [issue_id]


async def test_repair_entry_unloaded(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the repair aborts when the entry was unloaded after it was opened."""
    _controller(aioclient_mock, enabled="0")
    entry = await _setup(hass, PRESENCE)
    await _refresh(hass, entry)
    [issue_id] = _issues(hass)
    result = await _start_repair(hass, issue_id)
    assert result["step_id"] == "confirm"

    assert await hass.config_entries.async_unload(entry.entry_id)
    result = await hass.data["repairs"]["flow_manager"].async_configure(
        result["flow_id"], {}
    )

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_loaded"


class _KeepOff(dict):
    """Values of a controller which never takes a write of one variable."""

    def __init__(self, values: dict[str, str], name: str) -> None:
        super().__init__(values)
        self._name = name

    def __setitem__(self, key: str, value: str) -> None:
        super().__setitem__(key, "0" if key == self._name else value)


async def test_no_repair_without_persons(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test the disabled signal raises no issue while presence isn't set up."""
    _controller(aioclient_mock, enabled="0")
    entry = await _setup(hass, {})
    await _refresh(hass, entry)

    assert _issues(hass) == []


async def test_repair_removed_with_unload(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Test unloading the entry removes its issue, a setup checks again."""
    _controller(aioclient_mock, enabled="0")
    entry = await _setup(hass, PRESENCE)
    await _refresh(hass, entry)
    assert _issues(hass)

    assert await hass.config_entries.async_unload(entry.entry_id)

    assert _issues(hass) == []


async def test_options_flow_presence(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test the presence step stores persons and zones, no person turns it off."""
    _zone(hass, "zone.home", "person.anna")
    entry = await _setup(hass, {})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "presence"}
    )
    assert result["step_id"] == "presence"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"presence_zones": []}
    )
    assert result["errors"] == {"base": "presence_no_zone"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], PRESENCE
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options["presence_persons"] == ["person.anna"]
    controller.writes.clear()
    await _refresh(hass, entry)
    assert controller.written(SIGNAL) == ["1"]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "presence"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"presence_persons": [], "presence_zones": ["zone.home"]}
    )
    await hass.async_block_till_done()
    assert "presence_persons" not in entry.options
    controller.writes.clear()
    await _refresh(hass, entry)
    assert controller.written(SIGNAL) == []
