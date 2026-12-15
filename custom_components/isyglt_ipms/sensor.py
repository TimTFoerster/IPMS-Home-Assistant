"""Sensor platform for ISYGLT IPMS."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .entity import IsygltEntity, manifest_entities
from .numeric import decode_numeric, scaled_value


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the manifest's sensor entities."""
    async_add_entities(manifest_entities(hass, entry, "sensor", IsygltSensor))


class IsygltSensor(IsygltEntity, SensorEntity):
    """A byte or word sensor (words are read as WORD: marker high, next low)."""

    def __init__(self, coordinator: Any, config: dict[str, Any], areas: dict[str, str]) -> None:
        super().__init__(coordinator, config, areas)
        self._mode = config.get("mode", "byte")
        self._scale = float(config.get("scale", 1.0))
        self._offset = float(config.get("offset", 0.0))
        self._attr_native_unit_of_measurement = config.get("unit_of_measurement")
        device_class = config.get("device_class")
        self._attr_device_class = (
            SensorDeviceClass(device_class) if device_class is not None else None
        )
        self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def native_value(self) -> float | int | None:
        """Return the decoded sensor value."""
        raw = self.coordinator.get_int(self.entity_config["state_marker"])
        decoded = decode_numeric(raw, self._mode)
        return scaled_value(decoded, self._scale, self._offset)
