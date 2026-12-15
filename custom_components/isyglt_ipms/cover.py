"""Cover platform for ISYGLT IPMS."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DEFAULT_PULSE_MS
from .entity import IsygltEntity, manifest_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the manifest's cover entities."""
    async_add_entities(manifest_entities(hass, entry, "cover", IsygltCover))


class IsygltCover(IsygltEntity, CoverEntity):
    """An IPMS momentary-command cover driven by a PD ``ROLLO`` block.

    ``impulse_time_ms`` mirrors the ROLLO parameter "Zeit der
    Impulsfunktion": a key held shorter than this only jogs the motor (slat
    adjustment), a longer press latches it. Without it the PD is expected to
    use ``0s`` and every pulse latches.
    """

    def __init__(self, coordinator: Any, config: dict[str, Any], areas: dict[str, str]) -> None:
        super().__init__(coordinator, config, areas)
        device_class = config.get("device_class")
        self._attr_device_class = (
            CoverDeviceClass(device_class) if device_class is not None else None
        )
        self._attr_is_closed = None
        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE | CoverEntityFeature.STOP
        if config.get("tilt_step_ms") is not None:
            features |= CoverEntityFeature.OPEN_TILT | CoverEntityFeature.CLOSE_TILT
        self._attr_supported_features = features
        self._last_direction: str | None = None
        self._tilt_lock = asyncio.Lock()

    @property
    def is_opening(self) -> bool | None:
        """Return the configured moving-up marker."""
        marker = self.entity_config.get("moving_up_marker")
        return self.coordinator.get_bit(marker) if marker else None

    @property
    def is_closing(self) -> bool | None:
        """Return the configured moving-down marker."""
        marker = self.entity_config.get("moving_down_marker")
        return self.coordinator.get_bit(marker) if marker else None

    @property
    def _pulse_ms(self) -> int:
        return self.coordinator.master.get("pulse_ms", DEFAULT_PULSE_MS)

    @property
    def _move_ms(self) -> int:
        """Return how long to hold a key so that ROLLO latches the motor."""
        impulse_time_ms = self.entity_config.get("impulse_time_ms")
        if impulse_time_ms is None:
            return self._pulse_ms
        return int(impulse_time_ms) + self._pulse_ms

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Press the up key long enough to latch the motor."""
        self._last_direction = "up"
        await self.coordinator.async_pulse(self.entity_config["up_marker"], self._move_ms)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Press the down key long enough to latch the motor."""
        self._last_direction = "down"
        await self.coordinator.async_pulse(
            self.entity_config["down_marker"], self._move_ms
        )

    async def async_stop_cover(self, **kwargs: Any) -> None:
        """Stop the cover with its stop key or the running direction's key.

        With a ``stop_marker`` (the STOP key of a PD ``ROLLO_AZS``) the stop
        key is pulsed. Otherwise the key of the running direction is pulsed
        again. Pulsing the wrong key would reverse or start the cover, so the
        stop is refused when neither the moving markers nor the last command
        identify the running direction.
        """
        stop_marker = self.entity_config.get("stop_marker")
        if stop_marker:
            await self.coordinator.async_pulse(stop_marker, self._pulse_ms)
            return
        if self._moving_markers_report_idle():
            # The cover stands; a pulse in the last direction would start it.
            return
        direction = self._moving_direction() or self._last_direction
        if direction is None:
            raise HomeAssistantError(
                f"Cannot stop {self.entity_id or self.entity_config.get('id')}: "
                "the direction of travel is unknown"
            )
        if self.entity_config.get("impulse_time_ms") is not None:
            # PD help: the opposite key stops a latched ROLLO output and only
            # jogs its own direction while held (shorter than the impulse time).
            direction = "down" if direction == "up" else "up"
        await self.coordinator.async_pulse(
            self.entity_config[f"{direction}_marker"], self._pulse_ms
        )

    def _moving_direction(self) -> str | None:
        """Return the direction reported by the moving markers, if any."""
        if self.is_opening:
            return "up"
        if self.is_closing:
            return "down"
        return None

    def _moving_markers_report_idle(self) -> bool:
        """Return True when both moving markers exist and report no travel."""
        return self.is_opening is False and self.is_closing is False

    async def async_open_cover_tilt(self, **kwargs: Any) -> None:
        """Make one timed upward slat movement bounded by a stop impulse."""
        await self._async_tilt("up")

    async def async_close_cover_tilt(self, **kwargs: Any) -> None:
        """Make one timed downward slat movement bounded by a stop impulse."""
        await self._async_tilt("down")

    async def _async_tilt(self, direction: str) -> None:
        marker = self.entity_config[f"{direction}_marker"]
        step_ms = self.entity_config["tilt_step_ms"]
        async with self._tilt_lock:
            self._last_direction = direction
            if self.entity_config.get("impulse_time_ms") is not None:
                # Shorter than the impulse time: ROLLO only jogs the motor.
                await self.coordinator.async_pulse(marker, step_ms)
                return
            await self.coordinator.async_pulse(marker, self._pulse_ms)
            await asyncio.sleep(step_ms / 1000)
            await self.coordinator.async_pulse(
                self.entity_config.get("stop_marker") or marker, self._pulse_ms
            )
