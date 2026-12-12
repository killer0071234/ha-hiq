"""Support for the Cybro weather."""

from __future__ import annotations

from cybro import VarType
from homeassistant.components.weather import WeatherEntity
from homeassistant.const import (
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    AREA_WEATHER,
    ATTRIBUTION_PLC,
    DEVICE_DESCRIPTION,
    DEVICE_HW_VERSION,
    DEVICE_SW_VERSION,
    DOMAIN,
    MANUFACTURER,
    MANUFACTURER_URL,
)
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .entity import HiqEntity

PARALLEL_UPDATES = 1

WEATHER_VARS = ("temperature", "humidity", "wind_speed", "wind_direction", "pressure")


async def async_setup_entry(
    hass: HomeAssistant, entry: HiqConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add a User Programmed Weather Station entity from a config_entry."""

    coordinator = entry.runtime_data

    var_prefix = f"c{coordinator.data.plc_info.nad}.weather_"
    # search for any weather station var
    if not any(
        f"{var_prefix}{name}" in coordinator.data.plc_info.plc_vars
        for name in WEATHER_VARS
    ):
        return

    dev_info = DeviceInfo(
        identifiers={(DOMAIN, f"c{coordinator.cybro.nad} weather")},
        manufacturer=MANUFACTURER,
        name=f"c{coordinator.cybro.nad} weather",
        suggested_area=AREA_WEATHER,
        model=DEVICE_DESCRIPTION,
        configuration_url=MANUFACTURER_URL,
        entry_type=None,
        sw_version=DEVICE_SW_VERSION,
        hw_version=DEVICE_HW_VERSION,
        **coordinator.via_device_info,
    )
    async_add_entities([HiqWeatherEntity(var_prefix, coordinator, dev_info)])


class HiqWeatherEntity(HiqEntity, WeatherEntity):
    """Define an Weather Station entity."""

    coordinator: HiqDataUpdateCoordinator

    # default units from HIQ-controller, the weather station has no condition
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_wind_speed_unit = UnitOfSpeed.KILOMETERS_PER_HOUR
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_attribution = ATTRIBUTION_PLC
    # the weather station is the main feature of its device: named like the device
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(
        self, var_prefix: str, coordinator: HiqDataUpdateCoordinator, device: DeviceInfo
    ) -> None:
        """Initialize."""
        super().__init__(coordinator)
        self._attr_unique_id = var_prefix
        self._attr_device_info = device
        for name in WEATHER_VARS:
            if f"{var_prefix}{name}" in coordinator.data.plc_info.plc_vars:
                self.poll_var(f"{var_prefix}{name}", VarType.INT)

    @property
    def native_temperature(self) -> float | None:
        """Return the temperature."""
        return self.coordinator.get_value(f"{self._attr_unique_id}temperature", 0.1, 1)

    @property
    def native_pressure(self) -> float | None:
        """Return the pressure."""
        return self.coordinator.get_value(f"{self._attr_unique_id}pressure", 0.1, 1)

    @property
    def humidity(self) -> float | None:
        """Return the humidity."""
        return self.coordinator.get_value(f"{self._attr_unique_id}humidity")

    @property
    def native_wind_speed(self) -> float | None:
        """Return the wind speed."""
        return self.coordinator.get_value(f"{self._attr_unique_id}wind_speed", 0.1, 1)

    @property
    def wind_bearing(self) -> int | None:
        """Return the wind bearing."""
        return self.coordinator.get_value(f"{self._attr_unique_id}wind_direction")
