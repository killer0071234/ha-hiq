"""Base entity of HIQ-Home."""

from typing import Any

from cybro import VarType
from homeassistant.const import (
    ATTR_CONFIGURATION_URL,
    ATTR_IDENTIFIERS,
    ATTR_MANUFACTURER,
    ATTR_MODEL,
    ATTR_NAME,
    ATTR_SW_VERSION,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEVICE_DESCRIPTION
from .const import MANUFACTURER
from .const import MANUFACTURER_URL
from .coordinator import HiqDataUpdateCoordinator


class HiqEntity(CoordinatorEntity):
    """Defines a base HIQ entity.

    Its variables are only polled while it is added to Home Assistant, so not
    while it is disabled.
    """

    coordinator: HiqDataUpdateCoordinator

    def __init__(
        self, coordinator: HiqDataUpdateCoordinator, context: Any = None
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator, context)
        self._polled_vars: dict[str, VarType] = {}

    def poll_var(self, name: str, var_type: VarType = 0) -> None:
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
    def device_info(self):
        """Return device information, and note its device as provided.

        Home Assistant reads it when the entity is added, also for a disabled
        entity, so every device of the current program is noted.
        """
        info = self._device_info()
        self.coordinator.provided_devices.update(info.get(ATTR_IDENTIFIERS, ()))
        return info

    def _device_info(self):
        """Return device information about this HIQ controller."""
        if self._attr_device_info:
            return self._attr_device_info
        return {
            ATTR_IDENTIFIERS: {
                # Serial numbers are unique identifiers within a specific domain
                (self.coordinator.cybro.nad, self.name)
            },
            ATTR_NAME: self.name,
            ATTR_MANUFACTURER: MANUFACTURER,
            ATTR_MODEL: DEVICE_DESCRIPTION,
            ATTR_SW_VERSION: self.coordinator.data.server_info.server_version,
            ATTR_CONFIGURATION_URL: MANUFACTURER_URL,
        }
