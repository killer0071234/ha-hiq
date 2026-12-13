"""Support for HIQ-Home binary sensor."""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from typing import Any
from re import search

from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor import BinarySensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_CLASS
from homeassistant.const import CONF_NAME
from homeassistant.const import CONF_UNIQUE_ID
from homeassistant.const import CONF_VALUE_TEMPLATE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import template
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.template import Template

from .const import AREA_SYSTEM
from .const import DEFAULT_BINARY_SENSOR_TEMPLATE
from .const import ATTR_DESCRIPTION
from .const import ATTR_VARIABLE
from .const import CONF_TAG
from .const import DEVICE_DESCRIPTION
from .const import DEVICE_HW_VERSION
from .const import DEVICE_SW_VERSION
from .const import MANUFACTURER
from .const import LOGGER
from .const import MANUFACTURER_URL
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .light import is_general_error_ok
from .entity import HiqEntity
from .entity import default_translation_key
from .models import controller_identifier
from .models import custom_device_info
from .models import thermostat_device_info

# Updates come from the coordinator, nothing to limit
PARALLEL_UPDATES = 0

TEMPLATE_INVERTED = "{{value | string() == '0'}}"


def render_is_on(value: str | None, value_template: Template) -> bool | None:
    """Return the state of a custom binary sensor, None if the value is unknown.

    The template gets the raw value as value (a string) and value_json; it
    raises TemplateError if it fails, eg: int on a text.
    """
    if value in (None, "", "?"):
        return None
    variables = {"value": value}
    with contextlib.suppress(ValueError):
        variables["value_json"] = json.loads(value)
    return template.result_as_boolean(
        value_template.async_render(variables, parse_result=False)
    )


# controller indicators: tag after cNAD. -> (translation key, device class)
SYSTEM_INDICATORS = {
    "presence_indicator": ("presence", BinarySensorDeviceClass.PRESENCE),
    "low_light_indicator": ("nighttime", None),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HiqConfigEntry,
    async_add_entities: AddEntitiesCallback,
    variable_name: str = "",
) -> None:
    """Set up a HIQ binary sensor based on a config entry."""
    coordinator = entry.runtime_data

    sys_tags = add_system_tags(
        coordinator,
    )
    if sys_tags is not None:
        async_add_entities(sys_tags)

    th_tags = add_th_tags(coordinator)
    if th_tags is not None:
        async_add_entities(th_tags)

    async_add_entities(add_custom_binary_sensors(coordinator, entry, hass))


def add_custom_binary_sensors(
    coordinator: HiqDataUpdateCoordinator, entry: ConfigEntry, hass: HomeAssistant
) -> list[HiqBinarySensor]:
    """Return the user defined binary sensors of the config entry options."""
    var_prefix = f"c{coordinator.cybro.nad}."
    dev_info = custom_device_info(coordinator)
    res: list[HiqBinarySensor] = []
    for binary_sensor in entry.options.get(BINARY_SENSOR_DOMAIN, []):
        device_class = binary_sensor.get(CONF_DEVICE_CLASS)
        res.append(
            HiqBinarySensor(
                coordinator=coordinator,
                # no translation key, the name is user defined
                entity_description=BinarySensorEntityDescription(
                    key=f"{var_prefix}{binary_sensor[CONF_TAG]}",
                    name=binary_sensor[CONF_NAME],
                    has_entity_name=True,
                    device_class=BinarySensorDeviceClass(device_class)
                    if device_class
                    else None,
                ),
                unique_id=binary_sensor[CONF_UNIQUE_ID],
                dev_info=dev_info,
                is_on_template=Template(
                    binary_sensor.get(
                        CONF_VALUE_TEMPLATE, DEFAULT_BINARY_SENSOR_TEMPLATE
                    ),
                    hass,
                ),
            )
        )
    return res


@dataclass(frozen=True, kw_only=True)
class HiqBinarySensorEntityDescription(BinarySensorEntityDescription):
    """HIQ BinarySensor Entity Description."""

    has_entity_name: bool = True

    def __post_init__(self) -> None:
        """Default the translation_key to the key."""
        if not self.translation_key:
            # frozen: set like the dataclass does it
            object.__setattr__(
                self, "translation_key", default_translation_key(self.key)
            )


