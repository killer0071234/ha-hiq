"""DataUpdateCoordinator for HIQ-Home."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import asdict
from datetime import timedelta
from collections.abc import Callable, Iterable, Mapping
from typing import Any, overload
from cybro import Cybro
from cybro import CybroDirect
from cybro import CybroConnectionTimeoutError
from cybro import CybroError
from cybro import Device as HiqDevice
from cybro import VarType
from cybro.abus import AbusResponseError
from cybro.abus import AbusTransport
from cybro.abus import SocketMessage
from cybro.abus.frame import Direction
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.exceptions import HomeAssistantError
from homeassistant.const import CONF_ADDRESS
from homeassistant.const import CONF_HOST
from homeassistant.const import CONF_IP_ADDRESS
from homeassistant.const import CONF_PASSWORD
from homeassistant.const import CONF_PORT
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import Event
from homeassistant.core import EventStateChangedData
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.template import Template
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.update_coordinator import UpdateFailed

from .const import CONF_CONNECTION
from .const import CONF_PRESENCE_PERSONS
from .const import CONF_PRESENCE_ZONES
from .const import CONNECTION_DIRECT
from .const import DEFAULT_HOST
from .const import DEFAULT_PRESENCE_ZONES
from .const import DOMAIN
from .const import HIQ_SOCKET
from .const import INPUT_EVENT_LIMIT
from .const import SKIPPED_UNIT_OK_POLLS
from .const import INPUT_EVENT_TYPES
from .const import ISSUE_PRESENCE_PHONE_DISABLED
from .const import LOGGER
from .const import PRESENCE_PHONE_ENABLE_TAG
from .const import PRESENCE_SIGNAL_TAG
from .const import SCAN_INTERVAL
from .const import SCAN_INTERVAL_ADDON
from .const import SCAN_INTERVAL_DIRECT
from .const import SOCKET_INPUT_EVENT
from .const import SOCKET_REFRESH_DELAY


def alc_variables(alc_file: str | None) -> dict[str, tuple[int, str]]:
    """Return size and type (eg: int, long, real) of the variables, by name.

    From the allocation file: Addr Id Array Offset Size Scope Type Name ...
    """
    variables: dict[str, tuple[int, str]] = {}
    for line in (alc_file or "").splitlines():
        fields = line.split()
        if line.startswith(";") or len(fields) < 8 or not fields[2].isdigit():
            continue
        variables[fields[7]] = (int(fields[2]), fields[6].lower())
    return variables


def is_real_variable(alc_file: str | None, tag: str) -> bool:
    """Return True if the variable (or array element) holds a real number."""
    variable = alc_variables(alc_file).get(tag.split("[")[0])
    return variable is not None and variable[1] == "real"


# The coordinator of a loaded entry is its runtime data, removed on unload
type HiqConfigEntry = ConfigEntry[HiqDataUpdateCoordinator]


def default_scan_interval(options: Mapping[str, Any]) -> timedelta:
    """Return the update interval of the connection, without the option."""
    if options.get(CONF_CONNECTION) == CONNECTION_DIRECT:
        return SCAN_INTERVAL_DIRECT
    if options[CONF_HOST] in (DEFAULT_HOST, "localhost", "127.0.0.1", "::1"):
        return SCAN_INTERVAL_ADDON
    return SCAN_INTERVAL


def scan_interval(options: Mapping[str, Any]) -> timedelta:
    """Return the update interval: the option, else that of the connection."""
    if (seconds := options.get(CONF_SCAN_INTERVAL)) is not None:
        return timedelta(seconds=seconds)
    return default_scan_interval(options)


def loaded_coordinator(
    hass: HomeAssistant, entry_id: str
) -> HiqDataUpdateCoordinator | None:
    """Return the coordinator of a loaded entry, None if it isn't loaded."""
    entry = hass.config_entries.async_get_entry(entry_id)
    return getattr(entry, "runtime_data", None)


