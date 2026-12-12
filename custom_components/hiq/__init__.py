"""Support for HIQ-Home."""

from __future__ import annotations

from collections.abc import Callable, Coroutine, Mapping
from re import search
from typing import Any

import homeassistant.helpers.config_validation as cv
import homeassistant.helpers.device_registry as dr
import homeassistant.helpers.entity_registry as er
import homeassistant.helpers.issue_registry as ir
import probatio as vol
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.const import CONF_ADDRESS
from homeassistant.const import CONF_HOST
from homeassistant.const import CONF_PORT
from homeassistant.const import CONF_VALUE_TEMPLATE
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.core import ServiceCall
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.trigger_template_entity import (
    TEMPLATE_SENSOR_BASE_SCHEMA,
)
from homeassistant.helpers.typing import ConfigType

from .const import AREA_SYSTEM
from .const import CONF_CONNECTION
from .const import CONF_TAG
from .const import CONNECTION_DIRECT
from .const import CONNECTION_SCGI
from .const import DEFAULT_HOST
from .const import DEFAULT_PORT
from .const import DEVICE_DESCRIPTION
from .const import DEVICE_HW_VERSION
from .const import DEVICE_SW_VERSION
from .const import DOMAIN
from .const import LOGGER
from .const import MANUFACTURER
from .const import MANUFACTURER_URL
from .const import SERVICE_ALARM
from .const import SERVICE_CHARGE_OFF
from .const import SERVICE_CHARGE_ON
from .const import SERVICE_HOME
from .const import SERVICE_PRECEDE
from .const import SERVICE_PRESENCE_SIGNAL
from .const import SERVICE_WRITE_TAG
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .coordinator import loaded_coordinator
from .discovery import async_setup_discovery
from .models import controller_identifier
from .transport import async_get_transport
from .transport import async_release_transport
from .scene import scene_status_tags

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.COVER,
    Platform.EVENT,
    Platform.LIGHT,
    Platform.SENSOR,
    Platform.WEATHER,
    Platform.CLIMATE,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SWITCH,
    Platform.SCENE,
]

PLC_SCHEMA = {
    vol.Required(CONF_HOST, default=DEFAULT_HOST): cv.string,
    vol.Required(CONF_PORT, default=DEFAULT_PORT): cv.port,
    vol.Required(CONF_ADDRESS, default=1000): cv.positive_int,
}

SENSOR_SCHEMA = vol.Schema(
    {
        **TEMPLATE_SENSOR_BASE_SCHEMA.schema,
        vol.Required(CONF_TAG): cv.string,
        vol.Optional(CONF_VALUE_TEMPLATE): cv.template,
    }
)

COMBINED_SCHEMA = vol.Schema(
    {
        **PLC_SCHEMA,
        vol.Optional(SENSOR_DOMAIN): vol.All(
            cv.ensure_list, [vol.Schema(SENSOR_SCHEMA)]
        ),
        vol.Optional(BINARY_SENSOR_DOMAIN): vol.All(
            cv.ensure_list, [vol.Schema(SENSOR_SCHEMA)]
        ),
    }
)

CONFIG_SCHEMA = vol.Schema(
    {vol.Optional(DOMAIN): vol.All(cv.ensure_list, [COMBINED_SCHEMA])},
    extra=vol.ALLOW_EXTRA,
)

SERVICE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_ENTITY_ID): cv.entity_ids,
        vol.Optional(ATTR_DEVICE_ID): vol.All(cv.ensure_list, [cv.string]),
    },
    extra=vol.ALLOW_EXTRA,
)

SERVICE_PRECEDE_SCHEMA = SERVICE_SCHEMA.extend(
    {vol.Required("time"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3600))}
)

