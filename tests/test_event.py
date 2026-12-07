"""Tests for socket 1 of the HIQ program: button events and faster states."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
from cybro.abus import encode_socket_values
from cybro.testing import FakeAbusController
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed_exact,
)

from custom_components.hiq.const import DOMAIN
from custom_components.hiq.event import input_number
from custom_components.hiq.transport import async_current_transport

from .const import NAD
from .common import refresh
from .fake_abus import (
    SOCKET_VARS,
    TRANSPORT,
    direct_entry,
    hiq_variables,
    start_hiq_controller,
)
from .fake_controller import HIQ_TAGS, FakeController
from .test_direct import LIGHT, setup_entry

# lc01 has a general error
INPUTS = {"lc00_ix03": "0", "lc01_ix00": "0", "ld01_ix03": "0"}


@pytest.fixture
async def socket_controller(
    socket_enabled: None,
) -> AsyncGenerator[FakeAbusController]:
    """Return a controller whose program has socket 1 and button inputs."""
    fake = await start_hiq_controller(NAD, HIQ_TAGS | INPUTS, extra=SOCKET_VARS)
    with (
        patch(f"{TRANSPORT}.BIND_HOST", "127.0.0.1"),
        patch(f"{TRANSPORT}.LOCAL_PORT", 0),
        patch(f"{TRANSPORT}.CONTROLLER_PORT", fake.port),
        patch(f"{TRANSPORT}.BROADCAST", "127.0.0.1"),
    ):
        yield fake
    fake.close()


async def send(
    hass: HomeAssistant,
    sender: FakeAbusController,
    command: int,
    argument_0: int = 0,
    argument_1: int = 0,
    *,
    req: int = 1,
    from_nad: int | None = None,
) -> None:
    """Send a socket 1 message and wait until it is handled."""
    body = encode_socket_values(
        bits=[req],
        ints=[command, argument_0, argument_1, 0, 0],
        longs=[sender.nad if from_nad is None else from_nad, 0],
    )
    assert len(body) == 19
    transport = async_current_transport(hass)
    target = transport.rx_count + 1
    sender.send_socket(transport.local_addr, 1, body)
    async with asyncio.timeout(1):
        while transport.rx_count < target:
            await asyncio.sleep(0.01)
    await hass.async_block_till_done()


def event_entity(hass: HomeAssistant, var: str) -> str | None:
    """Return the entity id of the button input of a variable."""
    return er.async_get(hass).async_get_entity_id(
        "event", DOMAIN, f"c{NAD}.{var}_event"
    )


async def test_button_events(
    hass: HomeAssistant,
    socket_controller: FakeAbusController,
    enable_all_entities: None,
) -> None:
    """Test input events of LC and LD modules fire on their event entity."""
    await setup_entry(hass, direct_entry())
    lc_input = event_entity(hass, "lc00_ix03")
    ld_input = event_entity(hass, "ld01_ix03")
    assert lc_input == "event.lights_inputs_c1000_lc00_input_ix03"
    assert hass.states.get(lc_input).state == STATE_UNKNOWN

    await send(hass, socket_controller, 0, 3, 2)

    state = hass.states.get(lc_input)
    assert state.attributes["event_type"] == "long_press_start"
    assert state.attributes["event_types"] == [
        "press_start",
        "press_end",
        "long_press_start",
        "long_press_end",
    ]
    assert state.attributes["device_class"] == "button"
    assert hass.states.get(ld_input).state == STATE_UNKNOWN

    # socket_req only makes the program send the socket, it is not checked
    await send(hass, socket_controller, 0, 113, 1, req=0)

    assert hass.states.get(ld_input).attributes["event_type"] == "press_end"


@pytest.mark.parametrize(("var", "number"), [("lc00_ix03", 3), ("ld01_ix03", 113)])
@pytest.mark.parametrize(
    ("event", "event_type"),
    [
        (0, "press_start"),
        (1, "press_end"),
        (2, "long_press_start"),
        (3, "long_press_end"),
    ],
)
async def test_event_types(
    hass: HomeAssistant,
    socket_controller: FakeAbusController,
    enable_all_entities: None,
    var: str,
    number: int,
    event: int,
    event_type: str,
) -> None:
    """Test every event type of LC and LD inputs."""
    await setup_entry(hass, direct_entry())

    await send(hass, socket_controller, 0, number, event)

    state = hass.states.get(event_entity(hass, var))
    assert state.attributes["event_type"] == event_type


async def test_ignored_messages(
    hass: HomeAssistant,
    socket_controller: FakeAbusController,
    enable_all_entities: None,
) -> None:
    """Test messages that are no input event of this controller fire nothing."""
    await setup_entry(hass, direct_entry())
    lc_input = event_entity(hass, "lc00_ix03")

    # message of another controller in the socket
    await send(hass, socket_controller, 0, 3, 0, from_nad=NAD + 1)
    # unknown event types, input without entity, another command
    await send(hass, socket_controller, 0, 3, 4)
    await send(hass, socket_controller, 0, 3, -1)
    await send(hass, socket_controller, 0, 4, 0)
    await send(hass, socket_controller, 4, 3, 1)
    # another controller sends socket 1
    other = await start_hiq_controller(NAD + 1, extra=SOCKET_VARS)
    await send(hass, other, 0, 3, 0)
    other.close()

    assert hass.states.get(lc_input).state == STATE_UNKNOWN


@pytest.mark.parametrize("ip", ["127.0.0.1", None], ids=["static", "broadcast"])
async def test_forged_socket_dropped(
    hass: HomeAssistant,
    socket_controller: FakeAbusController,
    enable_all_entities: None,
    ip: str | None,
) -> None:
    """Test a socket with the controller's NAD from another IP fires nothing."""
    entry = direct_entry(ip_address=ip)
    await setup_entry(hass, entry)
    client = hass.data[DOMAIN][entry.entry_id].cybro.client
    assert client.ip == "127.0.0.1"
    lc_input = event_entity(hass, "lc00_ix03")
    forger = await start_hiq_controller(
        NAD, host="127.0.0.2", port=socket_controller.port, extra=SOCKET_VARS
    )

    await send(hass, forger, 0, 3, 2)

    assert hass.states.get(lc_input).state == STATE_UNKNOWN
    # the polls stay with the controller
    assert client.ip == "127.0.0.1"
    # from the controller's address
    await send(hass, socket_controller, 0, 3, 2)
    assert hass.states.get(lc_input).attributes["event_type"] == "long_press_start"
    forger.close()


