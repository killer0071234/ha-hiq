"""Config flow to configure the HIQ-Home integration."""

from __future__ import annotations

import ipaddress
import uuid
from collections.abc import Callable
from collections.abc import Mapping
from typing import Any, cast

import probatio as vol
from cybro import Cybro
from cybro import CybroConnectionError
from cybro import CybroDirect
from cybro import CybroError
from cybro import Device
from cybro import VarType
from cybro.abus import AbusResponseError
from cybro.abus import scan
from homeassistant.components import websocket_api
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.number import DEVICE_CLASS_UNITS as NUMBER_UNITS
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.number import NumberDeviceClass
from homeassistant.components.number import NumberMode
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.sensor import CONF_STATE_CLASS
from homeassistant.components.sensor import DEVICE_CLASS_UNITS
from homeassistant.components.sensor import DOMAIN as SENSOR_DOMAIN
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor import SensorStateClass
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.config_entries import ConfigEntry
from homeassistant.config_entries import ConfigFlow
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.config_entries import OptionsFlowWithReload
from homeassistant.const import CONF_ADDRESS
from homeassistant.const import CONF_DEVICE_CLASS
from homeassistant.const import CONF_HOST
from homeassistant.const import CONF_IP_ADDRESS
from homeassistant.const import CONF_MODE
from homeassistant.const import CONF_NAME
from homeassistant.const import CONF_OPTIONS
from homeassistant.const import CONF_PASSWORD
from homeassistant.const import CONF_PORT
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.const import CONF_UNIQUE_ID
from homeassistant.const import CONF_UNIT_OF_MEASUREMENT
from homeassistant.const import CONF_VALUE_TEMPLATE
from homeassistant.core import HomeAssistant
from homeassistant.core import callback
from homeassistant.exceptions import TemplateError
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.data_entry_flow import UnknownFlow
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.schema_config_entry_flow import SchemaCommonFlowHandler
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.schema_config_entry_flow import SchemaFlowError
from homeassistant.helpers.schema_config_entry_flow import SchemaFlowFormStep
from homeassistant.helpers.schema_config_entry_flow import SchemaFlowMenuStep
from homeassistant.helpers.schema_config_entry_flow import SchemaOptionsFlowHandler
from homeassistant.helpers.selector import EntitySelector
from homeassistant.helpers.selector import EntitySelectorConfig
from homeassistant.helpers.selector import NumberSelector
from homeassistant.helpers.selector import NumberSelectorConfig
from homeassistant.helpers.selector import NumberSelectorMode
from homeassistant.helpers.selector import SelectOptionDict
from homeassistant.helpers.selector import SelectSelector
from homeassistant.helpers.selector import SelectSelectorConfig
from homeassistant.helpers.selector import SelectSelectorMode
from homeassistant.helpers.selector import TemplateSelector
from homeassistant.helpers.selector import TextSelector
from homeassistant.helpers.selector import TextSelectorConfig
from homeassistant.helpers.selector import TextSelectorType

from . import COMBINED_SCHEMA
from .const import CONF_CONNECTION
from .const import CONF_ARRAY_INDEX
from .const import CONF_INDEX
from .const import CONF_MAX
from .const import CONF_MIN
from .const import CONF_SCALE
from .const import CONF_STEP
from .const import CONF_TAG
from .const import CONNECTION_DIRECT
from .const import CONNECTION_SCGI
from .const import DEFAULT_HOST
from .const import DEFAULT_PORT
from .const import DOCS_URL
from .const import CONF_PRESENCE_PERSONS
from .const import CONF_PRESENCE_ZONES
from .const import DEFAULT_BINARY_SENSOR_TEMPLATE
from .const import DEFAULT_PRESENCE_ZONES
from .const import DOMAIN
from .const import LOGGER
from .const import SCAN_INTERVAL_MAX
from .const import SCAN_INTERVAL_MIN
from .coordinator import HiqConfigEntry
from .coordinator import HiqDataUpdateCoordinator
from .coordinator import alc_variables
from .coordinator import default_scan_interval
from .coordinator import is_real_variable
from .coordinator import loaded_coordinator
from .discovery import CONF_VERSION
from .discovery import async_discovery_data
from .listener import async_ip_seen
from .transport import async_get_transport
from .transport import async_release_transport
from .transport import async_scan_transport

PLC_SETUP = {
    vol.Required(CONF_HOST, default=DEFAULT_HOST): TextSelector(
        TextSelectorConfig(type=TextSelectorType.TEXT)
    ),
    vol.Required(CONF_PORT, default=DEFAULT_PORT): NumberSelector(
        NumberSelectorConfig(min=1, max=65535, step=1, mode=NumberSelectorMode.BOX)
    ),
    vol.Required(CONF_ADDRESS, default=1000): NumberSelector(
        NumberSelectorConfig(min=1, step=1, mode=NumberSelectorMode.BOX)
    ),
}

DIRECT_SETUP = {
    vol.Required(CONF_ADDRESS): NumberSelector(
        NumberSelectorConfig(min=1, step=1, mode=NumberSelectorMode.BOX)
    ),
    vol.Optional(CONF_IP_ADDRESS): TextSelector(),
    # the A-bus password is sent as 16 bit transaction id
    vol.Optional(CONF_PASSWORD): NumberSelector(
        NumberSelectorConfig(min=0, max=65535, step=1, mode=NumberSelectorMode.BOX)
    ),
}

# options that describe how the controller is reached (the rest are entities)
CONNECTION_KEYS = (
    CONF_CONNECTION,
    CONF_ADDRESS,
    CONF_HOST,
    CONF_PORT,
    CONF_IP_ADDRESS,
    CONF_PASSWORD,
)


