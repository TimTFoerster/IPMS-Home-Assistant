"""Tests for ISYGLT climate modes and setpoint handling."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from homeassistant.components.climate.const import HVACMode

from custom_components.isyglt_ipms.climate import IsygltClimate
from custom_components.isyglt_ipms.coordinator import IsygltDataUpdateCoordinator


class FakeCoordinator:
    """Capture writes and expose in-memory marker values."""

    def __init__(self, data: dict[str, str]) -> None:
        self.data = data
        self.master = {"alias": "IPM1", "ipms_url": "http://localhost:8080/ipms"}
        self.manifest = {"locations": []}
        self.last_update_success = True
        self.master_online = True
        self.commands: list[tuple[str, str, int | bool]] = []
        self.optimistic_writes: list[tuple[str, int]] = []

    def async_add_listener(self, _callback: Any, _context: Any = None) -> Any:
        return lambda: None

    def get_bit(self, marker: str) -> bool | None:
        value = self.data.get(marker)
        return int(value) != 0 if value is not None else None

    def get_byte(self, marker: str) -> int | None:
        value = self.data.get(marker)
        return int(value) if value is not None else None

    async def async_write_bit(
        self,
        marker: str,
        value: bool,
        *,
        optimistic_marker: str | None = None,
    ) -> None:
        self.commands.append(("bit", marker, value))
        target_marker = optimistic_marker or marker
        self.data[target_marker] = str(int(value))
        self.optimistic_writes.append((target_marker, int(value)))

    async def async_write_byte(
        self,
        marker: str,
        value: int,
        *,
        optimistic_marker: str | None = None,
    ) -> None:
        self.commands.append(("byte", marker, value))
        target_marker = optimistic_marker or marker
        self.data[target_marker] = str(value)
        self.optimistic_writes.append((target_marker, value))


def _climate(coordinator: FakeCoordinator, **config: Any) -> IsygltClimate:
    return IsygltClimate(
        coordinator,
        {
            "id": "thermostat",
            "name": "Thermostat",
            "current_temp_marker": "IPM1:M90",
            "target_temp_marker": "IPM1:M91",
            **config,
        },
        {},
    )


@pytest.mark.parametrize(
    ("raw_mode", "expected_mode"),
    [(None, None), ("1", HVACMode.AUTO), ("0", HVACMode.HEAT)],
)
def test_hvac_mode_reflects_auto_marker(
    raw_mode: str | None, expected_mode: HVACMode | None
) -> None:
    data = {} if raw_mode is None else {"IPM1:auto": raw_mode}
    climate = _climate(FakeCoordinator(data), auto_mode_marker="IPM1:auto")

    assert climate.hvac_modes == [HVACMode.AUTO, HVACMode.HEAT]
    assert climate.hvac_mode == expected_mode


def test_climate_without_auto_marker_only_supports_heat() -> None:
    climate = _climate(FakeCoordinator({}))

    assert climate.hvac_modes == [HVACMode.HEAT]
    assert climate.hvac_mode == HVACMode.HEAT


@pytest.mark.parametrize(
    ("mode", "expected_value"),
    [(HVACMode.AUTO, True), (HVACMode.HEAT, False)],
)
def test_set_hvac_mode_writes_auto_marker(
    mode: HVACMode, expected_value: bool
) -> None:
    async def run() -> None:
        coordinator = FakeCoordinator({"IPM1:auto": "0"})
        climate = _climate(coordinator, auto_mode_marker="IPM1:auto")

        await climate.async_set_hvac_mode(mode)

        assert coordinator.commands == [("bit", "IPM1:auto", expected_value)]
        assert climate.hvac_mode == mode

    asyncio.run(run())


def test_temperature_write_disables_active_auto_mode() -> None:
    async def run() -> None:
        coordinator = FakeCoordinator({"IPM1:auto": "1", "IPM1:M91": "20"})
        climate = _climate(
            coordinator,
            auto_mode_marker="IPM1:auto",
            temperature_scale=0.5,
        )

        await climate.async_set_temperature(temperature=22.5)

        assert coordinator.commands == [
            ("byte", "IPM1:M91", 45),
            ("bit", "IPM1:auto", False),
        ]
        assert coordinator.optimistic_writes == [
            ("IPM1:M91", 45),
            ("IPM1:auto", 0),
        ]
        assert climate.hvac_mode == HVACMode.HEAT
        assert climate.target_temperature == 22.5

    asyncio.run(run())


def test_temperature_write_does_not_change_manual_mode() -> None:
    async def run() -> None:
        coordinator = FakeCoordinator({"IPM1:auto": "0"})
        climate = _climate(coordinator, auto_mode_marker="IPM1:auto")

        await climate.async_set_temperature(temperature=24)

        assert coordinator.commands == [("byte", "IPM1:M91", 24)]

    asyncio.run(run())


def test_coordinator_collects_auto_mode_marker_as_bit() -> None:
    markers = IsygltDataUpdateCoordinator._collect_markers(
        [
            {
                "platform": "climate",
                "current_temp_marker": "IPM1:M90",
                "target_temp_marker": "IPM1:M91",
                "auto_mode_marker": "IPM1:auto",
            }
        ]
    )

    assert dict(markers) == {
        "IPM1:M90": "BYTE",
        "IPM1:M91": "BYTE",
        "IPM1:auto": "BIT",
    }


def test_coordinator_no_longer_polls_obsolete_climate_override_markers() -> None:
    markers = IsygltDataUpdateCoordinator._collect_markers(
        [
            {
                "platform": "climate",
                "current_temp_marker": "IPM1:M90",
                "target_temp_marker": "IPM1:M91",
                "day_mode_marker": "IPM1:day",
                "away_mode_marker": "IPM1:away",
                "target_temp_markers": {"day": "IPM1:SM103"},
            }
        ]
    )

    assert dict(markers) == {"IPM1:M90": "BYTE", "IPM1:M91": "BYTE"}