async def test_event_limit(
    hass: HomeAssistant,
    socket_controller: FakeAbusController,
    enable_all_entities: None,
) -> None:
    """Test input events beyond the limit per second are dropped."""
    with patch("custom_components.hiq.coordinator.INPUT_EVENT_LIMIT", 2):
        await setup_entry(hass, direct_entry())
    lc_input = event_entity(hass, "lc00_ix03")
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    for event in (0, 1, 2):
        await send(hass, socket_controller, 0, 3, event)

    fired = [
        change.data["new_state"].attributes["event_type"]
        for change in changes
        if change.data["entity_id"] == lc_input
    ]
    assert fired == ["press_start", "press_end"]


async def test_entities(
    hass: HomeAssistant, socket_controller: FakeAbusController
) -> None:
    """Test inputs of working modules only, disabled by default."""
    await setup_entry(hass, direct_entry())

    entry = er.async_get(hass).async_get(event_entity(hass, "lc00_ix03"))
    assert entry.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert event_entity(hass, "ld01_ix03") is not None
    assert event_entity(hass, "lc01_ix00") is None


async def test_refresh_after_a_second(
    hass: HomeAssistant, socket_controller: FakeAbusController
) -> None:
    """Test socket messages refresh the values once, not before a second."""
    entry = direct_entry()
    await setup_entry(hass, entry)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    assert hass.states.get(LIGHT).state == "on"
    socket_controller["lc00_qx00"] = 0

    with patch.object(
        coordinator.cybro, "update", wraps=coordinator.cybro.update
    ) as update:
        await send(hass, socket_controller, 4, 3, 1)
        await send(hass, socket_controller, 0, 3, 0)
        async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(seconds=0.5))
        await hass.async_block_till_done()
        assert hass.states.get(LIGHT).state == "on"

        async_fire_time_changed_exact(hass, dt_util.utcnow() + timedelta(seconds=1.1))
        await hass.async_block_till_done()

    assert update.call_count == 1
    assert hass.states.get(LIGHT).state == "off"