def _array_sizes(handler: SchemaCommonFlowHandler) -> dict[str, int]:
    """Return the number of elements of the array variables, by name."""
    return {
        name: size
        for name, (size, _) in alc_variables(_alc_file(handler)).items()
        if size > 1
    }


def _coordinator(handler: SchemaCommonFlowHandler) -> HiqDataUpdateCoordinator:
    """Return the coordinator of the entry, the custom entities are options."""
    parent = handler.parent_handler
    if not isinstance(parent, SchemaOptionsFlowHandler):
        raise TypeError("custom entities are edited in the options flow")
    entry: HiqConfigEntry = parent.config_entry
    return entry.runtime_data


def _pop_omitted(
    item: dict[str, Any], schema: vol.Schema, user_input: dict[str, Any]
) -> None:
    """Remove the old values of the optional fields left empty in the form."""
    for key in schema.schema:
        if isinstance(key, vol.Optional) and key.schema not in user_input:
            item.pop(key.schema, None)


def _alc_file(handler: SchemaCommonFlowHandler) -> str | None:
    """Return the allocation file of the controller."""
    return _coordinator(handler).alc_file


def _tag_selector(handler: SchemaCommonFlowHandler) -> SelectSelector:
    """Return a selector of the controller variables, without the prefix.

    An array is listed once with its range, eg: scene_status[0..31]; its
    element is chosen with the array index field.
    """
    coordinator = _coordinator(handler)
    var_prefix = f"c{handler.options.get(CONF_ADDRESS)}."
    sizes = _array_sizes(handler)

    # remove foreign variables and the prefix
    variables = [
        var.removeprefix(var_prefix)
        for var in coordinator.plc_vars
        if var_prefix in var
    ]

    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(
                    value=var,
                    label=f"{var}[0..{sizes[var] - 1}]" if var in sizes else var,
                )
                for var in variables
            ],
            mode=SelectSelectorMode.DROPDOWN,
            sort=True,
        )
    )


# element of an array variable, only for arrays
ARRAY_INDEX_FIELD = {
    vol.Optional(CONF_ARRAY_INDEX): NumberSelector(
        NumberSelectorConfig(min=0, step=1, mode=NumberSelectorMode.BOX)
    )
}


def _array_tag(handler: SchemaCommonFlowHandler, user_input: dict[str, Any]) -> str:
    """Return the variable to store, eg: scene_status[3] for an array element.

    Checks the index fits the variable. user_input is not changed: a later
    error shows the form again with the input as entered.
    """
    tag: str = user_input[CONF_TAG]
    index = user_input.get(CONF_ARRAY_INDEX)
    size = _array_sizes(handler).get(tag)
    if size is None:
        if index is not None:
            raise SchemaFlowError("array_index_not_array")
        return tag
    if index is None:
        raise SchemaFlowError("array_index_missing")
    if index != int(index) or not 0 <= index < size:
        raise SchemaFlowError("array_index_range")
    return f"{tag}[{int(index)}]"


def _set_array_tag(user_input: dict[str, Any], tag: str) -> None:
    """Store the variable of _array_tag, once all checks passed."""
    user_input.pop(CONF_ARRAY_INDEX, None)
    user_input[CONF_TAG] = tag


