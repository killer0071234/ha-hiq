"""Support for HIQ-Home switch."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from re import search

from cybro import VarType
from homeassistant.components.switch import SwitchEntity
from homeassistant.components.switch import SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import get_write_req_th
from .const import ATTR_DESCRIPTION
from .const import ATTR_VARIABLE
from .const import LOGGER
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .light import is_general_error_ok
from .entity import HiqEntity
from .entity import default_translation_key
from .models import thermostat_device_info
from .models import hvac_device_info

# Updates come from the coordinator: this limits only entity updates, not actions
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HiqConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HIQ-Home switch based on a config entry."""
    coordinator = entry.runtime_data

    th_tags = add_th_tags(
        coordinator,
    )
    if th_tags is not None:
        async_add_entities(th_tags)

    hvac_tags = add_hvac_tags(
        coordinator,
    )
    if hvac_tags is not None:
        async_add_entities(hvac_tags)


@dataclass(frozen=True, kw_only=True)
class HiqSwitchEntityDescription(SwitchEntityDescription):
    """HIQ Switch Entity Description."""

    has_entity_name: bool = True

    def __post_init__(self) -> None:
        """Default the translation_key to the key."""
        if not self.translation_key:
            # frozen: set like the dataclass does it
            object.__setattr__(
                self, "translation_key", default_translation_key(self.key)
            )


TH_SWITCHES = ("window_enable", "demand_enable")

HVAC_SWITCHES = (
    "outdoor_temperature_enable",
    "wall_temperature_enable",
    "water_temperature_enable",
    "auxilary_temperature_enable",
    "auto_limits_enable",
    "hvac_fan_option_b01",
    "hvac_fan_option_b02",
    "hvac_fan_option_b03",
    "hvac_fan_option_b04",
)


def add_th_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqSwitchEntity] | None:
    """Find switch for thermostat tags in the plc vars.
    eg: c1000.th00_window_enable and so on.
    """
    res: list[HiqSwitchEntity] = []

    # find different thermostat vars
    for key in coordinator.plc_vars:
        # identifier is cNAD.thNR
        grp = search(r"c\d+\.th\d+", key)
        if not grp or not key.startswith(f"{grp.group()}_"):
            continue
        unique_id = grp.group()
        name = key.removeprefix(f"{unique_id}_")
        if name not in TH_SWITCHES or not is_general_error_ok(coordinator, key):
            continue
        res.append(
            HiqSwitchEntity(
                coordinator=coordinator,
                entity_description=HiqSwitchEntityDescription(
                    key=key,
                    translation_key=name,
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                ),
                var_write_req=get_write_req_th(key, unique_id),
                dev_info=thermostat_device_info(coordinator, unique_id),
            )
        )

    if len(res) > 0:
        return res
    return None


def add_hvac_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqSwitchEntity] | None:
    """Find and add HVAC tags in the plc vars.
    eg: c1000.outdoor_temperature and so on.
    """
    res: list[HiqSwitchEntity] = []

    # find different hvac related vars
    for key in coordinator.plc_vars:
        # identifier is cNAD
        grp = search(r"c\d+", key)
        if not grp or not key.startswith(f"{grp.group()}."):
            continue
        unique_id = grp.group()
        name = key.removeprefix(f"{unique_id}.")
        if name not in HVAC_SWITCHES:
            continue
        res.append(
            HiqSwitchEntity(
                coordinator=coordinator,
                entity_description=HiqSwitchEntityDescription(
                    key=key,
                    translation_key=name,
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                ),
                # global hvac parameters are written without a request tag
                var_write_req=None,
                dev_info=hvac_device_info(coordinator, unique_id),
            )
        )

    if len(res) > 0:
        return res
    return None


class HiqSwitchEntity(HiqEntity, SwitchEntity):
    """Defines a HIQ-Home switch entity."""

    def __init__(
        self,
        coordinator: HiqDataUpdateCoordinator,
        entity_description: HiqSwitchEntityDescription,
        unique_id: str | None = None,
        var_write_req: str | None = None,
        dev_info: DeviceInfo | None = None,
    ) -> None:
        """Initialize a HIQ-Home switch entity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = entity_description
        self._var = unique_id or entity_description.key
        self._attr_unique_id = self._var
        self._var_write_req = var_write_req
        self._attr_device_info = dev_info

        LOGGER.debug(self._var)
        self.poll_var(self._var, VarType.INT)

    @property
    def is_on(self) -> bool | None:
        """Return True if entity is on."""
        # None for "?" or a value that isn't a number
        value = self.coordinator.get_number(self._var)
        return None if value is None else bool(value)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._write(0)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self._write(1)

    async def _write(self, new_val: int) -> None:
        """Write the new value, together with the write request if needed."""
        if self._var_write_req:
            LOGGER.debug(
                "write value: %s -> %s (+%s)",
                self._var,
                new_val,
                self._var_write_req,
            )
            await self.coordinator.async_write_vars(
                {self._var: str(new_val), self._var_write_req: "1"}
            )
        else:
            LOGGER.debug("write value: %s -> %s", self._var, new_val)
            await self.coordinator.async_write_var(self._var, str(new_val))
        await self.coordinator.async_refresh()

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
