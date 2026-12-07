"""Support for HIQ-Home binary sensor."""

from __future__ import annotations

from dataclasses import dataclass
from re import search
from re import sub

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.binary_sensor import BinarySensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import template
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.template import Template

from .const import AREA_SYSTEM
from .const import ATTR_DESCRIPTION
from .const import ATTR_VARIABLE
from .const import DEVICE_DESCRIPTION
from .const import DEVICE_HW_VERSION
from .const import DEVICE_SW_VERSION
from .const import DOMAIN
from .const import MANUFACTURER
from .const import MANUFACTURER_URL
from .coordinator import HiqDataUpdateCoordinator
from .light import is_general_error_ok
from .models import HiqEntity
from .models import controller_identifier
from .models import thermostat_device_info

TEMPLATE_INVERTED = "{{value | string() == '0'}}"

# controller indicators: tag after cNAD. -> (translation key, device class)
SYSTEM_INDICATORS = {
    "presence_indicator": ("presence", BinarySensorDeviceClass.PRESENCE),
    "low_light_indicator": ("nighttime", None),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
    variable_name: str = "",
) -> None:
    """Set up a HIQ binary sensor based on a config entry."""
    coordinator: HiqDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]

    sys_tags = add_system_tags(
        coordinator,
    )
    if sys_tags is not None:
        async_add_entities(sys_tags)

    th_tags = add_th_tags(
        coordinator,
        hass,
    )
    if th_tags is not None:
        async_add_entities(th_tags)


@dataclass
class HiqBinarySensorEntityDescription(BinarySensorEntityDescription):
    """HIQ BinarySensor Entity Description."""

    def __post_init__(self):
        """Defaults the translation_key to the sensor key."""
        self.has_entity_name = True
        self.translation_key = (
            self.translation_key
            or sub(r"c\d+\.", "", self.key).replace(".", "_").lower()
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
    for key in coordinator.data.plc_info.plc_vars:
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
    hass: HomeAssistant | None = None,
) -> list[HiqBinarySensor] | None:
    """Find binary sensors for thermostat tags in the plc vars.
    eg: c1000.th00_ix00 and so on.
    """
    res: list[HiqBinarySensor] = []

    for key in coordinator.data.plc_info.plc_vars:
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
                    value_template=Template(TEMPLATE_INVERTED, hass),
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
        entity_description: HiqBinarySensorEntityDescription | None = None,
        unique_id: str | None = None,
        dev_info: DeviceInfo | None = None,
        value_template: Template | None = None,
    ) -> None:
        """Pass coordinator to CoordinatorEntity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = entity_description
        self._attr_unique_id = unique_id or entity_description.key
        self._attr_device_info = dev_info
        self.poll_var(self._attr_unique_id)
        self._value_template = value_template

    @property
    def is_on(self) -> bool | None:
        """Return entity state."""

        if self._value_template is not None:
            return template.result_as_boolean(
                self.coordinator.get_template_value(
                    self._attr_unique_id, self._value_template
                )
            )

        return template.result_as_boolean(
            self.coordinator.get_value(self._attr_unique_id)
        )

    @property
    def extra_state_attributes(self):
        """Return the state attributes."""
        try:
            desc = self.coordinator.data.vars[self._attr_unique_id].description
        except KeyError:
            desc = "?"
        return {
            ATTR_DESCRIPTION: desc,
            ATTR_VARIABLE: self._attr_unique_id,
        }
