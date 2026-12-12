"""Tests for the frames controllers send on their own (sockets, push)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from unittest.mock import patch

import pytest
from cybro.abus.frame import Command, Direction, Frame
from cybro.testing import FakeAbusController
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hiq.const import DOMAIN
from custom_components.hiq.transport import async_current_transport

from .common import confirm_ip_move
from .const import NAD, OPTIONS
from .fake_abus import direct_entry, start_hiq_controller


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def _received(hass: HomeAssistant, count: int) -> None:
    """Wait until the shared socket received count more frames."""
    transport = async_current_transport(hass)
    target = transport.rx_count + count
    async with asyncio.timeout(1):
        while transport.rx_count < target:
            await asyncio.sleep(0.01)
    # a new IP of an entry is checked in a background task
    await hass.async_block_till_done(wait_background_tasks=True)


async def _send(
    hass: HomeAssistant, sender: FakeAbusController, send: Callable[[], None]
) -> None:
    send()
    await _received(hass, 1)


async def test_static_ip_updated(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a socket frame fixes the static IP of an entry that can't connect."""
    await _setup(hass, direct_entry())
    moved = await start_hiq_controller(
        NAD + 1, host="127.0.0.2", port=abus_controller.port
    )
    entry = direct_entry(NAD + 1, ip_address="127.0.0.9")
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    addr = async_current_transport(hass).local_addr

    await _send(hass, moved, lambda: moved.send_socket(addr, 3, b"\x01"))
    # the old IP must not answer twice
    assert entry.options["ip_address"] == "127.0.0.9"
    await confirm_ip_move(hass)

    assert entry.options["ip_address"] == "127.0.0.2"
    # set up again at once with the new IP, not with the next setup retry
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    moved.close()


async def test_learned_ip_not_taken(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a frame doesn't move an entry without static IP, cybro finds it."""
    entry = direct_entry(ip_address=None)
    await _setup(hass, entry)
    client = entry.runtime_data.cybro.client
    assert client.ip == "127.0.0.1"
    moved = await start_hiq_controller(NAD, host="127.0.0.2", port=0)
    addr = async_current_transport(hass).local_addr

    await _send(hass, moved, lambda: moved.send_push(addr))

    assert client.ip == "127.0.0.1"
    assert entry.options == {"address": NAD, "connection": "direct"}
    moved.close()


async def test_forged_frame_ignored(
    hass: HomeAssistant,
    abus_controller: FakeAbusController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a frame with the NAD of a controller that still answers moves nothing."""
    entry = direct_entry()
    await _setup(hass, entry)
    forger = await start_hiq_controller(NAD, host="127.0.0.2", port=0)
    addr = async_current_transport(hass).local_addr

    await _send(hass, forger, lambda: forger.send_push(addr))
    # checked again only after a while
    await _send(hass, forger, lambda: forger.send_push(addr))

    assert entry.options["ip_address"] == "127.0.0.1"
    assert entry.state is ConfigEntryState.LOADED
    assert caplog.text.count(f"Controller c{NAD} still answers at 127.0.0.1") == 1
    forger.close()


async def test_new_ip_must_answer(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a static IP doesn't move to an IP where the controller doesn't answer."""
    # keeps the shared socket open
    await _setup(hass, direct_entry())
    entry = direct_entry(NAD + 1, ip_address="127.0.0.9")
    await _setup(hass, entry)
    # sends with the NAD, answers only as another controller
    sender = await start_hiq_controller(
        NAD + 2, host="127.0.0.2", port=abus_controller.port
    )
    addr = async_current_transport(hass).local_addr
    frame = Frame(NAD + 1, 0, 0, Direction.ACK, 1, b"")

    await _send(hass, sender, lambda: sender.send_frame(frame, addr))
    await confirm_ip_move(hass)

    assert entry.options["ip_address"] == "127.0.0.9"
    sender.close()


async def test_other_frames_ignored(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test unknown NADs, scgi entries and requests of other masters change nothing."""
    entry = direct_entry()
    await _setup(hass, entry)
    scgi = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        unique_id="c2000",
        options={**OPTIONS, "address": 2000},
    )
    scgi.add_to_hass(hass)
    sender = await start_hiq_controller(2000, host="127.0.0.2", port=0)
    addr = async_current_transport(hass).local_addr

    # a device that sends sockets but doesn't answer (c13049898)
    sender.nad = 13049898
    await _send(hass, sender, lambda: sender.send_socket(addr, 24))
    # an scgi entry is reached through the scgi server
    sender.nad = 2000
    await _send(hass, sender, lambda: sender.send_socket(addr, 4))
    # an scgi server (source NAD 1003) searching the controller
    await _send(
        hass,
        sender,
        lambda: sender.send_frame(Frame.request(1003, NAD, 1, Command.PING), addr),
    )

    assert entry.options["ip_address"] == "127.0.0.1"
    assert scgi.options == {**OPTIONS, "address": 2000}
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []
    sender.close()


async def test_new_ip_refuses_password(
    hass: HomeAssistant, abus_controller: FakeAbusController
) -> None:
    """Test a static IP doesn't move to a controller refusing the password."""
    await _setup(hass, direct_entry())
    entry = direct_entry(NAD + 1, ip_address="127.0.0.9", password=1234)
    await _setup(hass, entry)
    other = await start_hiq_controller(
        NAD + 1, host="127.0.0.2", port=abus_controller.port
    )
    other.password = 4321
    addr = async_current_transport(hass).local_addr

    await _send(hass, other, lambda: other.send_push(addr))
    await confirm_ip_move(hass)

    assert entry.options["ip_address"] == "127.0.0.9"
    other.close()


async def test_restarting_controller_keeps_ip(
    hass: HomeAssistant,
    abus_controller: FakeAbusController,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a controller that answers again at the second check keeps its IP."""
    entry = direct_entry()
    await _setup(hass, entry)
    forger = await start_hiq_controller(
        NAD, host="127.0.0.2", port=abus_controller.port
    )
    addr = async_current_transport(hass).local_addr

    # the controller restarts: no answer at the first check
    with patch.object(abus_controller, "datagram_received"):
        await _send(hass, forger, lambda: forger.send_push(addr))
    await confirm_ip_move(hass)

    assert entry.options["ip_address"] == "127.0.0.1"
    assert f"Controller c{NAD} still answers at 127.0.0.1" in caplog.text
    forger.close()