def add_system_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqBinarySensor] | None:
    """Find system tags in the plc vars.
    eg: c1000.scan_time and so on.
    """
    res: list[HiqBinarySensor] = []
    var_prefix = f"c{coordinator.cybro.nad}."
    dev_info = DeviceInfo(
        identifiers={controller_identifier(coordinator.cybro.nad)},
        manufacturer=MANUFACTURER,
        name=f"c{coordinator.cybro.nad} diagnostic",
        suggested_area=AREA_SYSTEM,
        model=DEVICE_DESCRIPTION,
        configuration_url=MANUFACTURER_URL,
        entry_type=None,
        sw_version=DEVICE_SW_VERSION,
        hw_version=DEVICE_HW_VERSION,
    )

    # find different plc diagnostic vars
    translation_key: str | None
    translation_placeholders: dict[str, str] | None
    for key in coordinator.plc_vars:
        if var_prefix not in key:
            continue
        if (name := key.removeprefix(var_prefix)) in SYSTEM_INDICATORS:
            translation_key, device_class = SYSTEM_INDICATORS[name]
            res.append(
                HiqBinarySensor(
                    coordinator,
                    entity_description=HiqBinarySensorEntityDescription(
                        key=key,
                        translation_key=translation_key,
                        device_class=device_class,
                    ),
                    dev_info=dev_info,
                )
            )
            continue
        if key in (f"{var_prefix}scan_overrun", f"{var_prefix}retentive_fail"):
            translation_key, translation_placeholders = None, None
        elif "general_error" in key:
            translation_key, translation_placeholders = general_error_translation(
                key.removeprefix(var_prefix).split("_")[0]
            )
        else:
            continue
        res.append(
            HiqBinarySensor(
                coordinator,
                entity_description=HiqBinarySensorEntityDescription(
                    key=key,
                    translation_key=translation_key,
                    translation_placeholders=translation_placeholders,
                    device_class=BinarySensorDeviceClass.PROBLEM,
                    entity_category=EntityCategory.DIAGNOSTIC,
                    entity_registry_enabled_default=False,
                ),
                dev_info=dev_info,
            )
        )

    if len(res) > 0:
        return res
    return None


def general_error_translation(
    module_name: str,
) -> tuple[str, dict[str, str] | None]:
    """Return translation key and placeholders of a module's general error."""
    if module_name == "general":
        return "general_error", None
    if module_name == "eno":
        return "general_error_iex", {"module": "EnOcean"}
    return "general_error_iex", {"module": module_name}


def add_th_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqBinarySensor] | None:
    """Find binary sensors for thermostat tags in the plc vars.
    eg: c1000.th00_ix00 and so on.
    """
    res: list[HiqBinarySensor] = []

    for key in coordinator.plc_vars:
        # identifier is cNAD.thNR
        match = search(r"(c\d+\.th\d+)_(ix00|output)$", key)
        if not match or not is_general_error_ok(coordinator, key):
            continue
        th_prefix, tag = match.groups()
        # get window contact input
        if tag == "ix00":
            res.append(
                HiqBinarySensor(
                    coordinator,
                    entity_description=HiqBinarySensorEntityDescription(
                        key=key,
                        device_class=BinarySensorDeviceClass.WINDOW,
                        entity_registry_enabled_default=False,
                    ),
                    dev_info=thermostat_device_info(coordinator, th_prefix),
                    value_template=Template(TEMPLATE_INVERTED, coordinator.hass),
                )
            )
        # get heating output
        else:
            res.append(
                HiqBinarySensor(
                    coordinator,
                    entity_description=HiqBinarySensorEntityDescription(
                        key=key,
                        translation_key="output",
                        entity_registry_enabled_default=False,
                    ),
                    # DeviceClass.HEAT as default, could also be cool but most of the devices are used for heating
                    # attr_device_class=BinarySensorDeviceClass.HEAT,
                    dev_info=thermostat_device_info(coordinator, th_prefix),
                )
            )

    if len(res) > 0:
        return res
    return None


class HiqBinarySensor(HiqEntity, BinarySensorEntity):
    """An entity using CoordinatorEntity.

    The CoordinatorEntity class provides:
      should_poll
      async_update
      async_added_to_hass
      available

    """

    def __init__(
        self,
        coordinator: HiqDataUpdateCoordinator,
        entity_description: BinarySensorEntityDescription,
        unique_id: str | None = None,
        dev_info: DeviceInfo | None = None,
        value_template: Template | None = None,
        is_on_template: Template | None = None,
    ) -> None:
        """Pass coordinator to CoordinatorEntity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = entity_description
        self._var = entity_description.key
        self._attr_unique_id = unique_id or self._var
        self._attr_device_info = dev_info
        self.poll_var(self._var)
        self._value_template = value_template
        # custom binary sensors: the template decides on / off
        self._is_on_template = is_on_template
        self._template_error: str | None = None

    @property
    def is_on(self) -> bool | None:
        """Return entity state."""
        if self._is_on_template is not None:
            res = self.coordinator.data.vars.get(self._var)
            try:
                is_on = render_is_on(
                    res.value if res is not None else None, self._is_on_template
                )
            except TemplateError as err:
                # once, not with every poll
                if str(err) != self._template_error:
                    LOGGER.warning("%s: %s", self.entity_id, err)
                self._template_error = str(err)
                return None
            self._template_error = None
            return is_on

        if self._value_template is not None:
            return template.result_as_boolean(
                self.coordinator.get_template_value(self._var, self._value_template)
            )

        return template.result_as_boolean(self.coordinator.get_value(self._var))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state attributes."""
        try:
            desc = self.coordinator.data.vars[self._var].description
        except KeyError:
            desc = "?"
        return {
            ATTR_DESCRIPTION: desc,
            ATTR_VARIABLE: self._var,
        }