async def get_number_setup(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return number setup schema."""
    return vol.Schema(
        {
            vol.Required(CONF_TAG): _tag_selector(handler),
            **ARRAY_INDEX_FIELD,
            **NUMBER_SETUP,
        }
    )


async def get_sensor_setup(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return sensor setup schema."""
    return vol.Schema(
        {
            vol.Required(CONF_TAG): _tag_selector(handler),
            **ARRAY_INDEX_FIELD,
            **SENSOR_SETUP,
        }
    )


async def get_binary_sensor_setup(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return binary sensor setup schema."""
    return vol.Schema(
        {
            vol.Required(CONF_TAG): _tag_selector(handler),
            **ARRAY_INDEX_FIELD,
            **BINARY_SENSOR_SETUP,
        }
    )


async def get_select_setup(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return select setup schema."""
    return vol.Schema(
        {
            vol.Required(CONF_TAG): _tag_selector(handler),
            **ARRAY_INDEX_FIELD,
            **SELECT_SETUP,
        }
    )


def _number_field() -> NumberSelector:
    """Return a box for a number with any decimals."""
    return NumberSelector(NumberSelectorConfig(step="any", mode=NumberSelectorMode.BOX))


BINARY_SENSOR_SETUP = {
    vol.Optional(CONF_NAME): TextSelector(),
    vol.Optional(CONF_DEVICE_CLASS): SelectSelector(
        SelectSelectorConfig(
            options=[cls.value for cls in BinarySensorDeviceClass],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="binary_sensor_device_class",
            sort=True,
        )
    ),
    # on when the template is true, by default when the variable is not 0
    vol.Required(
        CONF_VALUE_TEMPLATE, default=DEFAULT_BINARY_SENSOR_TEMPLATE
    ): TemplateSelector(),
}

SENSOR_SETUP = {
    vol.Optional(CONF_NAME): TextSelector(),
    vol.Optional(CONF_VALUE_TEMPLATE): TemplateSelector(),
    vol.Optional(CONF_DEVICE_CLASS): SelectSelector(
        SelectSelectorConfig(
            options=[
                cls.value for cls in SensorDeviceClass if cls != SensorDeviceClass.ENUM
            ],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="sensor_device_class",
            sort=True,
        )
    ),
    vol.Optional(CONF_STATE_CLASS): SelectSelector(
        SelectSelectorConfig(
            options=[cls.value for cls in SensorStateClass],
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="sensor_state_class",
            sort=True,
        )
    ),
    vol.Optional(CONF_UNIT_OF_MEASUREMENT): SelectSelector(
        SelectSelectorConfig(
            options=list(
                {
                    str(unit)
                    for units in DEVICE_CLASS_UNITS.values()
                    for unit in units
                    if unit is not None
                }
            ),
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="sensor_unit_of_measurement",
            sort=True,
        )
    ),
}

SELECT_SETUP = {
    vol.Optional(CONF_NAME): TextSelector(),
    # options are entered as label=value, eg: eco=1
    vol.Required(CONF_OPTIONS): SelectSelector(
        SelectSelectorConfig(
            options=[],
            multiple=True,
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
        )
    ),
}


NUMBER_SETUP = {
    vol.Optional(CONF_NAME): TextSelector(),
    vol.Required(CONF_MIN, default=0): _number_field(),
    vol.Required(CONF_MAX, default=100): _number_field(),
    vol.Required(CONF_STEP, default=1): _number_field(),
    vol.Required(CONF_SCALE, default=1): _number_field(),
    vol.Optional(CONF_DEVICE_CLASS): SelectSelector(
        SelectSelectorConfig(
            options=[cls.value for cls in NumberDeviceClass],
            mode=SelectSelectorMode.DROPDOWN,
            # the number device classes are also sensor device classes
            translation_key="sensor_device_class",
            sort=True,
        )
    ),
    vol.Optional(CONF_UNIT_OF_MEASUREMENT): SelectSelector(
        SelectSelectorConfig(
            options=sorted(
                {
                    str(unit)
                    for units in NUMBER_UNITS.values()
                    for unit in units
                    if unit is not None
                }
            ),
            custom_value=True,
            mode=SelectSelectorMode.DROPDOWN,
            translation_key="sensor_unit_of_measurement",
            sort=True,
        )
    ),
    vol.Required(CONF_MODE, default=NumberMode.BOX.value): SelectSelector(
        SelectSelectorConfig(
            options=[NumberMode.BOX.value, NumberMode.SLIDER.value],
            mode=SelectSelectorMode.LIST,
            translation_key="number_mode",
        )
    ),
}

DATA_SCHEMA_PLC = vol.Schema(PLC_SETUP)

DATA_SCHEMA_DIRECT = vol.Schema(DIRECT_SETUP)

# choice of a controller found by the scan when adding one
CONF_CONTROLLER = "controller"
CHOICE_MANUAL = "manual"

# a found controller: NAD and IP come from the scan
DATA_SCHEMA_DISCOVERED = vol.Schema(
    {key: value for key, value in DIRECT_SETUP.items() if key == CONF_PASSWORD}
)

DATA_SCHEMA_EDIT_SELECT = vol.Schema(SELECT_SETUP)

DATA_SCHEMA_EDIT_SENSOR = vol.Schema(SENSOR_SETUP)

DATA_SCHEMA_EDIT_BINARY_SENSOR = vol.Schema(BINARY_SENSOR_SETUP)

DATA_SCHEMA_EDIT_NUMBER = vol.Schema(NUMBER_SETUP)


class ControllerError(Exception):
    """The controller can't be reached, the error is shown in the form."""

    def __init__(self, error: str) -> None:
        """Initialize with the error key."""
        super().__init__(error)
        self.error = error


def _scgi_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """Return the options of a controller reached through the scgi server."""
    config: dict[str, Any] = COMBINED_SCHEMA(user_input)
    return {
        CONF_HOST: config[CONF_HOST],
        CONF_PORT: int(config[CONF_PORT]),
        CONF_ADDRESS: int(config[CONF_ADDRESS]),
        CONF_CONNECTION: CONNECTION_SCGI,
    }


def _direct_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """Return the options of a directly connected controller."""
    options: dict[str, Any] = {
        CONF_ADDRESS: int(user_input[CONF_ADDRESS]),
        CONF_CONNECTION: CONNECTION_DIRECT,
    }
    if ip := user_input.get(CONF_IP_ADDRESS, "").strip():
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            raise ControllerError("invalid_ip") from None
        options[CONF_IP_ADDRESS] = ip
    if (password := user_input.get(CONF_PASSWORD)) is not None:
        options[CONF_PASSWORD] = int(password)
    return options


def _title(options: Mapping[str, Any]) -> str:
    """Return the config entry title."""
    if options[CONF_CONNECTION] == CONNECTION_DIRECT:
        return f"c{options[CONF_ADDRESS]}"
    return f"c{options[CONF_ADDRESS]}@{options[CONF_HOST]}:{options[CONF_PORT]}"


async def _async_check_scgi(hass: HomeAssistant, options: dict[str, Any]) -> None:
    """Check the scgi server reaches a running controller."""
    try:
        device = await _async_get_device(
            hass, options[CONF_HOST], options[CONF_PORT], options[CONF_ADDRESS]
        )
    except CybroConnectionError:
        LOGGER.error(
            "Can not connect to cybro scgi server: %s:%s",
            options[CONF_HOST],
            options[CONF_PORT],
        )
        raise ControllerError("cannot_connect") from None

    # scgi server 3.x reports a running controller as "ok", 2.x as "run"
    if device.plc_info is None or device.plc_info.plc_status not in ("ok", "run"):
        raise ControllerError("plc_not_existing")


async def _async_check_direct(
    hass: HomeAssistant, options: dict[str, Any], flow_id: str
) -> None:
    """Check the controller answers and runs a program."""
    nad = options[CONF_ADDRESS]
    transport = await async_get_transport(hass, flow_id)
    try:
        cybro = CybroDirect(
            transport,
            nad,
            ip=options.get(CONF_IP_ADDRESS),
            password=options.get(CONF_PASSWORD),
        )
        response = await cybro.request({f"c{nad}.sys.plc_status": ""})
    except AbusResponseError as err:
        LOGGER.error("Controller c%s refused the connection: %s", nad, err)
        raise ControllerError("access_denied") from None
    except CybroConnectionError as err:
        LOGGER.error("Controller c%s doesn't answer: %s", nad, err)
        raise ControllerError("no_answer") from None
    finally:
        async_release_transport(hass, flow_id)
    if response["var"]["value"] != "ok":
        raise ControllerError("no_program")


async def _async_get_device(
    hass: HomeAssistant, host: str, port: int, address: int
) -> Device:
    """Get device information from Cybro device."""
    session = async_get_clientsession(hass)
    cybro = Cybro(host, port=port, session=session, nad=address)
    return await cybro.update(
        plc_nad=address,
        device_type=1,
    )


async def validate_sensor_setup(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate sensor input."""
    _set_array_tag(user_input, _array_tag(handler, user_input))
    user_input[CONF_UNIQUE_ID] = str(uuid.uuid1())

    # Default name is tag name
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = user_input[CONF_TAG]

    # Standard behavior is to merge the result with the options.
    # In this case, we want to add a sub-item so we update the options directly.
    sensors: list[dict[str, Any]] = handler.options.setdefault(SENSOR_DOMAIN, [])
    sensors.append(user_input)
    return {}


async def validate_binary_sensor_setup(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate binary sensor input, the template selector checks the syntax."""
    _set_array_tag(user_input, _array_tag(handler, user_input))
    user_input[CONF_UNIQUE_ID] = str(uuid.uuid1())

    # Default name is tag name
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = user_input[CONF_TAG]

    binary_sensors: list[dict[str, Any]] = handler.options.setdefault(
        BINARY_SENSOR_DOMAIN, []
    )
    binary_sensors.append(user_input)
    return {}


# options key holding the platform of the entity being edited, until it is saved
EDIT_PLATFORM = "_edit_platform"

# platforms of the custom entities, in the order they are listed
CUSTOM_PLATFORMS = (SENSOR_DOMAIN, BINARY_SENSOR_DOMAIN, SELECT_DOMAIN, NUMBER_DOMAIN)


def _entity_key(platform: str, index: int) -> str:
    """Return the key of a custom entity, eg: sensor:0."""
    return f"{platform}:{index}"


def _parse_entity_key(key: str) -> tuple[str, int]:
    """Return platform and index of a custom entity key."""
    platform, index = key.split(":")
    return platform, int(index)


def _entity_names(handler: SchemaCommonFlowHandler) -> dict[str, str]:
    """Return the configured custom entity names by key."""
    return {
        _entity_key(platform, index): (
            f"{config[CONF_NAME]} ({platform.replace('_', ' ').capitalize()})"
        )
        for platform in CUSTOM_PLATFORMS
        for index, config in enumerate(handler.options.get(platform, []))
    }


async def get_select_entity_schema(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return schema for selecting a custom entity."""
    return vol.Schema({vol.Required(CONF_INDEX): vol.In(_entity_names(handler))})


def _parse_select_options(options: list[str]) -> dict[str, int]:
    """Return the select options entered as label=value by label."""
    if not options:
        raise SchemaFlowError("select_options_empty")
    result: dict[str, int] = {}
    for option in options:
        label, _, value = option.rpartition("=")
        label = label.strip()
        if not label:
            raise SchemaFlowError("select_option_invalid")
        try:
            number = int(value)
        except ValueError:
            raise SchemaFlowError("select_option_invalid") from None
        if label in result:
            raise SchemaFlowError("select_option_duplicate_label")
        if number in result.values():
            raise SchemaFlowError("select_option_duplicate_value")
        result[label] = number
    return result


async def validate_select_setup(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate select input."""
    tag = _array_tag(handler, user_input)
    options = _parse_select_options(user_input[CONF_OPTIONS])
    _set_array_tag(user_input, tag)
    user_input[CONF_OPTIONS] = options
    user_input[CONF_UNIQUE_ID] = str(uuid.uuid1())

    # Default name is tag name
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = user_input[CONF_TAG]

    selects: list[dict[str, Any]] = handler.options.setdefault(SELECT_DOMAIN, [])
    selects.append(user_input)
    return {}


async def validate_select_entity(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Store the entity to edit in the flow state."""
    platform, index = _parse_entity_key(user_input[CONF_INDEX])
    handler.flow_state["_idx"] = index
    # the edit form has no variable, the preview takes it from the context
    # the flow context takes extra keys, its TypedDict doesn't list them
    context = cast(dict[str, Any], handler.parent_handler.context)
    context[PREVIEW_TAG] = handler.options[platform][index][CONF_TAG]
    # the next step is chosen from the options only
    handler.options[EDIT_PLATFORM] = platform
    return {}


async def next_edit_step(options: dict[str, Any]) -> str:
    """Return the edit step of the selected entity."""
    return f"edit_{options[EDIT_PLATFORM]}"


async def get_edit_sensor_suggested_values(
    handler: SchemaCommonFlowHandler,
) -> dict[str, Any]:
    """Return suggested values for sensor editing."""
    idx: int = handler.flow_state["_idx"]
    return dict(handler.options[SENSOR_DOMAIN][idx])


async def validate_sensor_edit(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Update edited sensor."""
    handler.options.pop(EDIT_PLATFORM, None)
    sensor: dict[str, Any] = handler.options[SENSOR_DOMAIN][handler.flow_state["_idx"]]
    # Default name is tag name, the tag is not part of the edit form
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = sensor[CONF_TAG]

    # Standard behavior is to merge the result with the options.
    # In this case, we want to add a sub-item so we update the options directly,
    # including popping omitted optional schema items.
    sensor.update(user_input)
    _pop_omitted(sensor, DATA_SCHEMA_EDIT_SENSOR, user_input)
    return {}


async def get_edit_binary_sensor_suggested_values(
    handler: SchemaCommonFlowHandler,
) -> dict[str, Any]:
    """Return suggested values for binary sensor editing."""
    idx: int = handler.flow_state["_idx"]
    return dict(handler.options[BINARY_SENSOR_DOMAIN][idx])


async def validate_binary_sensor_edit(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Update edited binary sensor."""
    handler.options.pop(EDIT_PLATFORM, None)
    idx: int = handler.flow_state["_idx"]
    binary_sensor: dict[str, Any] = handler.options[BINARY_SENSOR_DOMAIN][idx]
    # Default name is tag name, the tag is not part of the edit form
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = binary_sensor[CONF_TAG]
    binary_sensor.update(user_input)
    _pop_omitted(binary_sensor, DATA_SCHEMA_EDIT_BINARY_SENSOR, user_input)
    return {}


async def get_edit_select_suggested_values(
    handler: SchemaCommonFlowHandler,
) -> dict[str, Any]:
    """Return suggested values for select editing."""
    select: dict[str, Any] = handler.options[SELECT_DOMAIN][handler.flow_state["_idx"]]
    return {
        CONF_NAME: select[CONF_NAME],
        CONF_OPTIONS: [
            f"{label}={value}" for label, value in select[CONF_OPTIONS].items()
        ],
    }


async def validate_select_edit(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Update edited select."""
    options = _parse_select_options(user_input[CONF_OPTIONS])
    handler.options.pop(EDIT_PLATFORM, None)

    select: dict[str, Any] = handler.options[SELECT_DOMAIN][handler.flow_state["_idx"]]
    select[CONF_OPTIONS] = options
    # Default name is tag name
    select[CONF_NAME] = user_input.get(CONF_NAME) or select[CONF_TAG]
    return {}


def _check_number(user_input: dict[str, Any], real: bool) -> None:
    """Check range, step and scale of a custom number.

    An integer variable holds whole numbers: minimum, maximum and step must be
    whole multiples of the scale, so every value of the range can be written.
    A real variable takes any value.
    """
    if user_input[CONF_MIN] >= user_input[CONF_MAX]:
        raise SchemaFlowError("number_min_max")
    if user_input[CONF_STEP] <= 0:
        raise SchemaFlowError("number_step")
    if user_input[CONF_SCALE] <= 0:
        raise SchemaFlowError("number_scale")
    if real:
        return
    scale = user_input[CONF_SCALE]

    def is_multiple(value: float) -> bool:
        return bool(abs(value / scale - round(value / scale)) <= 1e-6)

    if not is_multiple(user_input[CONF_STEP]):
        raise SchemaFlowError("number_step_scale")
    if not (is_multiple(user_input[CONF_MIN]) and is_multiple(user_input[CONF_MAX])):
        raise SchemaFlowError("number_range_scale")


async def validate_number_setup(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate number input."""
    tag = _array_tag(handler, user_input)
    _check_number(user_input, is_real_variable(_alc_file(handler), tag))
    _set_array_tag(user_input, tag)
    user_input[CONF_UNIQUE_ID] = str(uuid.uuid1())

    # Default name is tag name
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = user_input[CONF_TAG]

    numbers: list[dict[str, Any]] = handler.options.setdefault(NUMBER_DOMAIN, [])
    numbers.append(user_input)
    return {}


async def get_edit_number_suggested_values(
    handler: SchemaCommonFlowHandler,
) -> dict[str, Any]:
    """Return suggested values for number editing."""
    return dict(handler.options[NUMBER_DOMAIN][handler.flow_state["_idx"]])


async def validate_number_edit(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Update edited number."""
    number: dict[str, Any] = handler.options[NUMBER_DOMAIN][handler.flow_state["_idx"]]
    _check_number(user_input, is_real_variable(_alc_file(handler), number[CONF_TAG]))
    handler.options.pop(EDIT_PLATFORM, None)
    # Default name is tag name, the tag is not part of the edit form
    if user_input.get(CONF_NAME) is None:
        user_input[CONF_NAME] = number[CONF_TAG]
    number.update(user_input)
    _pop_omitted(number, DATA_SCHEMA_EDIT_NUMBER, user_input)
    return {}


async def get_remove_entity_schema(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return schema for custom entity removal."""
    return vol.Schema(
        {vol.Required(CONF_INDEX): cv.multi_select(_entity_names(handler))}
    )


async def validate_remove_entity(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Validate remove custom entities."""
    removed_keys: set[str] = set(user_input[CONF_INDEX])

    # Standard behavior is to merge the result with the options.
    # In this case, we want to remove sub-items so we update the options directly.
    entity_registry = er.async_get(handler.parent_handler.hass)
    for platform in CUSTOM_PLATFORMS:
        if platform not in handler.options:
            continue
        kept: list[dict[str, Any]] = []
        config: dict[str, Any]
        for index, config in enumerate(handler.options[platform]):
            if _entity_key(platform, index) not in removed_keys:
                kept.append(config)
            elif entity_id := entity_registry.async_get_entity_id(
                platform, DOMAIN, config[CONF_UNIQUE_ID]
            ):
                entity_registry.async_remove(entity_id)
        handler.options[platform] = kept
    return {}


# presence: no person turns the signal off
DATA_SCHEMA_PRESENCE = vol.Schema(
    {
        vol.Optional(CONF_PRESENCE_PERSONS): EntitySelector(
            EntitySelectorConfig(domain="person", multiple=True)
        ),
        vol.Required(
            CONF_PRESENCE_ZONES, default=DEFAULT_PRESENCE_ZONES
        ): EntitySelector(EntitySelectorConfig(domain="zone", multiple=True)),
    }
)


async def validate_presence(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Check a zone is chosen, an empty person list turns presence off."""
    if not user_input.get(CONF_PRESENCE_ZONES):
        raise SchemaFlowError("presence_no_zone")
    if not user_input.get(CONF_PRESENCE_PERSONS):
        user_input.pop(CONF_PRESENCE_PERSONS, None)
    return user_input


async def get_polling_schema(handler: SchemaCommonFlowHandler) -> vol.Schema:
    """Return the update interval form, suggesting the default of the connection.

    A set option replaces the suggested default (suggested values of the flow).
    """
    default = int(default_scan_interval(handler.options).total_seconds())
    return vol.Schema(
        {
            vol.Optional(
                CONF_SCAN_INTERVAL, description={"suggested_value": default}
            ): NumberSelector(
                NumberSelectorConfig(
                    min=SCAN_INTERVAL_MIN,
                    max=SCAN_INTERVAL_MAX,
                    step=1,
                    unit_of_measurement="s",
                    mode=NumberSelectorMode.BOX,
                )
            ),
        }
    )


async def validate_polling(
    handler: SchemaCommonFlowHandler, user_input: dict[str, Any]
) -> dict[str, Any]:
    """Store the interval in whole seconds.

    An empty field leaves the key out, the flow removes it: the default applies.
    """
    if (seconds := user_input.get(CONF_SCAN_INTERVAL)) is not None:
        user_input[CONF_SCAN_INTERVAL] = int(seconds)
    return user_input


OPTIONS_FLOW = {
    "init": SchemaFlowMenuStep(
        ["add_entity", "select_edit_entity", "remove_entity", "presence", "polling"]
    ),
    "presence": SchemaFlowFormStep(
        DATA_SCHEMA_PRESENCE, validate_user_input=validate_presence
    ),
    "polling": SchemaFlowFormStep(
        get_polling_schema, validate_user_input=validate_polling
    ),
    "add_entity": SchemaFlowMenuStep(
        [f"add_{platform}" for platform in CUSTOM_PLATFORMS]
    ),
    "add_sensor": SchemaFlowFormStep(
        get_sensor_setup,
        suggested_values=None,
        validate_user_input=validate_sensor_setup,
    ),
    "add_binary_sensor": SchemaFlowFormStep(
        get_binary_sensor_setup,
        suggested_values=None,
        validate_user_input=validate_binary_sensor_setup,
        preview=DOMAIN,
    ),
    "add_select": SchemaFlowFormStep(
        get_select_setup,
        suggested_values=None,
        validate_user_input=validate_select_setup,
    ),
    "add_number": SchemaFlowFormStep(
        get_number_setup,
        suggested_values=None,
        validate_user_input=validate_number_setup,
    ),
    "select_edit_entity": SchemaFlowFormStep(
        get_select_entity_schema,
        suggested_values=None,
        validate_user_input=validate_select_entity,
        next_step=next_edit_step,
    ),
    "edit_sensor": SchemaFlowFormStep(
        DATA_SCHEMA_EDIT_SENSOR,
        suggested_values=get_edit_sensor_suggested_values,
        validate_user_input=validate_sensor_edit,
    ),
    "edit_binary_sensor": SchemaFlowFormStep(
        DATA_SCHEMA_EDIT_BINARY_SENSOR,
        suggested_values=get_edit_binary_sensor_suggested_values,
        validate_user_input=validate_binary_sensor_edit,
        preview=DOMAIN,
    ),
    "edit_select": SchemaFlowFormStep(
        DATA_SCHEMA_EDIT_SELECT,
        suggested_values=get_edit_select_suggested_values,
        validate_user_input=validate_select_edit,
    ),
    "edit_number": SchemaFlowFormStep(
        DATA_SCHEMA_EDIT_NUMBER,
        suggested_values=get_edit_number_suggested_values,
        validate_user_input=validate_number_edit,
    ),
    "remove_entity": SchemaFlowFormStep(
        get_remove_entity_schema,
        suggested_values=None,
        validate_user_input=validate_remove_entity,
    ),
}


# flow context key of the variable shown by the preview of an edited entity
PREVIEW_TAG = "hiq_preview_tag"


class HiqOptionsFlowHandler(SchemaOptionsFlowHandler, OptionsFlowWithReload):
    """Options flow of the custom entities, with a preview of binary sensors.

    Changed options reload the entry (OptionsFlowWithReload).
    """

    @staticmethod
    async def async_setup_preview(hass: HomeAssistant) -> None:
        """Set up the preview websocket command."""
        websocket_api.async_register_command(hass, ws_start_preview)


@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/start_preview",
        vol.Required("flow_id"): str,
        # only the options flow has steps with a preview
        vol.Required("flow_type"): "options_flow",
        vol.Required("user_input"): dict,
    }
)
@callback
def ws_start_preview(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Show the state of a custom binary sensor while it is set up.

    Like the template helper: the result of the template for the current
    value of the variable, updated with every poll.
    """
    # pylint: disable-next=import-outside-toplevel
    from .binary_sensor import render_is_on

    try:
        flow = hass.config_entries.options.async_get(msg["flow_id"])
    except UnknownFlow:
        connection.send_error(msg["id"], "flow_not_found", "Flow not found")
        return
    coordinator = loaded_coordinator(hass, flow["handler"])
    user_input: dict[str, Any] = msg["user_input"]
    tag = user_input.get(CONF_TAG) or flow["context"].get(PREVIEW_TAG)
    index = user_input.get(CONF_ARRAY_INDEX)
    if tag and isinstance(index, (int, float)) and index == int(index):
        tag = f"{tag}[{int(index)}]"
    if coordinator is None or not tag:
        connection.send_result(msg["id"])
        return
    try:
        value_template = Template(
            user_input.get(CONF_VALUE_TEMPLATE) or DEFAULT_BINARY_SENSOR_TEMPLATE,
            hass,
        )
        value_template.ensure_valid()
    except TemplateError as err:
        connection.send_error(msg["id"], "invalid_template", str(err))
        return
    var = f"c{coordinator.cybro.nad}.{tag}"
    attributes: dict[str, Any] = {}
    if device_class := user_input.get(CONF_DEVICE_CLASS):
        attributes["device_class"] = device_class

    @callback
    def async_send_preview() -> None:
        """Send the template result for the current value."""
        res = coordinator.data.vars.get(var)
        value = res.value if res is not None else None
        name = user_input.get(CONF_NAME) or tag
        preview: dict[str, Any] = {"domain": BINARY_SENSOR_DOMAIN}
        try:
            is_on = render_is_on(value, value_template)
        except TemplateError as err:
            preview["error"] = str(err)
        else:
            preview["state"] = (
                "unknown" if is_on is None else ("on" if is_on else "off")
            )
            # the raw value next to the name, to see what the template got
            preview["attributes"] = {
                **attributes,
                "friendly_name": f"{name} ({tag} = {value or '?'})",
            }
        connection.send_message(websocket_api.event_message(msg["id"], preview))

    # poll the variable while the preview is shown
    coordinator.add_vars({var: VarType.STR})
    remove_listener = coordinator.async_add_listener(async_send_preview)

    @callback
    def async_unsubscribe() -> None:
        remove_listener()
        coordinator.remove_vars([var])

    connection.subscriptions[msg["id"]] = async_unsubscribe
    connection.send_result(msg["id"])
    async_send_preview()
    hass.async_create_task(coordinator.async_request_refresh())


class HiqFlowHandler(ConfigFlow, domain=DOMAIN):
    """Handle a HIQ-Home config flow."""

    VERSION = 3
    MINOR_VERSION = 2

    # the found controller (scan or DHCP)
    _discovered: dict[str, Any] | None = None
    # HIQ controllers on the LAN by NAD, None: not scanned yet
    _found: dict[int, dict[str, Any]] | None = None
    # scgi entry of a found controller, switched to the direct connection
    _switch_entry: ConfigEntry | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SchemaOptionsFlowHandler:
        """Return the options flow (custom entities)."""
        return HiqOptionsFlowHandler(config_entry, OPTIONS_FLOW)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how the controller is reached."""
        return self.async_show_menu(step_id="user", menu_options=["direct", "scgi"])

    async def async_step_direct(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a controller reached directly over A-bus (UDP)."""
        if self._found is None:
            # first setup: the integration doesn't scan before it is loaded
            self._found = await self._async_scan()
            if self._found:
                return await self.async_step_direct_pick()
        return await self._async_step_connection(
            "direct", DATA_SCHEMA_DIRECT, _direct_options, user_input
        )

    async def async_step_direct_pick(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a HIQ controller found on the LAN, or enter the NAD."""
        # only reached after the scan found controllers
        found = self._found or {}
        if user_input is not None:
            if user_input[CONF_CONTROLLER] == CHOICE_MANUAL:
                return await self.async_step_direct()
            self._discovered = found[int(user_input[CONF_CONTROLLER])]
            # aborts if the controller is offered under Discovered
            await self.async_set_unique_id(f"c{self._discovered[CONF_ADDRESS]}")
            return await self.async_step_discovery_confirm()
        choices = [
            SelectOptionDict(
                value=str(nad),
                label=f"c{nad} ({data[CONF_IP_ADDRESS]}, HIQ {data[CONF_VERSION]})",
            )
            for nad, data in found.items()
        ]
        choices.append(SelectOptionDict(value=CHOICE_MANUAL, label=CHOICE_MANUAL))
        return self.async_show_form(
            step_id="direct_pick",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CONTROLLER): SelectSelector(
                        SelectSelectorConfig(
                            options=choices,
                            mode=SelectSelectorMode.LIST,
                            translation_key="direct_pick",
                        )
                    )
                }
            ),
        )

    async def _async_scan(self) -> dict[int, dict[str, Any]]:
        """Return the HIQ controllers on the LAN that aren't set up."""
        configured = {
            entry.options.get(CONF_ADDRESS)
            for entry in self._async_current_entries(include_ignore=False)
        }
        found: dict[int, dict[str, Any]] = {}
        try:
            async with async_scan_transport(self.hass) as transport:
                for result in await scan(transport):
                    if result.nad not in configured and (
                        data := await async_discovery_data(
                            self.hass, transport, result, {}
                        )
                    ):
                        found[result.nad] = data
        except (CybroError, OSError) as err:
            LOGGER.debug("Controller scan failed: %s", err)
        return found

    async def async_step_scgi(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add a controller reached through the scgi server."""
        return await self._async_step_connection(
            "scgi", DATA_SCHEMA_PLC, _scgi_options, user_input
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the new connection of the controller."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["reconfigure_direct", "reconfigure_scgi"],
        )

    async def async_step_reconfigure_direct(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect the controller directly."""
        return await self._async_step_connection(
            "reconfigure_direct", DATA_SCHEMA_DIRECT, _direct_options, user_input
        )

    async def async_step_reconfigure_scgi(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect the controller through the scgi server."""
        return await self._async_step_connection(
            "reconfigure_scgi", DATA_SCHEMA_PLC, _scgi_options, user_input
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Ask for the A-bus password the controller refused."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the new A-bus password and reload the entry with it."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            options = {
                key: value
                for key, value in entry.options.items()
                if key != CONF_PASSWORD
            }
            if (password := user_input.get(CONF_PASSWORD)) is not None:
                options[CONF_PASSWORD] = int(password)
            try:
                await _async_check_direct(self.hass, options, self.flow_id)
            except ControllerError as err:
                errors["base"] = err.error
            else:
                return self.async_update_reload_and_abort(entry, options=options)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=DATA_SCHEMA_DISCOVERED,
            errors=errors,
            description_placeholders={"nad": str(entry.options[CONF_ADDRESS])},
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Find the NAD of a Cybrotech device that got an IP address."""
        data = None
        try:
            async with async_scan_transport(self.hass) as transport:
                result = next(
                    (r for r in await scan(transport) if r.ip == discovery_info.ip),
                    None,
                )
                if result is not None:
                    if async_ip_seen(self.hass, result.nad, result.ip):
                        return self.async_abort(reason="already_configured")
                    data = await async_discovery_data(self.hass, transport, result, {})
        except (CybroError, OSError) as err:
            LOGGER.debug("Scan for %s failed: %s", discovery_info.ip, err)
        if data is None:
            # no answer from that IP, or no running HIQ program
            return self.async_abort(reason="not_hiq")
        return await self.async_step_integration_discovery(data)

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """Offer a controller found by the A-bus scan."""
        nad = discovery_info[CONF_ADDRESS]
        self._discovered = discovery_info
        self.context["title_placeholders"] = {"name": f"c{nad}"}
        entry = next(
            (
                entry
                for entry in self._async_current_entries(include_ignore=False)
                if entry.options.get(CONF_ADDRESS) == nad
            ),
            None,
        )
        if entry is not None:
            # own unique id: ignoring the offer must not touch the entry's id
            await self.async_set_unique_id(f"c{nad}_switch")
            self._abort_if_unique_id_configured()
            self._switch_entry = entry
            return await self.async_step_discovery_switch()
        await self.async_set_unique_id(f"c{nad}")
        self._abort_if_unique_id_configured()
        return await self.async_step_discovery_confirm()

    async def async_step_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the found controller."""
        return await self._async_step_connection(
            "discovery_confirm",
            DATA_SCHEMA_DISCOVERED,
            self._discovered_options,
            user_input,
        )

    async def async_step_discovery_switch(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Connect the found controller of an scgi entry directly."""
        return await self._async_step_connection(
            "discovery_switch",
            DATA_SCHEMA_DISCOVERED,
            self._discovered_options,
            user_input,
        )

    def _discovered_options(self, user_input: dict[str, Any]) -> dict[str, Any]:
        """Return the options of the found controller (found by broadcast)."""
        discovered = self._discovered or {}
        return _direct_options({**user_input, CONF_ADDRESS: discovered[CONF_ADDRESS]})

    def _description_placeholders(self, step_id: str) -> dict[str, str] | None:
        """Return the placeholders of a form."""
        if step_id.endswith("scgi"):
            return {"docs_url": DOCS_URL}
        if self._discovered is None:
            return None
        placeholders = {
            "nad": str(self._discovered[CONF_ADDRESS]),
            "ip": self._discovered[CONF_IP_ADDRESS],
        }
        if self._switch_entry is not None:
            return placeholders | {"title": self._switch_entry.title}
        return placeholders | {"version": self._discovered[CONF_VERSION]}

    def _connection_entry(self) -> ConfigEntry | None:
        """Return the entry whose connection is changed, None for a new one."""
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return self._switch_entry

    async def _async_step_connection(
        self,
        step_id: str,
        schema: vol.Schema,
        get_options: Callable[[dict[str, Any]], dict[str, Any]],
        user_input: dict[str, Any] | None,
    ) -> ConfigFlowResult:
        """Show a connection form, check it and create or update the entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                options = get_options(user_input)
                await self._async_check_controller(options)
            except ControllerError as err:
                field = CONF_IP_ADDRESS if err.error == "invalid_ip" else "base"
                errors[field] = err.error
            else:
                return self._async_finish(options)
        suggested: Mapping[str, Any] | None = user_input
        if suggested is None and self.source == SOURCE_RECONFIGURE:
            suggested = self._get_reconfigure_entry().options
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders=self._description_placeholders(step_id),
        )

    async def _async_check_controller(self, options: dict[str, Any]) -> None:
        """Abort for a controller that is already set up, check it answers."""
        nad = options[CONF_ADDRESS]
        if (entry := self._connection_entry()) is not None:
            if nad != entry.options[CONF_ADDRESS]:
                raise AbortFlow("wrong_controller")
        else:
            # entries of the same controller from before version 3 keep an
            # old unique id, so also compare the NAD
            await self.async_set_unique_id(f"c{nad}")
            self._abort_if_unique_id_configured()
            self._async_abort_entries_match({CONF_ADDRESS: nad})
        if options[CONF_CONNECTION] == CONNECTION_DIRECT:
            await _async_check_direct(self.hass, options, self.flow_id)
        else:
            await _async_check_scgi(self.hass, options)

    @callback
    def _async_finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        """Create the entry, or update the connection of an existing one."""
        if (entry := self._connection_entry()) is None:
            return self.async_create_entry(
                title=_title(options), data={}, options=options
            )
        entities = {
            key: value
            for key, value in entry.options.items()
            if key not in CONNECTION_KEYS
        }
        return self.async_update_reload_and_abort(
            entry,
            title=_title(options),
            options=options | entities,
            reason=(
                "reconfigure_successful"
                if self.source == SOURCE_RECONFIGURE
                else "switched"
            ),
        )
