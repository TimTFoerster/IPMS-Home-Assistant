"""Tests for configurable ISYGLT number entities."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from homeassistant.components.number import NumberMode
from homeassistant.const import EntityCategory

from custom_components.isyglt_ipms.climate import IsygltClimate
from custom_components.isyglt_ipms.manifest_loader import (
    _load_manifest,
    _validate_manifest,
)
from custom_components.isyglt_ipms.number import IsygltNumber

ROOT = Path(__file__).parents[1]


class FakeCoordinator:
    """Provide marker values and capture number writes."""

    def __init__(self, data: dict[str, str]) -> None:
        self.data = data
        self.master = {"alias": "IPM1", "ipms_url": "http://localhost:8080/ipms"}
        self.manifest = {"locations": []}
        self.last_update_success = True
        self.master_online = True
        self.commands: list[tuple[str, str, int]] = []

    def async_add_listener(self, _callback: Any, _context: Any = None) -> Any:
        return lambda: None

    def get_byte(self, marker: str) -> int | None:
        value = self.data.get(marker)
        return int(value) if value is not None else None

    def get_int(self, marker: str) -> int | None:
        return self.get_byte(marker)

    async def async_write_byte(self, marker: str, value: int) -> None:
        self.commands.append(("byte", marker, value))
        self.data[marker] = str(value)

    async def async_write_word(self, marker: str, value: int) -> None:
        self.commands.append(("word", marker, value))
        self.data[marker] = str(value)


def _number(coordinator: FakeCoordinator, **config: Any) -> IsygltNumber:
    return IsygltNumber(
        coordinator,
        {"id": "default-temperature", "name": "Default temperature", **config},
        {},
    )


def test_number_config_defaults_and_byte_read_write() -> None:
    async def run() -> None:
        coordinator = FakeCoordinator({"IPM1:SM103": "21"})
        number = _number(coordinator, marker="IPM1:SM103")

        assert number.native_value == 21
        assert number.native_min_value == 0
        assert number.native_max_value == 255
        assert number.native_step == 1
        assert number.native_unit_of_measurement is None
        assert number.mode == NumberMode.BOX

        await number.async_set_native_value(24)
        assert coordinator.commands == [("byte", "IPM1:SM103", 24)]

    asyncio.run(run())


def test_number_accepts_slider_mode_unit_and_entity_category() -> None:
    number = _number(
        FakeCoordinator({"IPM1:SM104": "18"}),
        marker="IPM1:SM104",
        min_value=5,
        max_value=30,
        step=0.5,
        mode="slider",
        unit_of_measurement="°C",
        entity_category="config",
    )

    assert number.native_value == 18
    assert number.native_min_value == 5
    assert number.native_max_value == 30
    assert number.native_step == 0.5
    assert number.native_unit_of_measurement == "°C"
    assert number.mode == NumberMode.SLIDER
    assert number.entity_category == EntityCategory.CONFIG


def test_number_accepts_number_mode_alias_with_numeric_mode() -> None:
    number = _number(
        FakeCoordinator({"IPM1:SM104": "18"}),
        marker="IPM1:SM104",
        mode="byte",
        number_mode="slider",
    )

    assert number.mode == NumberMode.SLIDER


def test_manifest_accepts_box_or_slider_as_number_ui_mode() -> None:
    _validate_manifest(
        {
            "schema_version": 1,
            "master": {},
            "entities": [
                {
                    "id": "default-temperature",
                    "platform": "number",
                    "mode": "slider",
                    "marker": "IPM1:SM103",
                }
            ],
        }
    )


def test_example_manifest_defines_heating_defaults_as_config_numbers() -> None:
    manifest = _load_manifest(ROOT / "examples/anlage.example.yaml")
    _validate_manifest(manifest)
    heating_defaults = {
        entity["marker"]: entity
        for entity in manifest["entities"]
        if entity["id"].startswith("eg_wz_heizung_")
        and entity["platform"] == "number"
    }

    assert set(heating_defaults) == {
        "IPM1:SM101",
        "IPM1:SM102",
        "IPM1:SM103",
        "IPM1:SM104",
    }
    assert all(
        entity["entity_category"] == "config"
        and entity["unit_of_measurement"] == "°C"
        for entity in heating_defaults.values()
    )


def test_entity_category_is_applied_by_shared_entity_base() -> None:
    number = _number(
        FakeCoordinator({}),
        marker="IPM1:SM101",
        entity_category="diagnostic",
    )

    assert number.entity_category == EntityCategory.DIAGNOSTIC


def test_heating_config_numbers_share_device_with_climate_entity() -> None:
    coordinator = FakeCoordinator({})
    climate = IsygltClimate(
        coordinator,
        {
            "id": "living-room-climate",
            "name": "Heating",
            "location_id": "living_room",
            "current_temp_marker": "IPM1:M90",
            "target_temp_marker": "IPM1:M91",
        },
        {},
    )
    setpoint = _number(
        coordinator,
        id="living-room-day-setpoint",
        name="Day setpoint",
        location_id="living_room",
        marker="IPM1:SM103",
        entity_category="config",
    )

    assert setpoint._device_identifier == climate._device_identifier
    assert setpoint.entity_category == EntityCategory.CONFIG