async def test_no_socket(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a program without socket 1 variables gets no socket and no events."""
    entry = direct_entry()
    await setup_entry(hass, entry)

    assert not hass.data[DOMAIN][entry.entry_id].has_socket
    assert not hass.states.async_entity_ids("event")


async def test_scgi_no_socket(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test entries using the scgi server get no socket and no events."""
    assert not hass.data[DOMAIN][init_integration.entry_id].has_socket
    assert not hass.states.async_entity_ids("event")


async def test_reload_removes_handler(
    hass: HomeAssistant, socket_controller: FakeAbusController
) -> None:
    """Test an unloaded entry leaves no socket handler on the shared transport."""
    # the second controller keeps the transport open
    second_controller = await start_hiq_controller(
        NAD + 1, host="127.0.0.2", port=socket_controller.port
    )
    await setup_entry(hass, direct_entry(NAD + 1, ip_address="127.0.0.2"))
    callbacks = async_current_transport(hass)._callbacks
    count = len(callbacks)
    entry = direct_entry()
    await setup_entry(hass, entry)
    assert len(callbacks) == count + 1

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert async_current_transport(hass)._callbacks is callbacks
    assert len(callbacks) == count + 1
    assert hass.data[DOMAIN][entry.entry_id].has_socket
    second_controller.close()


@pytest.mark.parametrize(
    ("key", "number"),
    [
        ("c1000.lc00_ix00", 0),
        ("c1000.lc07_ix09", 79),
        ("c1000.ld00_ix00", 100),
        ("c1000.ld03_ix09", 139),
        ("c1000.lc08_ix00", None),
        ("c1000.ld04_ix00", None),
        ("c1000.lc00_ix10", None),
        ("c1000.lc00_qx00", None),
        ("c1000.th00_ix00", None),
    ],
)
def test_input_number(key: str, number: int | None) -> None:
    """Test the input numbers of the program."""
    assert input_number(key) == number


async def test_new_program_reloads(
    hass: HomeAssistant,
    abus_controller: FakeAbusController,
    enable_all_entities: None,
) -> None:
    """Test a new program sets up the socket and the inputs it has."""
    entry = direct_entry()
    await setup_entry(hass, entry)
    assert not hass.states.async_entity_ids("event")
    # a new program with button inputs and socket 1
    abus_controller.load_program(
        hiq_variables(HIQ_TAGS | INPUTS) + SOCKET_VARS, datetime(2026, 12, 6, 9, 0)
    )

    await refresh(hass, entry)
    await hass.async_block_till_done()

    assert hass.data[DOMAIN][entry.entry_id].has_socket
    assert event_entity(hass, "lc00_ix03") is not None
    # the new program doesn't reload again
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await refresh(hass, entry)
    reload.assert_not_called()


async def test_scgi_new_program_reloads(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a new program on a controller of the scgi server reloads the entry."""
    with patch.object(hass.config_entries, "async_schedule_reload") as reload:
        await refresh(hass, init_integration)
        # no program for a while, then the same one
        controller.values[f"c{NAD}.sys.timestamp"] = "?"
        await refresh(hass, init_integration)
        controller.values[f"c{NAD}.sys.timestamp"] = "2026-10-02 12:00:00"
        await refresh(hass, init_integration)
        reload.assert_not_called()
        controller.values[f"c{NAD}.sys.timestamp"] = "2026-12-06 09:00:00"
        await refresh(hass, init_integration)

    reload.assert_called_once_with(init_integration.entry_id)
