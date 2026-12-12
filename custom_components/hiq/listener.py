"""Keep the IP of directly connected controllers up to date.

Controllers send socket (and push) frames to port 8442 on their own
(docs/abus-notes.md, S3), they answer the scan, and Home Assistant sees their
DHCP leases. These only update configured entries and never create flows:
devices that send sockets but don't answer requests must not be offered.

Any device on the network can send a frame with the NAD of a controller, so
an IP seen this way is only a hint. A static IP moves to it only if the
controller doesn't answer at its IP twice, IP_MOVE_CONFIRM apart, and then
answers at the new one, eg: after it got a new DHCP lease. The answer at the
new IP can be forged too (the password is sent in clear and only echoed), so
this keeps a working or restarting controller in place, not one that is gone.
Entries found by broadcast are left to cybro: when the learned IP stops
answering, it broadcasts again.
"""

from __future__ import annotations

import time
from datetime import datetime

from cybro import CybroError
from cybro.abus import AbusClient
from cybro.abus import AbusResponseError
from cybro.abus import AbusTransport
from cybro.abus.frame import Direction
from cybro.abus.frame import Frame
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.const import CONF_IP_ADDRESS
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util.hass_dict import HassKey

from .const import CONF_CONNECTION
from .const import CONNECTION_DIRECT
from .const import DOMAIN
from .const import IP_MOVE_CONFIRM
from .const import IP_MOVE_RETRY
from .const import LOGGER

# entry id -> time.monotonic() from when a new IP may be checked again
DATA_IP_CHECKS: HassKey[dict[str, float]] = HassKey(f"{DOMAIN}_ip_checks")

# results of a check of a new IP
MOVE_DONE = "done"
MOVE_WAIT = "wait"
MOVE_REFUSED = "refused"


@callback
def async_ip_seen(hass: HomeAssistant, nad: int, ip: str) -> bool:
    """Check if a static IP of the controller moved, False if it has no entries."""
    entries = [
        entry
        for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if entry.options.get(CONF_ADDRESS) == nad
        and entry.options.get(CONF_CONNECTION) == CONNECTION_DIRECT
    ]
    for entry in entries:
        static_ip = entry.options.get(CONF_IP_ADDRESS)
        if static_ip is not None and static_ip != ip:
            _async_check_ip(hass, entry, ip)
    return bool(entries)


@callback
def _async_check_ip(hass: HomeAssistant, entry: ConfigEntry, ip: str) -> None:
    """Start a check of the new IP, one at a time and not right after a refusal."""
    checks = hass.data.setdefault(DATA_IP_CHECKS, {})
    if checks.get(entry.entry_id, 0) > time.monotonic():
        return
    checks[entry.entry_id] = float("inf")
    hass.async_create_background_task(
        _async_check(hass, entry, ip, confirm=False), f"hiq check IP of {entry.title}"
    )


async def _async_check(
    hass: HomeAssistant, entry: ConfigEntry, ip: str, *, confirm: bool
) -> None:
    """Check the new IP, check again later if the old IP doesn't answer."""
    checks = hass.data[DATA_IP_CHECKS]
    result = MOVE_REFUSED
    try:
        result = await _async_ip_moved(hass, entry, ip, confirm=confirm)
    finally:
        if result == MOVE_WAIT:

            @callback
            def _async_again(_now: datetime) -> None:
                hass.async_create_background_task(
                    _async_check(hass, entry, ip, confirm=True),
                    f"hiq check IP of {entry.title} again",
                )

            async_call_later(hass, IP_MOVE_CONFIRM, _async_again)
        elif result == MOVE_DONE:
            checks.pop(entry.entry_id, None)
        else:
            checks[entry.entry_id] = time.monotonic() + IP_MOVE_RETRY.total_seconds()


async def _async_ip_moved(
    hass: HomeAssistant, entry: ConfigEntry, ip: str, *, confirm: bool
) -> str:
    """Store the new IP if the controller answers there and no longer at its IP.

    The old IP must not answer twice, IP_MOVE_CONFIRM apart: a controller
    that restarts or is off for a moment keeps its IP. Returns MOVE_DONE,
    MOVE_WAIT (check again later) or MOVE_REFUSED.
    """
    from .transport import async_scan_transport  # noqa: PLC0415 (imports this)

    options = entry.options
    nad, old_ip = options[CONF_ADDRESS], options[CONF_IP_ADDRESS]
    password = options.get(CONF_PASSWORD)
    try:
        async with async_scan_transport(hass) as transport:
            if await _async_ping(transport, nad, old_ip, password) is not None:
                LOGGER.warning(
                    "Controller c%s still answers at %s, ignored a frame or scan"
                    " answer from %s with its address",
                    nad,
                    old_ip,
                    ip,
                )
                return MOVE_REFUSED
            if not confirm:
                LOGGER.debug(
                    "c%s doesn't answer at %s, checking %s again in %s",
                    nad,
                    old_ip,
                    ip,
                    IP_MOVE_CONFIRM,
                )
                return MOVE_WAIT
            if not await _async_ping(transport, nad, ip, password):
                LOGGER.debug("c%s doesn't answer at %s nor at %s", nad, old_ip, ip)
                return MOVE_REFUSED
    except OSError as err:
        LOGGER.debug("Can't check the IP of c%s: %s", nad, err)
        return MOVE_REFUSED
    # the entry may have been changed or removed meanwhile
    if (
        hass.config_entries.async_get_entry(entry.entry_id) is None
        or entry.options.get(CONF_IP_ADDRESS) != old_ip
    ):
        return MOVE_REFUSED
    LOGGER.info("Controller c%s moved from %s to %s", nad, old_ip, ip)
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_IP_ADDRESS: ip}
    )
    # set up again with the new IP
    hass.config_entries.async_schedule_reload(entry.entry_id)
    return MOVE_DONE


async def _async_ping(
    transport: AbusTransport, nad: int, ip: str, password: int | None
) -> bool | None:
    """Ping the controller at the IP: True if it answers, False if it refuses.

    None if there is no answer. A refusal (eg: another password) is still a
    controller with that NAD at the IP.
    """
    try:
        await AbusClient(transport, nad, ip=ip, password=password).ping()
    except AbusResponseError:
        return False
    except CybroError:
        return None
    return True


@callback
def async_frame_received(
    hass: HomeAssistant, frame: Frame, addr: tuple[str, int]
) -> None:
    """Handle a frame that answers no request of the integration."""
    # push, socket and broadcast frames; requests of other A-bus masters (scgi
    # servers) and their answers don't tell where the controller is
    if frame.to_nad == 0 and frame.direction == Direction.ACK:
        if async_ip_seen(hass, frame.from_nad, addr[0]):
            LOGGER.debug("c%s sent a %s from %s", frame.from_nad, frame.kind, addr[0])
