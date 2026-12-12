"""Models for HIQ-Home."""

from homeassistant.helpers.device_registry import DeviceInfo

from .const import (
    AREA_CLIMATE,
    DEVICE_DESCRIPTION,
    DEVICE_HW_VERSION,
    DEVICE_SW_VERSION,
    DEVICE_UNKNOWN,
    DOMAIN,
    IEX_CARD_MODELS,
    MANUFACTURER,
    MANUFACTURER_URL,
)
from .coordinator import HiqDataUpdateCoordinator


def _module_value(coordinator: HiqDataUpdateCoordinator, var: str) -> int | None:
    """Return a positive integer value of a module variable, None if missing."""
    res = coordinator.data.vars.get(var)
    if res is None:
        return None
    try:
        value = int(res.value)
    except ValueError:  # eg: "?" if not readable
        return None
    return value if value > 0 else None


def module_device_info(
    coordinator: HiqDataUpdateCoordinator, module: str
) -> DeviceInfo:
    """Return model and sw_version of an expansion module (eg: c1000.lc00).

    Empty if the module reports neither card id nor firmware (eg: older
    controllers), so the default device info is kept.
    """
    card_id = _module_value(coordinator, f"{module}_iex_card_id")
    firmware = _module_value(coordinator, f"{module}_firmware_version")
    if card_id is None and firmware is None:
        return DeviceInfo()
    model = DEVICE_UNKNOWN
    if card_id is not None:
        model = IEX_CARD_MODELS.get(card_id, f"card {card_id}")
    sw_version = DEVICE_UNKNOWN
    if firmware is not None:
        # last three digits: minor, build, release, the rest is the major version
        sw_version = (
            f"{firmware // 1000}.{firmware // 100 % 10}"
            f".{firmware // 10 % 10}.{firmware % 10}"
        )
    return DeviceInfo(model=model, sw_version=sw_version)


def controller_identifier(nad: int) -> tuple[str, str]:
    """Return the device identifier of a controller, eg: ("hiq", "c1000")."""
    return (DOMAIN, f"c{nad}")


def thermostat_device_info(
    coordinator: HiqDataUpdateCoordinator, th_prefix: str
) -> DeviceInfo:
    """Return the device info of a thermostat, eg: c1000.th00."""
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{th_prefix} thermostat")},
        manufacturer=MANUFACTURER,
        name=f"{th_prefix} thermostat",
        suggested_area=AREA_CLIMATE,
        configuration_url=MANUFACTURER_URL,
        hw_version=DEVICE_HW_VERSION,
        model=DEVICE_DESCRIPTION,
        sw_version=DEVICE_SW_VERSION,
    )
    info.update(module_device_info(coordinator, th_prefix))
    info.update(coordinator.via_device_info)
    return info


def hvac_device_info(coordinator: HiqDataUpdateCoordinator, prefix: str) -> DeviceInfo:
    """Return the device info of the global hvac settings, eg: c1000."""
    info = DeviceInfo(
        identifiers={(DOMAIN, f"{prefix} HVAC")},
        manufacturer=MANUFACTURER,
        name=f"{prefix} HVAC",
        suggested_area=AREA_CLIMATE,
    )
    info.update(coordinator.via_device_info)
    return info


def custom_device_info(coordinator: HiqDataUpdateCoordinator) -> DeviceInfo:
    """Return the device info of the user defined entities, eg: c1000 custom."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{coordinator.cybro.nad} custom")},
        manufacturer=MANUFACTURER,
        name=f"c{coordinator.cybro.nad} custom",
        model=DEVICE_DESCRIPTION,
        configuration_url=MANUFACTURER_URL,
        entry_type=None,
        sw_version=DEVICE_SW_VERSION,
        hw_version=DEVICE_HW_VERSION,
    )
