"""Climate platform for ISYGLT IPMS."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    HVACAction,
    HVACMode,
    PRESET_COMFORT,
    PRESET_ECO,
    ClimateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .entity import IsygltEntity
from .numeric import decode_numeric, encode_numeric, scaled_value

DEFAULT_CLIMATE_MODE = "signed_byte"
DEFAULT_MIN_TEMP = 5.0
DEFAULT_MAX_TEMP = 35.0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up configured climate entities."""
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        IsygltClimate(data["coordinator"], config, data["areas"])
        for config in data["manifest"]["entities"]
        if config["platform"] == "climate"
    )


class IsygltClimate(IsygltEntity, ClimateEntity):
    """An IPMS room controller (RAUMREG) with measured and target temperature.

    Both temperatures are byte markers. ``mode`` selects unsigned (``byte``)
    or two's-complement (``signed_byte``, default) decoding so that negative
    temperatures and setpoints (e.g. cold rooms, frost protection) work in
    both directions. ``temperature_scale`` and ``temperature_offset`` map the
    raw value to °C: ``°C = raw * scale + offset``.
    """

    def __init__(self, coordinator: Any, config: dict[str, Any], areas: dict[str, str]) -> None:
        super().__init__(coordinator, config, areas)
        self._mode = config.get("mode", DEFAULT_CLIMATE_MODE)
        self._temperature_scale = float(config.get("temperature_scale", 1.0))
        self._temperature_offset = float(config.get("temperature_offset", 0.0))
        self._attr_temperature_unit = UnitOfTemperature.CELSIUS
        self._attr_min_temp = float(config.get("min_temp", DEFAULT_MIN_TEMP))
        self._attr_max_temp = float(config.get("max_temp", DEFAULT_MAX_TEMP))
        self._attr_target_temperature_step = float(
            config.get("temperature_step", self._temperature_scale)
        )
        self._hvac_mode = HVACMode(config.get("hvac_mode", HVACMode.HEAT))
        self._attr_hvac_modes = [self._hvac_mode]
        self._attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
        if config.get("comfort_marker"):
            self._attr_supported_features |= ClimateEntityFeature.PRESET_MODE
            self._attr_preset_modes = [PRESET_ECO, PRESET_COMFORT]

    def _read_temperature(self, marker: str) -> float | None:
        """Decode and scale a temperature byte marker."""
        decoded = decode_numeric(self.coordinator.get_int(marker), self._mode)
        return scaled_value(decoded, self._temperature_scale, self._temperature_offset)

    @property
    def current_temperature(self) -> float | None:
        """Return the measured room temperature."""
        return self._read_temperature(self.entity_config["current_temp_marker"])

    @property
    def target_temperature(self) -> float | None:
        """Return the effective target temperature."""
        return self._read_temperature(self.entity_config["target_temp_marker"])

    @property
    def hvac_action(self) -> HVACAction | None:
        """Report whether the valve/actuator output is active."""
        marker = self.entity_config.get("valve_marker")
        if marker is None:
            return None
        is_active = self.coordinator.get_bit(marker)
        if is_active is None:
            return None
        if not is_active:
            return HVACAction.IDLE
        return HVACAction.COOLING if self._hvac_mode == HVACMode.COOL else HVACAction.HEATING

    @property
    def preset_mode(self) -> str | None:
        """Return the comfort preset state when a comfort marker is configured."""
        marker = self.entity_config.get("comfort_marker")
        if marker is None:
            return None
        comfort = self.coordinator.get_bit(marker)
        if comfort is None:
            return None
        return PRESET_COMFORT if comfort else PRESET_ECO

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the configured operating mode; comfort is a separate preset."""
        return self._hvac_mode

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Accept only the single configured mode (the PD program owns on/off)."""
        if hvac_mode != self._hvac_mode:
            raise ServiceValidationError(
                f"{self.entity_id} only supports HVAC mode {self._hvac_mode}"
            )

    def _setpoint_write_marker(self) -> str:
        """Pick the marker the setpoint must be written to.

        Many PD programs copy preset setpoints (e.g. SM101..SM104) into the
        controller setpoint with TRFB on every cycle, so writing the effective
        setpoint directly would be overwritten immediately. The optional
        write markers target the preset source byte instead.
        """
        config = self.entity_config
        comfort_marker = config.get("comfort_target_temp_write_marker")
        if comfort_marker and self.preset_mode == PRESET_COMFORT:
            return comfort_marker
        return config.get("target_temp_write_marker") or config["target_temp_marker"]

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Write the target temperature as an (optionally signed) byte."""
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        temperature = float(temperature)
        if not self._attr_min_temp <= temperature <= self._attr_max_temp:
            raise ServiceValidationError(
                f"Target temperature {temperature} is outside "
                f"{self._attr_min_temp}..{self._attr_max_temp}"
            )
        try:
            raw = encode_numeric(
                temperature,
                self._mode,
                self._temperature_scale,
                self._temperature_offset,
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err
        await self.coordinator.async_write_byte(
            self._setpoint_write_marker(),
            raw,
            optimistic_marker=self.entity_config["target_temp_marker"],
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Enable or disable comfort using the configured comfort marker."""
        marker = self.entity_config.get("comfort_marker")
        if marker is not None:
            await self.coordinator.async_write_bit(
                marker,
                preset_mode == PRESET_COMFORT,
                optimistic_marker=marker,
            )
