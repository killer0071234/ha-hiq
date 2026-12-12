"""Tests for the entity descriptions of HIQ-Home."""

from __future__ import annotations

import dataclasses

import pytest

from custom_components.hiq.binary_sensor import HiqBinarySensorEntityDescription
from custom_components.hiq.button import HiqButtonEntityDescription
from custom_components.hiq.cover import HiqCoverEntityDescription
from custom_components.hiq.light import HiqLightEntityDescription
from custom_components.hiq.number import HiqNumberEntityDescription
from custom_components.hiq.select import HiqSelectEntityDescription
from custom_components.hiq.sensor import HiqSensorEntityDescription
from custom_components.hiq.switch import HiqSwitchEntityDescription

DESCRIPTIONS = [
    HiqBinarySensorEntityDescription,
    HiqButtonEntityDescription,
    HiqCoverEntityDescription,
    HiqLightEntityDescription,
    HiqNumberEntityDescription,
    HiqSelectEntityDescription,
    HiqSensorEntityDescription,
    HiqSwitchEntityDescription,
]


@pytest.mark.parametrize("description", DESCRIPTIONS)
def test_translation_key_from_key(description: type) -> None:
    """Test the translation key defaults to the key without the controller."""
    entity = description(key="c1000.lc00_qx00")

    assert entity.translation_key == "lc00_qx00"
    assert entity.has_entity_name is True


@pytest.mark.parametrize("description", DESCRIPTIONS)
def test_translation_key_given(description: type) -> None:
    """Test a given translation key is kept."""
    entity = description(key="c1000.lc00_qx00", translation_key="output")

    assert entity.translation_key == "output"


@pytest.mark.parametrize("description", DESCRIPTIONS)
def test_frozen(description: type) -> None:
    """Test the descriptions can't be changed, like those of Home Assistant."""
    entity = description(key="c1000.lc00_qx00")

    with pytest.raises(dataclasses.FrozenInstanceError):
        entity.translation_key = "other"
