"""Tests for manifest-configured entity device groups."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.exceptions import ConfigEntryError

from custom_components.isyglt_ipms.binary_sensor import IsygltBinarySensor
from custom_components.isyglt_ipms.const import DOMAIN
from custom_components.isyglt_ipms.entity import IsygltEntity
from custom_components.isyglt_ipms.manifest_loader import _validate_manifest


class FakeDeviceRegistry:
    """Capture parent master device registration."""

    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def async_get_or_create(self, **kwargs: Any) -> None:
        self.created.append(kwargs)


class FakeCoordinator:
    """Provide the coordinator data used while initializing an entity."""

    master = {
        "alias": "IPM1",
        "ipms_url": "http://localhost:8080/ipms",
    }

    def __init__(
        self, manifest: dict[str, Any], device_registry: FakeDeviceRegistry
    ) -> None:
        self.manifest = manifest
        self.config_entry = SimpleNamespace(entry_id="entry")
        self.hass = object()
        self._device_registry = device_registry

    def async_add_listener(self, _callback: Any, _context: Any = None) -> Any:
        return lambda: None


def _entity(
    monkeypatch: pytest.MonkeyPatch,
    entity_config: dict[str, Any],
    device_groups: list[dict[str, Any]] | None = None,
) -> tuple[IsygltBinarySensor, FakeDeviceRegistry]:
    import custom_components.isyglt_ipms.entity as entity_module

    registry = FakeDeviceRegistry()
    monkeypatch.setattr(entity_module.dr, "async_get", lambda _hass: registry)
    coordinator = FakeCoordinator(
        {"locations": [], "device_groups": device_groups or []}, registry
    )
    entity = IsygltBinarySensor(
        coordinator,
        {
            "id": "eg_wz_fenster_problem",
            "name": "Window problem",
            "platform": "binary_sensor",
            "device_class": "problem",
            "mode": "bit",
            "state_marker": "IPM1:M1.1",
            **entity_config,
        },
        {},
    )
    return entity, registry


def test_device_group_matches_platform_device_class_and_id_conditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity, registry = _entity(
        monkeypatch,
        {},
        [
            {
                "name": "Bedroom sensors",
                "platform": ["binary_sensor", "sensor"],
                "device_class": "problem",
                "mode": ["bit", "byte"],
                "id_prefix": "eg_wz_",
                "id_contains": "fenster",
            }
        ],
    )

    master_identifier = (
        DOMAIN,
        "http://localhost:8080/ipms|IPM1|master",
    )
    expected_device_identifier = (
        DOMAIN,
        "http://localhost:8080/ipms|IPM1|master|Bedroom sensors",
    )
    assert entity._device_identifier == expected_device_identifier
    assert entity._attr_device_info["name"] == "Bedroom sensors"
    assert entity._attr_device_info["via_device"] == master_identifier
    assert registry.created == [
        {
            "config_entry_id": "entry",
            "identifiers": {master_identifier},
            "name": "ISYGLT IPM1",
            "manufacturer": "ISYGLT",
            "model": "IPMS",
        }
    ]


def test_first_matching_device_group_rule_wins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity, _registry = _entity(
        monkeypatch,
        {},
        [
            {"name": "First group", "platform": "binary_sensor"},
            {"name": "Second group", "id_contains": "fenster"},
        ],
    )

    assert entity._attr_device_info["name"] == "First group"


def test_entity_device_group_overrides_manifest_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity, _registry = _entity(
        monkeypatch,
        {"device_group": "Explicit group"},
        [{"name": "Rule group", "platform": "binary_sensor"}],
    )

    assert entity._attr_device_info["name"] == "Explicit group"


def test_entity_without_matching_group_keeps_location_device_behavior(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entity, registry = _entity(
        monkeypatch,
        {"location_id": "living_room"},
        [],
    )

    assert entity._device_identifier == (
        DOMAIN,
        "http://localhost:8080/ipms|IPM1|living_room",
    )
    assert entity._attr_device_info["name"] == "ISYGLT IPM1"
    assert "via_device" not in entity._attr_device_info
    assert registry.created == []


@pytest.mark.parametrize(
    ("device_groups", "entity_group"),
    [
        ("not-a-list", None),
        ([{"platform": "light"}], None),
        ([{"name": "Lights", "mode": ["byte", 1]}], None),
        ([{"name": "Lights", "id_prefix": 1}], None),
        ([], ""),
    ],
)
def test_manifest_validates_device_group_shapes(
    device_groups: Any, entity_group: str | None
) -> None:
    entity: dict[str, Any] = {
        "id": "light_one",
        "platform": "light",
        "mode": "bit",
        "state_marker": "IPM1:M1.1",
    }
    if entity_group is not None:
        entity["device_group"] = entity_group
    manifest = {
        "schema_version": 1,
        "master": {},
        "entities": [entity],
        "device_groups": device_groups,
    }

    with pytest.raises(ConfigEntryError):
        _validate_manifest(manifest)


def test_manifest_accepts_optional_device_group_fields() -> None:
    _validate_manifest(
        {
            "schema_version": 1,
            "master": {},
            "entities": [
                {
                    "id": "light_one",
                    "platform": "light",
                    "mode": "bit",
                    "state_marker": "IPM1:M1.1",
                    "device_group": "Lights",
                }
            ],
            "device_groups": [
                {
                    "name": "Lights",
                    "platform": ["light", "switch"],
                    "device_class": "outlet",
                    "mode": ["bit", "dimmer"],
                    "id_prefix": "light_",
                    "id_contains": "one",
                }
            ],
        }
    )
