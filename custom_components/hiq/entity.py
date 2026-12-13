"""Base entity of HIQ-Home."""

from re import sub
from typing import Any

from cybro import VarType
from homeassistant.helpers.device_registry import ChildDeviceInfo, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import HiqDataUpdateCoordinator


def default_translation_key(key: str) -> str:
    """Return the translation key of an entity key, eg: c1000.lc00_qx00 -> lc00_qx00."""
    return sub(r"c\d+\.", "", key).replace(".", "_").lower()


class HiqEntity(CoordinatorEntity[HiqDataUpdateCoordinator]):
    """Defines a base HIQ entity.

    Its variables are only polled while it is added to Home Assistant, so not
    while it is disabled.
    """

    def __init__(
        self, coordinator: HiqDataUpdateCoordinator, context: Any = None
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, context)
        self._polled_vars: dict[str, VarType] = {}

    def poll_var(self, name: str, var_type: VarType = VarType.STR) -> None:
        """Poll a variable while the entity is added."""
        self._polled_vars[name] = var_type

    async def async_added_to_hass(self) -> None:
        """Start polling the variables of the entity."""
        await super().async_added_to_hass()
        self.coordinator.add_vars(self._polled_vars)

    async def async_will_remove_from_hass(self) -> None:
        """Stop polling the variables of the entity."""
        await super().async_will_remove_from_hass()
        self.coordinator.remove_vars(self._polled_vars)

    @property
    def device_info(self) -> DeviceInfo | ChildDeviceInfo | None:
        """Return device information, and note its device as provided.

        Home Assistant reads it when the entity is added, also for a disabled
        entity, so every device of the current program is noted.
        """
        info = self._attr_device_info
        if info is not None:
            self.coordinator.provided_devices.update(info.get("identifiers", ()))
        return info