SERVICE_WRITE_TAG_SCHEMA = SERVICE_SCHEMA.extend(
    {vol.Required("tag"): cv.string, vol.Required("value"): cv.string}
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions, find more controllers on the LAN.

    Runs once, when an entry loads the integration.
    """
    async_setup_services(hass)
    async_setup_discovery(hass)
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate an old config entry."""
    version = entry.version

    LOGGER.debug("Migrating from version %s", version)

    # 1 -> 2: move connection parameter from data to options
    if version == 1:
        version = 2

        host = entry.data[CONF_HOST]
        port = entry.data[CONF_PORT]
        nad = entry.data[CONF_ADDRESS]
        title = f"c{nad}@{host}:{port}"
        hass.config_entries.async_update_entry(
            entry,
            unique_id=title,
            title=title,
            data={},
            options={
                CONF_HOST: host,
                CONF_PORT: port,
                CONF_ADDRESS: nad,
            },
            version=version,
        )

    # 2 -> 3: add the connection type, the controller (NAD) is the unique id
    if version == 2:
        version = 3

        new_id = f"c{entry.options[CONF_ADDRESS]}"
        unique_id: str | None = new_id
        if hass.config_entries.async_entry_for_domain_unique_id(DOMAIN, new_id):
            # another entry reaches the same controller, keep the old id
            unique_id = entry.unique_id
        hass.config_entries.async_update_entry(
            entry,
            unique_id=unique_id,
            options={**entry.options, CONF_CONNECTION: CONNECTION_SCGI},
            version=version,
        )

    # 3.1 -> 3.2: device identifiers are ("hiq", text) like the others
    if version == 3 and entry.minor_version < 2:
        _migrate_device_identifiers(hass, entry)
        hass.config_entries.async_update_entry(entry, minor_version=2)

    LOGGER.info(
        "Migration to version %s.%s successful", entry.version, entry.minor_version
    )

    return True


def _new_identifier(identifier: tuple[Any, ...], nad: int) -> tuple[Any, ...]:
    """Return the ("hiq", text) identifier of an old device identifier.

    Before 3.2 the controller was ("hiq", NAD), thermostats and the HVAC
    settings (NAD, name) and the weather station ("hiq", NAD, "weather").
    """
    own = str(nad)
    if len(identifier) == 2 and str(identifier[1]) == own and identifier[0] == DOMAIN:
        return controller_identifier(nad)
    if (
        len(identifier) == 3
        and identifier[0] == DOMAIN
        and str(identifier[1]) == own
        and identifier[2] == "weather"
    ):
        return (DOMAIN, f"c{nad} weather")
    if (
        len(identifier) == 2
        and str(identifier[0]) == own
        and isinstance(identifier[1], str)
    ):
        return (DOMAIN, identifier[1])
    return identifier


def _migrate_device_identifiers(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Change the identifiers of the entry's devices, keeping each device.

    The device id stays, so its area, name and automations are kept. A
    device whose new identifier another device already has is left as it is.
    """
    nad = entry.options.get(CONF_ADDRESS)
    if nad is None:
        return
    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        identifiers = {_new_identifier(i, nad) for i in device.identifiers}
        if identifiers == device.identifiers:
            continue
        others = registry.async_get_devices(
            identifiers=identifiers, config_entry_id=entry.entry_id
        )
        if any(other.id != device.id for other in others):
            LOGGER.warning(
                "Device %s keeps its identifiers %s, a device with %s exists",
                device.name,
                device.identifiers,
                identifiers,
            )
            continue
        LOGGER.debug("Device %s: identifiers %s", device.name, identifiers)
        try:
            registry.async_update_device(device.id, new_identifiers=identifiers)
        except dr.DeviceIdentifierCollisionError as err:
            LOGGER.warning("Device %s keeps its identifiers: %s", device.name, err)


async def async_setup_entry(hass: HomeAssistant, entry: HiqConfigEntry) -> bool:
    """Set up HIQ from a config entry."""
    transport = None
    if entry.options.get(CONF_CONNECTION) == CONNECTION_DIRECT:
        transport = await async_get_transport(hass, entry.entry_id)
        entry.async_on_unload(lambda: async_release_transport(hass, entry.entry_id))
    coordinator = HiqDataUpdateCoordinator(hass, entry=entry, transport=transport)

    await coordinator.async_config_entry_first_refresh()

    # Entities are only created for working modules and defined scenes (and the
    # power meter voltage scale, color lights and device info depend on their
    # values), so read these before the platforms are set up
    startup_vars = [
        var
        for var in coordinator.plc_vars
        if search(
            r"(_general_error|_meter_error|power_meter_voltage\d*|_rgb_mode(_2)?"
            r"|_color_mode_\d+|_iex_card_id|_firmware_version)$",
            var,
        )
    ] + scene_status_tags(coordinator)
    for var in startup_vars:
        coordinator.data.add_var(var)
    await coordinator.async_refresh()
    if not coordinator.last_update_success:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="startup_states",
            translation_placeholders={"controller": coordinator.unique_id},
        )
    # Stop polling them, their values stay readable during the platform setup.
    # Entities which need one of them later add it again.
    for var in startup_vars:
        coordinator.data.remove_var(var)
    # units with an error get no entities, they are added once they work
    coordinator.async_watch_skipped_units(
        var
        for var in startup_vars
        if var.endswith(("_general_error", "_meter_error"))
        and (value := coordinator.data.vars.get(var)) is not None
        and value.value != "0"
    )

    # Register the controller first, so other devices can reference it
    controller = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={controller_identifier(coordinator.cybro.nad)},
        manufacturer=MANUFACTURER,
        name=f"c{coordinator.cybro.nad} diagnostic",
        suggested_area=AREA_SYSTEM,
        model=DEVICE_DESCRIPTION,
        configuration_url=MANUFACTURER_URL,
        sw_version=DEVICE_SW_VERSION,
        hw_version=DEVICE_HW_VERSION,
    )
    coordinator.device_id = controller.id
    coordinator.provided_devices.update(controller.identifiers)

    # button events and faster states of a directly connected controller
    coordinator.async_setup_socket()
    # the presence signal of the persons set up in the options
    if unsub_presence := coordinator.async_setup_presence():
        entry.async_on_unload(unsub_presence)

    entry.runtime_data = coordinator

    # Set up all platforms for this device/entry.
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Reload entry when its updated.
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    return True


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: HiqConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Let users delete a device the controller program no longer has.

    A unit can also be missing for a while (eg: general_error set), so its
    devices aren't deleted on their own.
    """
    if entry.state is not ConfigEntryState.LOADED:
        # not (fully) loaded: unknown which devices the program has
        return False
    return not device.identifiers & entry.runtime_data.provided_devices


async def async_unload_entry(hass: HomeAssistant, entry: HiqConfigEntry) -> bool:
    """Unload HIQ config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = entry.runtime_data

        # Ensure disconnected and cleanup stop sub
        if coordinator.unsub:
            coordinator.unsub()

        # checked again when the entry is loaded
        ir.async_delete_issue(hass, DOMAIN, coordinator.presence_issue_id)

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry when it changed."""
    await hass.config_entries.async_reload(entry.entry_id)


def _target_coordinators(
    hass: HomeAssistant, data: Mapping[str, Any]
) -> list[HiqDataUpdateCoordinator]:
    """Return the controllers of the targeted HIQ-Home entities and devices.

    Raises ServiceValidationError if a target was given and its controller
    isn't loaded, before anything is written.
    """
    entries: list[str] = []
    entity_registry = er.async_get(hass)
    for entity_id in data.get(ATTR_ENTITY_ID) or []:
        entity = entity_registry.async_get(entity_id)
        if entity and entity.platform == DOMAIN and entity.config_entry_id:
            entries.append(entity.config_entry_id)
    device_registry = dr.async_get(hass)
    for device_id in data.get(ATTR_DEVICE_ID) or []:
        if (
            (device := device_registry.async_get(device_id))
            and (entry := hass.config_entries.async_get_entry(device.config_entry_id))
            and entry.domain == DOMAIN
        ):
            entries.append(entry.entry_id)

    if not data.get(ATTR_ENTITY_ID) and not data.get(ATTR_DEVICE_ID):
        return []
    coordinators = [
        coordinator
        for entry_id in dict.fromkeys(entries)
        if (coordinator := loaded_coordinator(hass, entry_id)) is not None
    ]
    if not coordinators or len(coordinators) != len(dict.fromkeys(entries)):
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="no_loaded_controller"
        )
    return coordinators


async def _async_write_tags(
    hass: HomeAssistant, call: ServiceCall, tags: list[tuple[str, str]]
) -> None:
    """Write the tags (without cNAD.), in order, to each targeted controller."""
    for coordinator in _target_coordinators(hass, call.data):
        for tag, value in tags:
            write_tag = f"c{coordinator.cybro.nad}.{tag}"
            LOGGER.debug("Write tag '%s' to '%s'", write_tag, value)
            await coordinator.async_write_var(write_tag, value)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions, they write to the controllers of their targets."""

    def event_handler(tag: str) -> Callable[[ServiceCall], Coroutine[Any, Any, None]]:
        async def handle(call: ServiceCall) -> None:
            await _async_write_tags(hass, call, [(tag, "1")])

        return handle

    async def handle_precede_event(call: ServiceCall) -> None:
        """Write the minutes before the alarm clock, then the event trigger."""
        await _async_write_tags(
            hass,
            call,
            [
                ("smartphone_precede_minutes", str(call.data["time"])),
                ("smartphone_precede_event", "1"),
            ],
        )

    async def handle_write_tag(call: ServiceCall) -> None:
        """Write a single tag in (one or more) controller(s)."""
        await _async_write_tags(
            hass, call, [(call.data["tag"], str(call.data["value"]))]
        )

    for service, handler, schema in (
        (
            SERVICE_PRESENCE_SIGNAL,
            event_handler("smartphone_presence_signal"),
            SERVICE_SCHEMA,
        ),
        (
            SERVICE_CHARGE_ON,
            event_handler("smartphone_charge_on_event"),
            SERVICE_SCHEMA,
        ),
        (
            SERVICE_CHARGE_OFF,
            event_handler("smartphone_charge_off_event"),
            SERVICE_SCHEMA,
        ),
        (SERVICE_HOME, event_handler("smartphone_home_event"), SERVICE_SCHEMA),
        (SERVICE_ALARM, event_handler("smartphone_alarm_event"), SERVICE_SCHEMA),
        (SERVICE_PRECEDE, handle_precede_event, SERVICE_PRECEDE_SCHEMA),
        (SERVICE_WRITE_TAG, handle_write_tag, SERVICE_WRITE_TAG_SCHEMA),
    ):
        hass.services.async_register(DOMAIN, service, handler, schema=schema)


def get_write_req_th(key: str, unique_id: str) -> str | None:
    """Return write req tag for THs or None."""
    if key in (
        f"{unique_id}_temperature_source",
        f"{unique_id}_temperature_offset",
        f"{unique_id}_fan_options",
        f"{unique_id}_display_mode",
    ):
        return f"{unique_id}_config1_req"
    if key in (
        f"{unique_id}_setpoint_idle",
        f"{unique_id}_setpoint_lo",
        f"{unique_id}_setpoint_hi",
        f"{unique_id}_max_time",
    ):
        return f"{unique_id}_config2_req"
    if key in (
        f"{unique_id}_lightness_day",
        f"{unique_id}_lightness_night",
        f"{unique_id}_window_enable",
        f"{unique_id}_beep_enable",
    ):
        return f"{unique_id}_config3_req"
    if key in (f"{unique_id}_dndmmr_enable",):
        return f"{unique_id}_config4_req"
    return None
