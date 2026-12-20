"""Tests for the HIQ-Home config and options flow."""

from __future__ import annotations

from unittest.mock import Mock

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.data_entry_flow import InvalidData
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.hiq.const import DOCS_URL
from custom_components.hiq.const import DOMAIN
from custom_components.hiq.config_flow import _coordinator
from custom_components.hiq.coordinator import alc_variables
from custom_components.hiq.coordinator import is_real_variable
from custom_components.hiq.number import _decimals

from .const import HOST, NAD, OPTIONS, TITLE, UNIQUE_ID, USER_INPUT
from .fake_controller import HIQ_TAGS, FakeController


async def _start_user_flow(hass: HomeAssistant) -> dict:
    """Start adding a controller through the scgi server."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "user"
    assert result["menu_options"] == ["direct", "scgi"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "scgi"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "scgi"
    assert result["description_placeholders"] == {"docs_url": DOCS_URL}
    return result


@pytest.mark.parametrize("plc_status", ["ok", "run"])
async def test_user_flow(
    hass: HomeAssistant, controller: FakeController, plc_status: str
) -> None:
    """Test a running controller is added and set up."""
    controller.values[f"c{NAD}.sys.plc_status"] = plc_status
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    entry = result["result"]
    assert entry.version == 3
    assert entry.unique_id == UNIQUE_ID
    assert entry.options == OPTIONS
    assert entry.data == {}
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_user_flow_cannot_connect(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test an unreachable SCGI server shows an error and can be retried."""
    controller.online = False
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}

    controller.online = True
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_plc_not_existing(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test a controller without a running program is rejected."""
    controller.values[f"c{NAD}.sys.plc_status"] = "pgm missing"
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "plc_not_existing"}


async def test_user_flow_already_configured(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test the same controller can not be added twice."""
    mock_config_entry.add_to_hass(hass)
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_already_configured_on_other_server(
    hass: HomeAssistant,
    controller: FakeController,
    mock_config_entry: MockConfigEntry,
) -> None:
    """Test a controller is only added once, whatever server it is reached by."""
    mock_config_entry.add_to_hass(hass)
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**USER_INPUT, "host": f"x{HOST}"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_already_configured_with_old_unique_id(
    hass: HomeAssistant, controller: FakeController
) -> None:
    """Test an entry that kept its old unique id still blocks its controller."""
    MockConfigEntry(
        domain=DOMAIN, version=3, title=TITLE, unique_id=TITLE, options=OPTIONS
    ).add_to_hass(hass)
    result = await _start_user_flow(hass)

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _options_menu(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def _options_step(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> dict:
    result = await _options_menu(hass, entry, step)
    assert result["type"] is FlowResultType.FORM
    return result


async def _add_entity_step(
    hass: HomeAssistant, entry: MockConfigEntry, platform: str
) -> dict:
    result = await _options_menu(hass, entry, "add_entity")
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": f"add_{platform}"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == f"add_{platform}"
    return result


async def _reload_data(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Wait for the entry reload and read the new variables."""
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def _add_sensor(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict
) -> None:
    result = await _add_entity_step(hass, entry, "sensor")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)


async def _remove_entities(
    hass: HomeAssistant, entry: MockConfigEntry, *keys: str
) -> None:
    result = await _options_step(hass, entry, "remove_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": list(keys)}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()


async def _remove_sensor(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await _remove_entities(hass, entry, "sensor:0")
    assert entry.options["sensor"] == []


def _custom_entities(hass: HomeAssistant, entry: MockConfigEntry) -> list[str]:
    """Return the entity ids of the custom sensors device."""
    device = dr.async_get(hass).async_get_device_by_identifier(
        (DOMAIN, f"{NAD} custom"), entry.entry_id
    )
    if device is None:
        return []
    return [
        e.entity_id for e in er.async_entries_for_device(er.async_get(hass), device.id)
    ]


async def test_options_flow_menu(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the options menu: custom entities, presence and polling."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)

    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [
        "add_entity",
        "select_edit_entity",
        "remove_entity",
        "presence",
        "polling",
    ]


async def test_options_flow_custom_sensor(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test adding, editing and removing a custom sensor."""
    entry = init_integration

    # add
    await _add_sensor(
        hass,
        entry,
        {
            "tag": "th00_max_time",
            "name": "Max time",
            "value_template": "{{ value | int * 2 }}",
            "unit_of_measurement": "min",
        },
    )
    assert entry.options["sensor"][0]["tag"] == "th00_max_time"
    [entity_id] = _custom_entities(hass, entry)
    state = hass.states.get(entity_id)
    assert state.state == "120"
    assert state.name.endswith("Max time")
    assert state.attributes["unit_of_measurement"] == "min"

    # edit: name changes, the template is dropped
    result = await _options_step(hass, entry, "select_edit_entity")
    assert result["data_schema"].schema["index"].container == {
        "sensor:0": "Max time (Sensor)"
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "sensor:0"}
    )
    assert result["step_id"] == "edit_sensor"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"name": "Activation time"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["sensor"][0]["name"] == "Activation time"
    assert "value_template" not in entry.options["sensor"][0]
    await _reload_data(hass, entry)
    assert _custom_entities(hass, entry) == [entity_id]
    assert hass.states.get(entity_id).state == "60"

    # remove
    await _remove_sensor(hass, entry)
    assert hass.states.get(entity_id) is None


async def test_options_flow_remove_sensor_from_registry(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a removed custom sensor is also removed from the entity registry."""
    await _add_sensor(hass, init_integration, {"tag": "th00_max_time"})
    [entity_id] = _custom_entities(hass, init_integration)

    await _remove_sensor(hass, init_integration)

    assert er.async_get(hass).async_get(entity_id) is None


async def test_options_flow_custom_sensor_for_existing_tag(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a custom sensor for a tag that already has an entity is created."""
    await _add_sensor(hass, init_integration, {"tag": "scan_time"})

    [entity_id] = _custom_entities(hass, init_integration)
    assert hass.states.get(entity_id).state == "5"
    assert hass.states.get("sensor.system_c1000_diagnostic_scan_time").state == "5"


@pytest.mark.parametrize(
    ("tag", "value", "device", "migrated"),
    [
        ("th00_max_time", "60", (DOMAIN, f"{NAD} custom"), True),
        ("scan_time", "5", (DOMAIN, NAD), False),
    ],
    ids=["custom_sensor", "built_in_sensor"],
)
async def test_custom_sensor_unique_id_migration(
    hass: HomeAssistant,
    controller: FakeController,
    enable_all_entities: None,
    tag: str,
    value: str,
    device: tuple,
    migrated: bool,
) -> None:
    """Test custom sensors move from the tag to their own unique id.

    Built-in sensors used the same tag as unique id and must not be taken over.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=3,
        title=TITLE,
        unique_id=UNIQUE_ID,
        options={
            **OPTIONS,
            "sensor": [{"tag": tag, "name": "Custom", "unique_id": "abc"}],
        },
    )
    entry.add_to_hass(hass)
    device_entry = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={device}
    )
    entity_registry = er.async_get(hass)
    old = entity_registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"c{NAD}.{tag}",
        config_entry=entry,
        device_id=device_entry.id,
        suggested_object_id="old_sensor",
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await _reload_data(hass, entry)

    custom = entity_registry.async_get_entity_id("sensor", DOMAIN, "abc")
    assert (custom == old.entity_id) is migrated
    assert hass.states.get(custom).state == value
    assert entity_registry.async_get(old.entity_id).unique_id == (
        "abc" if migrated else f"c{NAD}.{tag}"
    )


async def test_options_flow_only_lists_own_variables(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the variable list contains the variables without controller prefix."""
    result = await _add_entity_step(hass, init_integration, "sensor")

    options = [
        option["value"]
        for option in result["data_schema"].schema["tag"].config["options"]
    ]
    assert "scan_time" in options
    assert not [option for option in options if option.startswith(f"c{NAD}.")]


async def _add_select(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict
) -> None:
    result = await _add_entity_step(hass, entry, "select")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)


async def test_options_flow_add_select(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test adding a custom select with label=value options."""
    entry = init_integration

    await _add_select(
        hass,
        entry,
        {
            "tag": "th00_max_time",
            "name": "Activation",
            "options": ["short=30", " normal = 60 ", "never=-1", "a=b=2"],
        },
    )

    [select] = entry.options["select"]
    assert select["tag"] == "th00_max_time"
    assert select["options"] == {"short": 30, "normal": 60, "never": -1, "a=b": 2}
    assert select["unique_id"]
    [entity_id] = _custom_entities(hass, entry)
    state = hass.states.get(entity_id)
    assert state.state == "normal"
    assert state.name.endswith("Activation")
    assert state.attributes["options"] == ["short", "normal", "never", "a=b"]


async def test_options_flow_add_select_default_name(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the tag is the name of a custom select without name."""
    await _add_select(
        hass, init_integration, {"tag": "th00_max_time", "options": ["on=1"]}
    )

    assert init_integration.options["select"][0]["name"] == "th00_max_time"


async def test_options_flow_add_select_lists_own_variables(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test the select variable list contains the variables without prefix."""
    result = await _add_entity_step(hass, init_integration, "select")

    options = [
        option["value"]
        for option in result["data_schema"].schema["tag"].config["options"]
    ]
    assert "th00_max_time" in options
    assert not [option for option in options if option.startswith(f"c{NAD}.")]


@pytest.mark.parametrize(
    ("options", "error"),
    [
        ([], "select_options_empty"),
        (["on"], "select_option_invalid"),
        (["on=one"], "select_option_invalid"),
        (["=1"], "select_option_invalid"),
        (["on=1", " on =2"], "select_option_duplicate_label"),
        (["on=1", "off=1"], "select_option_duplicate_value"),
    ],
)
async def test_options_flow_add_select_invalid_options(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    options: list[str],
    error: str,
) -> None:
    """Test invalid options show an error and store nothing."""
    result = await _add_entity_step(hass, init_integration, "select")

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tag": "th00_max_time", "options": options}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert "select" not in init_integration.options


def _suggested_values(result: dict) -> dict:
    return {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description and "suggested_value" in key.description
    }


async def _edit_select_step(hass: HomeAssistant, entry: MockConfigEntry) -> dict:
    result = await _options_step(hass, entry, "select_edit_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "select:0"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "edit_select"
    return result


async def test_options_flow_edit_select(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test editing name and options of a custom select."""
    entry = init_integration
    await _add_select(
        hass,
        entry,
        {"tag": "th00_max_time", "name": "Activation", "options": ["short=30"]},
    )
    [entity_id] = _custom_entities(hass, entry)
    unique_id = entry.options["select"][0]["unique_id"]

    result = await _options_step(hass, entry, "select_edit_entity")
    assert result["data_schema"].schema["index"].container == {
        "select:0": "Activation (Select)"
    }
    result = await _edit_select_step(hass, entry)
    assert _suggested_values(result) == {
        "name": "Activation",
        "options": ["short=30"],
    }
    assert "tag" not in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"options": ["short=30", "normal=60"]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["select"] == [
        {
            "tag": "th00_max_time",
            "name": "th00_max_time",
            "unique_id": unique_id,
            "options": {"short": 30, "normal": 60},
        }
    ]
    await _reload_data(hass, entry)
    assert _custom_entities(hass, entry) == [entity_id]
    state = hass.states.get(entity_id)
    assert state.state == "normal"
    assert state.attributes["options"] == ["short", "normal"]


async def test_options_flow_edit_select_invalid_options(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test invalid options on edit show an error and keep the select."""
    entry = init_integration
    await _add_select(hass, entry, {"tag": "th00_max_time", "options": ["on=1"]})
    result = await _edit_select_step(hass, entry)

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"options": ["on=1", "off=1"]}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "select_option_duplicate_value"}
    assert entry.options["select"][0]["options"] == {"on": 1}


async def test_options_flow_remove_select(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a removed custom select is removed from states and registry."""
    entry = init_integration
    await _add_select(hass, entry, {"tag": "th00_max_time", "options": ["on=1"]})
    [entity_id] = _custom_entities(hass, entry)

    await _remove_entities(hass, entry, "select:0")

    assert entry.options["select"] == []
    assert hass.states.get(entity_id) is None
    assert er.async_get(hass).async_get(entity_id) is None


async def test_options_flow_remove_sensor_and_select(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test removing a sensor and a select together keeps the other entities."""
    entry = init_integration
    await _add_sensor(hass, entry, {"tag": "th00_max_time", "name": "Sensor"})
    await _add_select(
        hass, entry, {"tag": "th00_max_time", "name": "First", "options": ["on=1"]}
    )
    await _add_select(
        hass, entry, {"tag": "scan_time", "name": "Second", "options": ["on=1"]}
    )
    registry = er.async_get(hass)
    removed = [
        registry.async_get_entity_id(
            "sensor", DOMAIN, entry.options["sensor"][0]["unique_id"]
        ),
        registry.async_get_entity_id(
            "select", DOMAIN, entry.options["select"][0]["unique_id"]
        ),
    ]
    kept = registry.async_get_entity_id(
        "select", DOMAIN, entry.options["select"][1]["unique_id"]
    )

    result = await _options_step(hass, entry, "remove_entity")
    assert result["data_schema"].schema["index"].options == {
        "sensor:0": "Sensor (Sensor)",
        "select:0": "First (Select)",
        "select:1": "Second (Select)",
    }
    await _remove_entities(hass, entry, "sensor:0", "select:0")
    await _reload_data(hass, entry)

    assert entry.options["sensor"] == []
    assert [select["name"] for select in entry.options["select"]] == ["Second"]
    assert [registry.async_get(entity_id) for entity_id in removed] == [None, None]
    assert _custom_entities(hass, entry) == [kept]


async def test_options_flow_edit_sensor_default_name(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test an edited custom sensor without name is named after its tag."""
    entry = init_integration
    await _add_sensor(hass, entry, {"tag": "th00_max_time", "name": "Max time"})

    result = await _options_step(hass, entry, "select_edit_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "sensor:0"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["sensor"][0]["name"] == "th00_max_time"


async def _add_number(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict
) -> dict:
    result = await _add_entity_step(hass, entry, "number")
    return await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )


SETPOINT_NUMBER = {
    "tag": "th00_setpoint",
    "name": "Setpoint",
    "min": 5,
    "max": 30,
    "step": 0.5,
    "scale": 0.1,
    "device_class": "temperature",
    "unit_of_measurement": "°C",
    "mode": "slider",
}


async def test_options_flow_add_entity_offers_number(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a number can be added like a sensor or a select."""
    result = await _options_menu(hass, init_integration, "add_entity")

    assert result["menu_options"] == [
        "add_sensor",
        "add_binary_sensor",
        "add_select",
        "add_number",
    ]


async def test_options_flow_add_number(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a custom number shows the scaled value and writes the raw value."""
    entry = init_integration

    result = await _add_number(hass, entry, SETPOINT_NUMBER)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)

    [number] = entry.options["number"]
    assert number == {**SETPOINT_NUMBER, "unique_id": number["unique_id"]}
    [entity_id] = _custom_entities(hass, entry)
    assert entity_id.startswith("number.")
    state = hass.states.get(entity_id)
    assert state.state == "22.0"
    assert state.name.endswith("Setpoint")
    assert state.attributes["min"] == 5
    assert state.attributes["max"] == 30
    assert state.attributes["step"] == 0.5
    assert state.attributes["mode"] == "slider"
    assert state.attributes["unit_of_measurement"] == "°C"
    assert state.attributes["device_class"] == "temperature"
    assert state.attributes["variable"] == "c1000.th00_setpoint"

    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": entity_id, "value": 21.5},
        blocking=True,
    )
    assert controller.written("c1000.th00_setpoint") == ["215"]


async def test_options_flow_add_number_defaults(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a number with only a variable: 0..100 in steps of 1, unscaled box."""
    entry = init_integration
    result = await _add_entity_step(hass, entry, "number")
    defaults = {
        str(key): key.default()
        for key in result["data_schema"].schema
        if callable(key.default)
    }
    assert defaults == {"min": 0, "max": 100, "step": 1, "scale": 1, "mode": "box"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tag": "th00_max_time", **defaults}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)

    assert entry.options["number"][0]["name"] == "th00_max_time"
    [entity_id] = _custom_entities(hass, entry)
    state = hass.states.get(entity_id)
    assert state.state == "60"
    assert state.attributes["mode"] == "box"
    assert "unit_of_measurement" not in state.attributes

    await hass.services.async_call(
        "number", "set_value", {"entity_id": entity_id, "value": 75}, blocking=True
    )
    assert controller.written("c1000.th00_max_time") == ["75"]


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"min": 30, "max": 30}, "number_min_max"),
        ({"min": 31}, "number_min_max"),
        ({"step": 0}, "number_step"),
        ({"scale": 0}, "number_scale"),
        ({"scale": -0.1}, "number_scale"),
        ({"step": 0.25}, "number_step_scale"),
        ({"min": 5.05}, "number_range_scale"),
        ({"max": 29.95}, "number_range_scale"),
    ],
)
async def test_options_flow_add_number_invalid(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    changes: dict,
    error: str,
) -> None:
    """Test an invalid range, step or scale shows an error and adds nothing."""
    result = await _add_number(hass, init_integration, {**SETPOINT_NUMBER, **changes})

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert "number" not in init_integration.options


async def test_options_flow_edit_number(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test editing a custom number keeps its entity and drops cleared fields."""
    entry = init_integration
    await _add_number(hass, entry, SETPOINT_NUMBER)
    await _reload_data(hass, entry)
    [entity_id] = _custom_entities(hass, entry)
    unique_id = entry.options["number"][0]["unique_id"]

    result = await _options_step(hass, entry, "select_edit_entity")
    assert result["data_schema"].schema["index"].container == {
        "number:0": "Setpoint (Number)"
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "number:0"}
    )
    assert result["step_id"] == "edit_number"
    assert "tag" not in result["data_schema"].schema
    assert _suggested_values(result)["scale"] == 0.1

    edited = {k: v for k, v in SETPOINT_NUMBER.items() if k != "tag"}
    edited.pop("unit_of_measurement")
    edited.pop("device_class")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**edited, "max": 25, "mode": "box"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)

    [number] = entry.options["number"]
    assert number["max"] == 25
    assert number["mode"] == "box"
    assert "unit_of_measurement" not in number
    assert "device_class" not in number
    assert number["unique_id"] == unique_id
    assert _custom_entities(hass, entry) == [entity_id]
    state = hass.states.get(entity_id)
    assert state.attributes["max"] == 25
    assert "unit_of_measurement" not in state.attributes


async def test_options_flow_edit_number_invalid(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test an invalid edit shows an error and keeps the number."""
    entry = init_integration
    await _add_number(hass, entry, SETPOINT_NUMBER)
    await _reload_data(hass, entry)
    result = await _options_step(hass, entry, "select_edit_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "number:0"}
    )
    edited = {k: v for k, v in SETPOINT_NUMBER.items() if k != "tag"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**edited, "min": 40}
    )

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "number_min_max"}
    assert entry.options["number"][0]["min"] == 5


async def test_options_flow_remove_number(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a removed custom number is removed from states and registry."""
    entry = init_integration
    await _add_number(hass, entry, SETPOINT_NUMBER)
    await _reload_data(hass, entry)
    [entity_id] = _custom_entities(hass, entry)

    await _remove_entities(hass, entry, "number:0")

    assert entry.options["number"] == []
    assert hass.states.get(entity_id) is None
    assert er.async_get(hass).async_get(entity_id) is None


# a real variable next to the HIQ variables, and a real array
REAL_TAGS = {"flow_rate": "1.25", "gain[0]": "0.5", "gain[1]": "1.5"}
FLOW_NUMBER = {
    "tag": "flow_rate",
    "min": 0.005,
    "max": 9.995,
    "step": 0.01,
    "scale": 1,
    "mode": "box",
}


class TestRealNumbers:
    """Custom numbers on a real variable take steps finer than the scale."""

    @pytest.fixture
    def controller(self, aioclient_mock: AiohttpClientMocker) -> FakeController:
        """Return a controller with real variables."""
        fake = FakeController(HIQ_TAGS | REAL_TAGS)
        fake.register(aioclient_mock)
        return fake

    @pytest.mark.parametrize(("scale", "written"), [(1, "2.37"), (0.1, "23.7")])
    async def test_add_real_number(
        self,
        hass: HomeAssistant,
        controller: FakeController,
        init_integration: MockConfigEntry,
        scale: float,
        written: str,
    ) -> None:
        """Test a step and range finer than the scale, written unrounded."""
        entry = init_integration
        result = await _add_number(hass, entry, {**FLOW_NUMBER, "scale": scale})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await _reload_data(hass, entry)

        [entity_id] = _custom_entities(hass, entry)
        state = hass.states.get(entity_id)
        assert state.attributes["step"] == 0.01
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": 2.37},
            blocking=True,
        )
        assert controller.written("c1000.flow_rate") == [written]

    async def test_add_real_array_element(
        self,
        hass: HomeAssistant,
        controller: FakeController,
        init_integration: MockConfigEntry,
    ) -> None:
        """Test an element of a real array is a real variable too."""
        entry = init_integration
        result = await _add_number(
            hass, entry, {**FLOW_NUMBER, "tag": "gain", "array_index": 1}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await _reload_data(hass, entry)

        [entity_id] = _custom_entities(hass, entry)
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": entity_id, "value": 0.75},
            blocking=True,
        )
        assert controller.written("c1000.gain[1]") == ["0.75"]

    async def test_edit_real_number(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test an edit of a real number keeps a step finer than the scale."""
        entry = init_integration
        await _add_number(hass, entry, FLOW_NUMBER)
        await _reload_data(hass, entry)
        result = await _options_step(hass, entry, "select_edit_entity")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"index": "number:0"}
        )
        edited = {k: v for k, v in FLOW_NUMBER.items() if k != "tag"}

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**edited, "step": 0.001}
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options["number"][0]["step"] == 0.001

    async def test_int_number_still_checked(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test an integer variable still needs a step of whole scale units."""
        result = await _add_number(
            hass, init_integration, {**FLOW_NUMBER, "tag": "th00_max_time"}
        )

        assert result["errors"] == {"base": "number_step_scale"}


def test_alc_variables() -> None:
    """Test size and type of the allocation file, real arrays included."""
    alc = (
        ";Addr Id    Array Offset Size Scope  Type  Name   Description\n"
        "0050  00000 1     0      2    global int   level  Level\n"
        "0052  00001 4     0      4    global REAL  gain   Gains\n"
        "garbage line"
    )

    assert alc_variables(alc) == {"level": (1, "int"), "gain": (4, "real")}
    assert is_real_variable(alc, "gain[2]")
    assert not is_real_variable(alc, "level")
    assert not is_real_variable(alc, "unknown")
    assert not is_real_variable(None, "gain")


@pytest.mark.parametrize(
    ("value", "decimals"),
    [(1, 0), (100.0, 0), (0.1, 1), (0.5, 1), (0.05, 2), (0.000001, 6), (1e-08, 8)],
)
def test_number_decimals(value: float, decimals: int) -> None:
    """Test the display precision of scale and step, also in exponent form."""
    assert _decimals(value) == decimals


async def _add_binary_sensor(
    hass: HomeAssistant, entry: MockConfigEntry, user_input: dict
) -> None:
    result = await _add_entity_step(hass, entry, "binary_sensor")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)


async def _set_value(
    hass: HomeAssistant,
    controller: FakeController,
    entry: MockConfigEntry,
    tag: str,
    value: str,
) -> None:
    controller.values[f"c1000.{tag}"] = value
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


DEFAULT_TEMPLATE = "{{ value | float(0) != 0 }}"


async def test_options_flow_add_binary_sensor(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test a custom binary sensor is on when its variable is not 0 by default."""
    entry = init_integration
    result = await _add_entity_step(hass, entry, "binary_sensor")
    assert result["preview"] == DOMAIN
    defaults = {
        str(key): key.default()
        for key in result["data_schema"].schema
        if callable(key.default)
    }
    assert defaults == {"value_template": DEFAULT_TEMPLATE}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "tag": "th00_outputsdf",
            "name": "Window",
            "device_class": "window",
            **defaults,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)

    [binary_sensor] = entry.options["binary_sensor"]
    assert binary_sensor == {
        "tag": "th00_outputsdf",
        "name": "Window",
        "device_class": "window",
        "value_template": DEFAULT_TEMPLATE,
        "unique_id": binary_sensor["unique_id"],
    }
    [entity_id] = _custom_entities(hass, entry)
    assert entity_id.startswith("binary_sensor.")
    state = hass.states.get(entity_id)
    assert state.state == "off"
    assert state.name.endswith("Window")
    assert state.attributes["device_class"] == "window"
    assert state.attributes["variable"] == "c1000.th00_outputsdf"

    for value, expected in (("2", "on"), ("-1", "on"), ("0.5", "on"), ("0", "off")):
        await _set_value(hass, controller, entry, "th00_outputsdf", value)
        assert hass.states.get(entity_id).state == expected, value


@pytest.mark.parametrize(
    ("value_template", "raw", "state"),
    [
        ("{{ value | float(0) == 0 }}", "0", "on"),
        ("{{ value | float(0) == 0 }}", "3", "off"),
        ("{{ value | int(0) > 100 }}", "101", "on"),
        ("{{ value | int(0) > 100 }}", "100", "off"),
        ("{{ value | int(0) != 1 }}", "2", "on"),
        ("{{ value | int(0) != 1 }}", "1", "off"),
        ("{{ value | int(0) | bitwise_and(4) > 0 }}", "6", "on"),
        ("{{ value | int(0) | bitwise_and(4) > 0 }}", "3", "off"),
        ("{{ value_json > 1.5 }}", "2.5", "on"),
        ("{{ value == 'on' }}", "on", "on"),
        ("{{ value | float(0) != 0 }}", "?", "unknown"),
        # an error makes it unknown, not off
        ("{{ value | int > 100 }}", "abc", "unknown"),
    ],
)
async def test_binary_sensor_template(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    value_template: str,
    raw: str,
    state: str,
) -> None:
    """Test the template decides the state for the raw value of the variable."""
    entry = init_integration
    await _add_binary_sensor(
        hass, entry, {"tag": "th00_setpoint", "value_template": value_template}
    )
    [entity_id] = _custom_entities(hass, entry)

    await _set_value(hass, controller, entry, "th00_setpoint", raw)

    assert hass.states.get(entity_id).state == state


async def test_binary_sensor_template_error_logged_once(
    hass: HomeAssistant,
    controller: FakeController,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Test a failing template is logged once, not with every poll."""
    entry = init_integration
    await _add_binary_sensor(
        hass,
        entry,
        {"tag": "th00_setpoint", "value_template": "{{ value | int > 100 }}"},
    )
    caplog.clear()

    for _ in range(3):
        await _set_value(hass, controller, entry, "th00_setpoint", "abc")

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "binary_sensor." in warnings[0].getMessage()


@pytest.mark.parametrize("step", ["add", "edit"])
async def test_options_flow_binary_sensor_invalid_template(
    hass: HomeAssistant, init_integration: MockConfigEntry, step: str
) -> None:
    """Test a template that can't be parsed is refused by the form."""
    entry = init_integration
    if step == "add":
        result = await _add_entity_step(hass, entry, "binary_sensor")
        user_input = {"tag": "th00_outputsdf"}
    else:
        await _add_binary_sensor(hass, entry, {"tag": "th00_outputsdf"})
        result = await _options_step(hass, entry, "select_edit_entity")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {"index": "binary_sensor:0"}
        )
        user_input = {}

    with pytest.raises(InvalidData) as err:
        await hass.config_entries.options.async_configure(
            result["flow_id"], {**user_input, "value_template": "{{ value > }}"}
        )

    assert "value_template" in err.value.schema_errors


async def test_options_flow_edit_binary_sensor(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test editing a binary sensor keeps its entity, drops a cleared class."""
    entry = init_integration
    await _add_binary_sensor(
        hass,
        entry,
        {"tag": "th00_outputsdf", "name": "Window", "device_class": "window"},
    )
    [entity_id] = _custom_entities(hass, entry)
    unique_id = entry.options["binary_sensor"][0]["unique_id"]

    result = await _options_step(hass, entry, "select_edit_entity")
    assert result["data_schema"].schema["index"].container == {
        "binary_sensor:0": "Window (Binary sensor)"
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "binary_sensor:0"}
    )
    assert result["step_id"] == "edit_binary_sensor"
    assert result["preview"] == DOMAIN
    assert "tag" not in result["data_schema"].schema
    assert _suggested_values(result)["device_class"] == "window"
    assert _suggested_values(result)["value_template"] == DEFAULT_TEMPLATE

    inverted = "{{ value | float(0) == 0 }}"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"name": "Alarm", "value_template": inverted}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await _reload_data(hass, entry)

    assert entry.options["binary_sensor"] == [
        {
            "tag": "th00_outputsdf",
            "name": "Alarm",
            "value_template": inverted,
            "unique_id": unique_id,
        }
    ]
    assert _custom_entities(hass, entry) == [entity_id]
    state = hass.states.get(entity_id)
    assert state.state == "on"
    assert "device_class" not in state.attributes


async def test_options_flow_edit_binary_sensor_without_name(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a binary sensor edited without a name is named after its tag."""
    entry = init_integration
    await _add_binary_sensor(hass, entry, {"tag": "th00_outputsdf", "name": "Window"})

    result = await _options_step(hass, entry, "select_edit_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "binary_sensor:0"}
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["binary_sensor"][0]["name"] == "th00_outputsdf"


async def test_options_flow_remove_binary_sensor(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Test a removed custom binary sensor is removed from states and registry."""
    entry = init_integration
    await _add_binary_sensor(hass, entry, {"tag": "th00_outputsdf"})
    [entity_id] = _custom_entities(hass, entry)

    await _remove_entities(hass, entry, "binary_sensor:0")

    assert entry.options["binary_sensor"] == []
    assert hass.states.get(entity_id) is None
    assert er.async_get(hass).async_get(entity_id) is None


async def _start_preview(hass_ws_client, flow_id: str, user_input: dict):
    client = await hass_ws_client()
    await client.send_json_auto_id(
        {
            "type": "hiq/start_preview",
            "flow_id": flow_id,
            "flow_type": "options_flow",
            "user_input": user_input,
        }
    )
    return client, await client.receive_json()


async def test_binary_sensor_preview(
    hass: HomeAssistant,
    hass_ws_client,
    controller: FakeController,
    init_integration: MockConfigEntry,
) -> None:
    """Test the preview shows the template result and follows the variable."""
    entry = init_integration
    result = await _add_entity_step(hass, entry, "binary_sensor")

    client, msg = await _start_preview(
        hass_ws_client,
        result["flow_id"],
        {
            "tag": "th00_setpoint",
            "name": "High",
            "device_class": "heat",
            "value_template": "{{ value | int(0) > 200 }}",
        },
    )
    assert msg["success"]
    assert (await client.receive_json())["event"] == {
        "domain": "binary_sensor",
        "state": "on",
        "attributes": {
            "device_class": "heat",
            "friendly_name": "High (th00_setpoint = 220)",
        },
    }

    await _set_value(hass, controller, entry, "th00_setpoint", "150")
    # the refresh started by the preview may come first
    for _ in range(3):
        event = (await client.receive_json())["event"]
        if event["state"] == "off":
            break
    assert event["attributes"]["friendly_name"] == "High (th00_setpoint = 150)"


async def test_binary_sensor_preview_edit(
    hass: HomeAssistant,
    hass_ws_client,
    init_integration: MockConfigEntry,
) -> None:
    """Test the preview of an edited binary sensor reads its variable."""
    entry = init_integration
    await _add_binary_sensor(hass, entry, {"tag": "th00_setpoint", "name": "Set"})
    result = await _options_step(hass, entry, "select_edit_entity")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"index": "binary_sensor:0"}
    )

    client, msg = await _start_preview(
        hass_ws_client,
        result["flow_id"],
        {"name": "Set", "value_template": "{{ value | int(0) == 220 }}"},
    )

    assert msg["success"]
    event = (await client.receive_json())["event"]
    assert event["state"] == "on"
    assert event["attributes"]["friendly_name"] == "Set (th00_setpoint = 220)"


@pytest.mark.parametrize(
    ("value_template", "error"),
    [("{{ value > }}", None), ("{{ value | int > 100 }}", "render")],
)
async def test_binary_sensor_preview_template_error(
    hass: HomeAssistant,
    hass_ws_client,
    controller: FakeController,
    init_integration: MockConfigEntry,
    value_template: str,
    error: str | None,
) -> None:
    """Test the preview shows a template error, like the template helper."""
    entry = init_integration
    await _set_value(hass, controller, entry, "th00_setpoint", "abc")
    result = await _add_entity_step(hass, entry, "binary_sensor")

    client, msg = await _start_preview(
        hass_ws_client,
        result["flow_id"],
        {"tag": "th00_setpoint", "value_template": value_template},
    )

    if error is None:
        # can't be parsed: the subscription fails with the message
        assert not msg["success"]
        assert msg["error"]["code"] == "invalid_template"
        return
    assert msg["success"]
    event = (await client.receive_json())["event"]
    assert "error" in event
    assert "state" not in event


async def test_binary_sensor_preview_no_variable(
    hass: HomeAssistant, hass_ws_client, init_integration: MockConfigEntry
) -> None:
    """Test the preview waits until a variable is chosen."""
    result = await _add_entity_step(hass, init_integration, "binary_sensor")

    _, msg = await _start_preview(hass_ws_client, result["flow_id"], {})

    assert msg["success"]


async def test_binary_sensor_preview_stops_polling(
    hass: HomeAssistant,
    hass_ws_client,
    init_integration: MockConfigEntry,
) -> None:
    """Test the variable of the preview is polled only while it is shown."""
    entry = init_integration
    coordinator = entry.runtime_data
    result = await _add_entity_step(hass, entry, "binary_sensor")
    var = "c1000.th00_max_time"
    users = coordinator._var_users.get(var, 0)

    client, msg = await _start_preview(
        hass_ws_client, result["flow_id"], {"tag": "th00_max_time"}
    )
    assert msg["success"]
    assert coordinator._var_users[var] == users + 1

    await client.send_json_auto_id(
        {"type": "unsubscribe_events", "subscription": msg["id"]}
    )
    await client.receive_json()
    while (msg := await client.receive_json())["type"] == "event":
        pass
    await hass.async_block_till_done()
    assert coordinator._var_users.get(var, 0) == users


@pytest.mark.parametrize(
    ("flow_type", "flow_id", "code"),
    [
        ("config_flow", None, "invalid_format"),
        ("options_flow", "not_a_flow", "flow_not_found"),
    ],
)
async def test_binary_sensor_preview_wrong_flow(
    hass: HomeAssistant,
    hass_ws_client,
    init_integration: MockConfigEntry,
    flow_type: str,
    flow_id: str | None,
    code: str,
) -> None:
    """Test a preview of a config flow or an unknown flow fails with an error."""
    result = await _add_entity_step(hass, init_integration, "binary_sensor")
    client = await hass_ws_client()

    await client.send_json_auto_id(
        {
            "type": "hiq/start_preview",
            "flow_id": flow_id or result["flow_id"],
            "flow_type": flow_type,
            "user_input": {"tag": "th00_setpoint"},
        }
    )
    msg = await client.receive_json()

    assert not msg["success"]
    assert msg["error"]["code"] == code


# an array of 3 elements next to the HIQ variables
ARRAY_TAGS = {"room_level[0]": "10", "room_level[1]": "0", "room_level[2]": "250"}


class TestArrayVariables:
    """Custom entities on an element of an array variable."""

    @pytest.fixture
    def controller(self, aioclient_mock: AiohttpClientMocker) -> FakeController:
        """Return a controller with an array variable."""
        fake = FakeController(HIQ_TAGS | ARRAY_TAGS)
        fake.register(aioclient_mock)
        return fake

    async def test_array_listed_with_range(
        self, hass: HomeAssistant, init_integration: MockConfigEntry
    ) -> None:
        """Test an array is listed once with its range, other variables as they are."""
        result = await _add_entity_step(hass, init_integration, "sensor")
        options = {
            option["value"]: option["label"]
            for option in result["data_schema"].schema["tag"].config["options"]
        }

        assert options["room_level"] == "room_level[0..2]"
        assert options["th00_max_time"] == "th00_max_time"
        assert not [value for value in options if "[" in value]

    @pytest.mark.parametrize(
        "platform", ["sensor", "binary_sensor", "select", "number"]
    )
    async def test_add_array_element(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        platform: str,
    ) -> None:
        """Test every custom entity can use an array element."""
        entry = init_integration
        user_input = {"tag": "room_level", "array_index": 2}
        if platform == "select":
            user_input["options"] = ["high=250", "low=10"]
        result = await _add_entity_step(hass, entry, platform)
        assert "array_index" in result["data_schema"].schema

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await _reload_data(hass, entry)

        [config] = entry.options[platform]
        assert config["tag"] == "room_level[2]"
        assert config["name"] == "room_level[2]"
        assert "array_index" not in config
        [entity_id] = _custom_entities(hass, entry)
        state = hass.states.get(entity_id)
        assert state.attributes["variable"] == "c1000.room_level[2]"
        assert (
            state.state
            == {
                "sensor": "250",
                "binary_sensor": "on",
                "select": "high",
                "number": "250",
            }[platform]
        )

    async def test_write_array_element(
        self,
        hass: HomeAssistant,
        controller: FakeController,
        init_integration: MockConfigEntry,
    ) -> None:
        """Test a number writes to its array element."""
        entry = init_integration
        result = await _add_entity_step(hass, entry, "number")
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {"tag": "room_level", "array_index": 1, "min": 0, "max": 255},
        )
        await _reload_data(hass, entry)
        [entity_id] = _custom_entities(hass, entry)

        await hass.services.async_call(
            "number", "set_value", {"entity_id": entity_id, "value": 42}, blocking=True
        )

        assert controller.written("c1000.room_level[1]") == ["42"]

    @pytest.mark.parametrize(
        ("user_input", "error"),
        [
            ({"tag": "room_level"}, "array_index_missing"),
            ({"tag": "room_level", "array_index": 3}, "array_index_range"),
            ({"tag": "room_level", "array_index": 1.5}, "array_index_range"),
            ({"tag": "th00_max_time", "array_index": 0}, "array_index_not_array"),
        ],
    )
    async def test_array_index_invalid(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        user_input: dict,
        error: str,
    ) -> None:
        """Test a missing or wrong array index shows an error and adds nothing."""
        result = await _add_entity_step(hass, init_integration, "sensor")

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], user_input
        )

        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": error}
        assert "sensor" not in init_integration.options

    @pytest.mark.parametrize(
        ("platform", "invalid", "valid"),
        [
            ("select", {"options": ["high"]}, {"options": ["high=250"]}),
            ("number", {"min": 10, "max": 5}, {"min": 0, "max": 255}),
        ],
    )
    async def test_array_element_after_other_error(
        self,
        hass: HomeAssistant,
        init_integration: MockConfigEntry,
        platform: str,
        invalid: dict,
        valid: dict,
    ) -> None:
        """Test another error keeps the input as entered, the retry works."""
        entry = init_integration
        user_input = {"tag": "room_level", "array_index": 2}
        result = await _add_entity_step(hass, entry, platform)

        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**user_input, **invalid}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"]
        # the form comes back as entered, not with room_level[2] and no index
        suggested = _suggested_values(result)
        assert suggested["tag"] == "room_level"
        assert suggested["array_index"] == 2
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**user_input, **valid}
        )

        assert result["type"] is FlowResultType.CREATE_ENTRY
        assert entry.options[platform][0]["tag"] == "room_level[2]"

    async def test_preview_array_element(
        self,
        hass: HomeAssistant,
        hass_ws_client,
        init_integration: MockConfigEntry,
    ) -> None:
        """Test the binary sensor preview reads the chosen array element."""
        result = await _add_entity_step(hass, init_integration, "binary_sensor")

        client, msg = await _start_preview(
            hass_ws_client,
            result["flow_id"],
            {"tag": "room_level", "array_index": 2},
        )

        assert msg["success"]
        # the element is polled from now on: unknown until the next poll
        event = (await client.receive_json())["event"]
        if event["state"] == "unknown":
            event = (await client.receive_json())["event"]
        assert event["state"] == "on"
        assert event["attributes"]["friendly_name"] == (
            "room_level[2] (room_level[2] = 250)"
        )


def test_custom_entities_only_in_options_flow() -> None:
    """Test the custom entity steps refuse a flow without a config entry."""
    handler = Mock(parent_handler=Mock(spec=[]))

    with pytest.raises(TypeError):
        _coordinator(handler)
