"""Support for HIQ-Home button."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from re import search

from cybro import VarType
from homeassistant.components.button import ButtonEntity
from homeassistant.components.button import ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import ATTR_DESCRIPTION
from .const import ATTR_VARIABLE
from .const import LOGGER
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .light import is_general_error_ok
from .entity import HiqEntity
from .entity import default_translation_key
from .models import thermostat_device_info
from .scene import defined_scenes
from .scene import scene_device_info

# Updates come from the coordinator: this limits only entity updates, not actions
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HiqConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HIQ-Home select based on a config entry."""
    coordinator = entry.runtime_data

    hvac_tags = add_hvac_tags(
        coordinator,
    )
    if hvac_tags is not None:
        async_add_entities(hvac_tags)

    scene_tags = add_scene_tags(coordinator)
    if scene_tags is not None:
        async_add_entities(scene_tags)


@dataclass(frozen=True, kw_only=True)
class HiqButtonEntityDescription(ButtonEntityDescription):
    """HIQ Button Entity Description."""

    has_entity_name: bool = True

    def __post_init__(self) -> None:
        """Default the translation_key to the key."""
        if not self.translation_key:
            # frozen: set like the dataclass does it
            object.__setattr__(
                self, "translation_key", default_translation_key(self.key)
            )


def add_hvac_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqButtonEntity] | None:
    """Find and add HVAC tags in the plc vars.
    eg: c1000.outdoor_temperature and so on.
    """
    res: list[HiqButtonEntity] = []

    # find all thermostats, identifier is cNAD.thNR
    thermostats = unique_matches(r"c\d+\.th\d+", coordinator.plc_vars)
    if len(thermostats) == 0:
        return None

    # find all hvac tags
    hvacs = unique_matches(r"c\d+\.hvac_.*", coordinator.plc_vars)
    if len(hvacs) == 0:
        return None

    # identifier is cNAD, taken from the hvac tag
    if (match := search(r"c\d+", hvacs[0])) is None:  # pragma: no cover - matched above
        return None
    unique_id = match.group()

    # check for existing global parameter
    global_params = (
        f"{unique_id}.hvac_temperature_source",
        f"{unique_id}.hvac_display_mode",
        f"{unique_id}.hvac_fan_option_b01",
        f"{unique_id}.hvac_fan_option_b02",
        f"{unique_id}.hvac_fan_option_b03",
        f"{unique_id}.hvac_fan_option_b04",
    )
    if not any(hvac in global_params for hvac in hvacs):
        return None

    # add config buttons for active thermostats
    for thermostat in thermostats:
        if not is_general_error_ok(coordinator, f"{thermostat}_general_error"):
            continue
        dev_info = thermostat_device_info(coordinator, thermostat)
        for suffix, translation_key in (
            ("config1_req", "config1_write_req"),
            ("options_back_req", "config1_read_req"),
        ):
            key = f"{thermostat}_{suffix}"
            if key in coordinator.plc_vars:
                res.append(
                    HiqButtonEntity(
                        coordinator=coordinator,
                        entity_description=HiqButtonEntityDescription(
                            key=key,
                            translation_key=translation_key,
                            entity_category=EntityCategory.CONFIG,
                            entity_registry_enabled_default=False,
                        ),
                        var_value=1,
                        dev_info=dev_info,
                    )
                )

    if len(res) > 0:
        return res
    return None


def add_scene_tags(
    coordinator: HiqDataUpdateCoordinator,
) -> list[HiqButtonEntity] | None:
    """Add a button to memorize the current state as scene, for defined scenes.

    eg: c1000.global_memory_request = 3 stores scene 3.
    """
    scenes = defined_scenes(coordinator)
    if len(scenes) == 0:
        return None
    var = f"c{coordinator.cybro.nad}.global_memory_request"
    dev_info = scene_device_info(coordinator)
    return [
        HiqButtonEntity(
            coordinator=coordinator,
            entity_description=HiqButtonEntityDescription(
                key=f"{var}[{index}]",
                translation_key="scene_memorize",
                translation_placeholders={"index": str(index)},
                entity_category=EntityCategory.CONFIG,
                entity_registry_enabled_default=False,
            ),
            var=var,
            var_value=index,
            dev_info=dev_info,
        )
        for index, _ in scenes
    ]


def unique_matches(pattern: str, keys: Iterable[str]) -> list[str]:
    """Return the distinct matches of pattern in keys, in order of appearance."""
    return list(
        dict.fromkeys(match.group() for key in keys if (match := search(pattern, key)))
    )


class HiqButtonEntity(HiqEntity, ButtonEntity):
    """Defines a HIQ-Home button entity."""

    def __init__(
        self,
        coordinator: HiqDataUpdateCoordinator,
        entity_description: HiqButtonEntityDescription,
        unique_id: str | None = None,
        var: str | None = None,
        var_value: int = 1,
        dev_info: DeviceInfo | None = None,
    ) -> None:
        """Initialize a HIQ-Home button entity."""
        super().__init__(coordinator=coordinator)
        self.entity_description = entity_description
        self._attr_unique_id = unique_id or entity_description.key
        self._attr_device_info = dev_info
        # the variable written on press, the unique id if not given
        self._var = var or self._attr_unique_id
        self._var_value = var_value

        LOGGER.debug(self._attr_unique_id)
        self.poll_var(self._var, VarType.INT)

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

    async def async_press(self) -> None:
        """Write Button press to tag."""
        LOGGER.debug(
            "write value: %s -> %s",
            self._var,
            self._var_value,
        )
        await self.coordinator.async_write_var(self._var, str(self._var_value))
        await self.coordinator.async_refresh()