class HiqDataUpdateCoordinator(DataUpdateCoordinator[HiqDevice]):
    """Class to manage fetching HIQ-Home device data (scgi server or direct)."""

    config_entry: HiqConfigEntry
    unique_id: str

    def __init__(
        self,
        hass: HomeAssistant,
        *,
        entry: ConfigEntry,
        transport: AbusTransport | None = None,
    ) -> None:
        """Initialize global HIQ-Home data updater.

        A directly connected controller (no scgi server) needs the transport.
        """
        options = entry.options
        self.cybro: Cybro | CybroDirect
        if options.get(CONF_CONNECTION) == CONNECTION_DIRECT:
            if transport is None:
                raise ValueError("A direct connection needs the A-bus transport")
            self.cybro = CybroDirect(
                transport,
                options[CONF_ADDRESS],
                ip=options.get(CONF_IP_ADDRESS),
                password=options.get(CONF_PASSWORD),
            )
            self._target = f"controller c{options[CONF_ADDRESS]}"
        else:
            self.cybro = Cybro(
                options[CONF_HOST],
                options[CONF_PORT],
                options[CONF_ADDRESS],
                session=async_get_clientsession(hass),
            )
            self._target = "Cybro scgi server"
        update_interval = scan_interval(options)
        self.unique_id = "c" + str(options[CONF_ADDRESS])
        self.unsub: Callable[[], None] | None = None
        self.device_id: str | None = None
        # identifiers of the devices this setup provides, the rest can be deleted
        self.provided_devices: set[tuple[str, str]] = set()
        # number of entities polling a variable
        self._var_users: dict[str, int] = {}
        # event entities of the button inputs, by input number
        self._input_listeners: dict[int, Callable[[str], None]] = {}
        # times of the last input events, for INPUT_EVENT_LIMIT
        self._event_times: deque[float] = deque(maxlen=INPUT_EVENT_LIMIT)
        # IP the controller last answered from (direct connection)
        self._controller_ip: str | None = None
        self.has_socket = False
        # transfer time of the controller's program, a new one reloads the entry
        self._program_timestamp: str | None = None
        # error flags of the units skipped at setup, with the polls they read 0
        self._skipped_units: dict[str, int] = {}
        # a reload of the entry is scheduled (a new coordinator is made then)
        self._reload_scheduled = False
        # presence: persons and the zones they are at home in
        self._presence_persons: list[str] = options.get(CONF_PRESENCE_PERSONS, [])
        self._presence_zones: list[str] = options.get(
            CONF_PRESENCE_ZONES, DEFAULT_PRESENCE_ZONES
        )

        # with the entry, async_shutdown runs when it is unloaded
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=update_interval,
        )

    async def _async_update_data(self) -> HiqDevice:
        """Fetch data from HIQ Controller."""
        await self._async_write_presence_signal()
        try:
            device = await self.cybro.update(
                full_update=not self.last_update_success, device_type=1
            )
        except CybroConnectionTimeoutError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="cannot_connect",
                translation_placeholders={"target": self._target, "error": str(error)},
            ) from error
        except AbusResponseError as error:
            if error.direction != Direction.DENIED:
                raise UpdateFailed(
                    translation_domain=DOMAIN,
                    translation_key="invalid_response",
                    translation_placeholders={
                        "target": self._target,
                        "error": str(error),
                    },
                ) from error
            # wrong or missing A-bus password: Home Assistant asks for it
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="access_denied",
                translation_placeholders={"controller": self.unique_id},
            ) from error
        except CybroError as error:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="invalid_response",
                translation_placeholders={"target": self._target, "error": str(error)},
            ) from error

        if isinstance(self.cybro, CybroDirect):
            self._controller_ip = self.cybro.client.ip
        self._check_program(device)
        self._check_skipped_units(device)
        self._check_presence_phone_enable(device)
        return device

    @property
    def presence_issue_id(self) -> str:
        """Return the id of the repair issue of a disabled presence signal."""
        return f"{ISSUE_PRESENCE_PHONE_DISABLED}_{self.config_entry.entry_id}"

    def is_present(self) -> bool:
        """Return True if one of the persons is in one of the zones."""
        for zone in self._presence_zones:
            if (state := self.hass.states.get(zone)) is None:
                continue
            in_zone = state.attributes.get("persons", [])
            if any(person in in_zone for person in self._presence_persons):
                return True
        return False

    @callback
    def async_setup_presence(self) -> Callable[[], None] | None:
        """Refresh at once when a person comes home, the refresh writes the signal.

        Return the function to stop listening, None if presence isn't set up.
        """
        if not self._presence_persons:
            return None

        @callback
        def zone_changed(event: Event[EventStateChangedData]) -> None:
            if self.is_present():
                self.hass.async_create_task(self.async_request_refresh())

        return async_track_state_change_event(
            self.hass, self._presence_zones, zone_changed
        )

    async def _async_write_presence_signal(self) -> None:
        """Write the smartphone presence signal while someone is present.

        Like the smartphone app: the controller reloads its presence timer with
        every signal and turns presence off when no signal came in time.
        """
        if not self._presence_persons or self.data is None or not self.is_present():
            return
        try:
            await self.cybro.write_var(f"{self.unique_id}.{PRESENCE_SIGNAL_TAG}", "1")
        except CybroError as error:
            # the update after it fails too, and reports the connection
            LOGGER.debug("Presence signal to %s failed: %s", self.unique_id, error)

    @callback
    def _check_presence_phone_enable(self, device: HiqDevice) -> None:
        """Raise a repair issue if the controller ignores the presence signal."""
        issue_id = self.presence_issue_id
        name = f"{self.unique_id}.{PRESENCE_PHONE_ENABLE_TAG}"
        if not self._presence_persons or name not in plc_vars(device):
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        if name not in self._var_users:
            # read with every poll from now on, the value comes with the next one
            self._var_users[name] = 1
            device.add_var(name)
            return
        var = device.vars.get(name)
        value = var.value if var is not None else None
        if value == "0":
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                data={"entry_id": self.config_entry.entry_id},
                is_fixable=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_PRESENCE_PHONE_DISABLED,
                translation_placeholders={"controller": self.unique_id},
            )
        elif value == "1":
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @callback
    def _check_program(self, device: HiqDevice) -> None:
        """Reload the entry when the controller got a new program.

        Units, entities and the socket are only set up from the program at
        setup: a new program may have other ones.
        """
        name = f"{self.unique_id}.sys.timestamp"
        if name not in self._var_users:
            # read with every poll from now on (also by the scgi server)
            self._var_users[name] = 1
            device.add_var(name)
        var = device.vars.get(name)
        if var is not None:
            timestamp = var.value
        else:
            timestamp = device.plc_info.timestamp if device.plc_info else ""
        # no program, or the controller isn't reached
        if timestamp in ("", "?", "None"):
            return
        if self._program_timestamp not in (None, timestamp):
            self.async_schedule_reload(f"has a new program (sent {timestamp})")
        self._program_timestamp = timestamp

    @callback
    def async_watch_skipped_units(self, error_flags: Iterable[str]) -> None:
        """Poll the error flags of units skipped at setup, to add them later.

        Entities are only made for units without an error, when one works
        again the entry is reloaded, which sets up its entities and device.
        """
        for name in error_flags:
            self._skipped_units[name] = 0
            self._var_users[name] = self._var_users.get(name, 0) + 1
            self.data.add_var(name)

    @callback
    def _check_skipped_units(self, device: HiqDevice) -> None:
        """Reload the entry when a skipped unit worked for a few polls."""
        for name, ok_polls in self._skipped_units.items():
            var = device.vars.get(name)
            ok_polls = ok_polls + 1 if var is not None and var.value == "0" else 0
            self._skipped_units[name] = ok_polls
            if ok_polls >= SKIPPED_UNIT_OK_POLLS:
                self.async_schedule_reload(f"has {name} cleared, adding its unit")

    @callback
    def async_schedule_reload(self, reason: str) -> None:
        """Reload the entry once, eg: when entities must be set up again."""
        if self._reload_scheduled:
            return
        self._reload_scheduled = True
        LOGGER.info("%s %s, reloading", self.unique_id, reason)
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)

    @callback
    def async_setup_socket(self) -> None:
        """Receive socket 1 of a directly connected HIQ controller.

        Only if all its variables are in the program, so a socket 1 of
        another program is never read as an HIQ message.
        """
        if not isinstance(self.cybro, CybroDirect):
            return
        program_vars = self.plc_vars
        if any(
            f"{self.unique_id}.{name}" not in program_vars
            for name, _ in HIQ_SOCKET.slots()
        ):
            return
        self._socket_refresh = Debouncer(
            self.hass,
            LOGGER,
            cooldown=SOCKET_REFRESH_DELAY,
            immediate=False,
            function=self.async_refresh,
        )
        self.cybro.add_socket(HIQ_SOCKET)
        self.cybro.on_socket(self._socket_received)
        self.has_socket = True

    @callback
    def async_add_input_listener(
        self, number: int, listener: Callable[[str], None]
    ) -> Callable[[], None]:
        """Call listener(event type) for the events of a button input."""
        self._input_listeners[number] = listener

        def remove() -> None:
            self._input_listeners.pop(number, None)

        return remove

    @callback
    def _socket_received(self, message: SocketMessage) -> None:
        """Handle a socket 1 message, refresh the values a second later."""
        values = message.values
        LOGGER.debug("c%s sent socket %s: %s", message.nad, message.socket_id, values)
        # the NAD can be forged by any device on the network: only frames from
        # the controller's address are used (A-bus port, the IP it answers on)
        if not isinstance(self.cybro, CybroDirect):  # only direct ones send sockets
            return
        client = self.cybro.client
        if message.addr != (self._controller_ip, client.port):
            if not client.static_ip:
                # cybro took the sender's IP, the polls stay with the controller
                # (if it really moved, a poll times out and broadcasts again)
                client.ip = self._controller_ip
            LOGGER.debug(
                "Socket from c%s at %s:%s dropped, the controller is at %s",
                message.nad,
                *message.addr,
                self._controller_ip,
            )
            return
        # socket_req only makes the program send the socket, it is not checked;
        # input events are those of the controller's own inputs (socket_from is
        # set by the sender, it doesn't check who sent the frame)
        if (
            values["socket_command"] == SOCKET_INPUT_EVENT
            and values["socket_from"] == message.nad
            and (
                listener := self._input_listeners.get(int(values["socket_argument_0"]))
            )
            and 0
            <= (event := int(values["socket_argument_1"]))
            < len(INPUT_EVENT_TYPES)
            and self._event_allowed()
        ):
            listener(INPUT_EVENT_TYPES[event])
        self._socket_refresh.async_schedule_call()

    def _event_allowed(self) -> bool:
        """Return False if INPUT_EVENT_LIMIT events came in the last second."""
        now = time.monotonic()
        times = self._event_times
        if len(times) == times.maxlen and now - times[0] < 1:
            LOGGER.debug("Input event of c%s dropped: too many", self.unique_id)
            return False
        times.append(now)
        return True

    async def async_shutdown(self) -> None:
        """Stop the socket handling, eg: when the entry is unloaded."""
        await super().async_shutdown()
        if self.has_socket:
            self._socket_refresh.async_shutdown()
        # only removes the socket handler of a direct controller, a session of
        # Home Assistant is never closed
        await self.cybro.disconnect()

    def add_vars(self, variables: dict[str, VarType]) -> None:
        """Poll the variables of an entity."""
        for name, var_type in variables.items():
            self._var_users[name] = self._var_users.get(name, 0) + 1
            self.data.add_var(name, var_type=var_type)

    def remove_vars(self, names: Iterable[str]) -> None:
        """Stop polling the variables of an entity, unless another one uses them."""
        for name in names:
            users = self._var_users.pop(name, 0) - 1
            if users > 0:
                self._var_users[name] = users
            else:
                self.data.remove_var(name)

    def as_diagnostics(self) -> dict[str, Any]:
        """Return the state of the connection and the polled values."""
        data = self.data
        plc_info = asdict(data.plc_info) if data and data.plc_info else None
        if plc_info is not None:
            # the whole allocation file and variable list are too long to share
            plc_info["alc_file"] = (
                f"{len((plc_info['alc_file'] or '').splitlines())} lines"
            )
            plc_info["plc_vars"] = f"{len(plc_info['plc_vars'])} variables"
        return {
            "target": self._target,
            "controller_ip": self._controller_ip,
            "has_socket": self.has_socket,
            "update_interval": self.update_interval.total_seconds()
            if self.update_interval
            else None,
            "last_update_success": self.last_update_success,
            "last_exception": repr(self.last_exception)
            if self.last_exception
            else None,
            "server_info": asdict(data.server_info) if data else None,
            "plc_info": plc_info,
            # units without entities because of an error, polls they worked
            "skipped_units": dict(self._skipped_units),
            "values": {
                name: data.vars[name].value
                for name in sorted(self._var_users)
                if data and name in data.vars
            },
        }

    async def async_write_var(self, name: str, value: str) -> None:
        """Write a variable, raise a translated error if the controller fails."""
        try:
            await self.cybro.write_var(name, value)
        except CybroError as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={"variable": name, "error": str(error)},
            ) from error

    async def async_write_vars(self, values: dict[str, str]) -> None:
        """Write variables in one request, raise a translated error on failure."""
        try:
            await self.cybro.request(values)
        except CybroError as error:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="write_failed",
                translation_placeholders={
                    "variable": ", ".join(values),
                    "error": str(error),
                },
            ) from error

    @property
    def via_device_info(self) -> DeviceInfo:
        """Return the DeviceInfo fields linking a device to the controller."""
        if self.device_id is None:  # set up before the platforms
            return DeviceInfo()
        return DeviceInfo(via_device_id=self.device_id)

    @property
    def plc_vars(self) -> dict[str, str]:
        """Return the variables of the controller program."""
        return plc_vars(self.data)

    @property
    def alc_file(self) -> str | None:
        """Return the allocation file of the program, None if not read."""
        plc_info = self.data.plc_info
        return plc_info.alc_file if plc_info is not None else None

    @overload
    def get_number(
        self, tag: str, factor: float = ..., precision: int = ..., *, def_val: float
    ) -> float: ...

    @overload
    def get_number(
        self,
        tag: str,
        factor: float = ...,
        precision: int = ...,
        def_val: None = None,
    ) -> float | None: ...

    def get_number(
        self,
        tag: str,
        factor: float = 1.0,
        precision: int = 0,
        def_val: float | None = None,
    ) -> float | None:
        """Return a value like get_value(), def_val if it isn't a number."""
        value = self.get_value(tag, factor, precision, def_val)
        return value if isinstance(value, int | float) else def_val

    @overload
    def get_int(self, tag: str, def_val: int) -> int: ...

    @overload
    def get_int(self, tag: str, def_val: None = None) -> int | None: ...

    def get_int(self, tag: str, def_val: int | None = None) -> int | None:
        """Return a value as a whole number (rounded), def_val if it isn't a number."""
        value = self.get_value(tag, def_val=def_val)
        if isinstance(value, float) and value.is_integer():
            return int(value)
        return value if isinstance(value, int) else def_val

    def get_value(
        self,
        tag: str,
        factor: float = 1.0,
        precision: int | None = 0,
        def_val: str | int | float | None = None,
    ) -> str | int | float | None:
        """Return a single Tag Value and format it with a specific factor."""
        res = self.data.vars.get(tag)
        if res is None:
            return def_val
        if res.value == "?" or res.value is None:
            LOGGER.debug("get_value: %s -> ? (%s)", tag, def_val)
            return def_val
        if precision is None:
            LOGGER.debug("get_value: %s -> %s", tag, res.value)
            return res.value
        try:
            # try to parse float value, if fails, try to return int, else return as string
            if factor != 1.0 or precision != 0 or any(c in res.value for c in ",."):
                converted_numerical_value = float(res.value.replace(",", "")) * factor
                value = f"{converted_numerical_value:z.{precision}f}"
                LOGGER.debug("get_value: %s -> %s", tag, value)
                return float(value)
            LOGGER.debug("get_value: %s -> %s", tag, res.value)
            return int(res.value)
        except ValueError:
            LOGGER.debug("get_value: %s -> %s", tag, res.value)
            return res.value

    def get_template_value(
        self,
        tag: str,
        value_template: Template | None = None,
        def_val: bool | str | int | float | None = None,
    ) -> bool | str | int | float | None:
        """Return a single Tag Value and format it with a given template."""
        res = self.data.vars.get(tag)
        if res is None:
            return def_val
        if res.value == "?" or res.value is None:
            LOGGER.debug("get_template_value: %s -> ? (%s)", tag, def_val)
            return def_val
        value = res.value
        if value_template is not None:
            value = value_template.async_render_with_possible_json_value(value, None)
        LOGGER.debug("get_template_value: %s -> %s", tag, value)
        return value


def plc_vars(device: HiqDevice) -> dict[str, str]:
    """Return the variables of the program, none before the controller answered."""
    return device.plc_info.plc_vars if device.plc_info is not None else {}
