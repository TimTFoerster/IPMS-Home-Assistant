"""Central batch-polling coordinator for an IPMS master."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from .api import (
    IsygltApiClient,
    IsygltApiError,
    bit_command,
    is_virtual_master,
    master_cycle_key,
)
from .const import DEFAULT_PULSE_MS, DEFAULT_SCAN_INTERVAL

_BIT_FIELDS = {
    "enable_marker",
    "fault_marker",
    "moving_up_marker",
    "moving_down_marker",
    "comfort_marker",
    "valve_marker",
}


def _numeric_pool_type(mode: str | None) -> str:
    """Return the jsonpooldata valueType for a byte or word numeric mode."""
    return "WORD" if mode in ("word", "signed_word") else "BYTE"


class IsygltDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll every entity's state markers in one IPMS request."""

    def __init__(
        self,
        hass: HomeAssistant,
        api: IsygltApiClient,
        manifest: dict[str, Any],
        master: dict[str, Any],
        config_entry: ConfigEntry | None = None,
    ) -> None:
        self.api = api
        self.manifest = manifest
        self.master = master
        self.markers = self._collect_markers(manifest.get("entities", []))
        self.master_online = False
        self._last_cycle: Any = None
        self._unchanged_cycles = 0
        alias = master.get("alias", "")
        self._cycle_key = master_cycle_key(alias)
        # A virtual master's cycle only advances on writes, so a constant
        # counter does not mean it is offline.
        self._watch_cycle = not is_virtual_master(alias)
        self._refresh_lock = asyncio.Lock()
        self._marker_command_locks: dict[str, asyncio.Lock] = {}
        self._optimistic_states: dict[str, tuple[int, float | None, int]] = {}
        self._optimistic_generations: dict[str, int] = {}
        self._optimistic_expiry_handles: dict[str, asyncio.TimerHandle] = {}
        self._optimistic_hold_seconds = max(
            float(master.get("scan_interval", DEFAULT_SCAN_INTERVAL)) * 2, 1.0
        )
        super().__init__(
            hass,
            logger=logging.getLogger(__name__),
            config_entry=config_entry,
            name=f"ISYGLT IPMS {master.get('alias', '')}",
            update_interval=timedelta(
                seconds=master.get("scan_interval", DEFAULT_SCAN_INTERVAL)
            ),
        )

    @staticmethod
    def _collect_markers(entities: list[dict[str, Any]]) -> list[tuple[str, str]]:
        """Collect and deduplicate only markers required to read entity state."""
        markers: dict[str, str] = {}
        for entity in entities:
            platform = entity.get("platform", "")
            mode = entity.get("mode")
            fields: dict[str, str] = {}
            if platform == "light":
                if mode == "bit":
                    fields["state_marker"] = "BIT"
                else:
                    fields.update(
                        {
                            field: "BYTE"
                            for field in (
                                "brightness_marker",
                                "color_temp_marker",
                                "red_marker",
                                "green_marker",
                                "blue_marker",
                                "white_marker",
                            )
                        }
                    )
            elif platform in ("switch", "binary_sensor"):
                fields["state_marker"] = "BIT"
            elif platform == "cover":
                fields.update(
                    {
                        "moving_up_marker": "BIT",
                        "moving_down_marker": "BIT",
                    }
                )
            elif platform == "number":
                fields["marker"] = _numeric_pool_type(mode)
            elif platform == "sensor":
                fields.update(
                    {
                        "state_marker": _numeric_pool_type(mode),
                        "high_marker": "BYTE",
                        "low_marker": "BYTE",
                    }
                )
            elif platform == "climate":
                fields.update(
                    {
                        "current_temp_marker": "BYTE",
                        "target_temp_marker": "BYTE",
                        "comfort_marker": "BIT",
                        "valve_marker": "BIT",
                        "day_marker": "BIT",
                    }
                )
            fields.update({field: "BIT" for field in _BIT_FIELDS})
            for field, value_type in fields.items():
                marker = entity.get(field)
                if marker is None:
                    continue
                if not isinstance(marker, str):
                    raise ConfigEntryError(
                        f"Entity {entity.get('id', '<unknown>')!r} field "
                        f"{field!r} must be a string marker"
                    )
                previous_type = markers.get(marker)
                if previous_type is not None and previous_type != value_type:
                    raise ConfigEntryError(
                        f"IPMS marker {marker!r} is configured as both "
                        f"{previous_type} and {value_type}"
                    )
                markers[marker] = value_type
        return list(markers.items())

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch all configured entity markers in one batch."""
        try:
            async with self._refresh_lock:
                result = await self.api.async_read_pool(self.markers)
        except IsygltApiError as err:
            self.master_online = False
            raise UpdateFailed(str(err)) from err

        cycle = (result.get("masterCycleSet") or {}).get(self._cycle_key)
        if result.get("poolStatus") != "OK" or cycle is None:
            # NO_LABELSET_DATA: IPMS answers but has no data for this master.
            self.master_online = False
        elif not self._watch_cycle:
            self.master_online = True
        else:
            if cycle == self._last_cycle:
                self._unchanged_cycles += 1
            else:
                self._unchanged_cycles = 0
            self._last_cycle = cycle
            self.master_online = self._unchanged_cycles < 4
        return result.get("data", {})

    def get_bit(self, marker: str) -> bool | None:
        """Return a polled bit value, or None when missing/unparseable."""
        value = self._get_marker_value(marker)
        if value is None:
            return None
        try:
            return int(value) != 0
        except (TypeError, ValueError):
            return None

    def get_byte(self, marker: str) -> int | None:
        """Return a polled byte value, or None when missing/unparseable."""
        value = self.get_int(marker)
        return value if value is not None and 0 <= value <= 255 else None

    def get_int(self, marker: str) -> int | None:
        """Return a polled integer value without imposing a byte range."""
        value = self._get_marker_value(marker)
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _get_marker_value(self, marker: str) -> Any:
        """Return the active optimistic value before falling back to pool data."""
        optimistic = self._optimistic_states.get(marker)
        if optimistic is not None and (
            optimistic[1] is None
            or asyncio.get_running_loop().time() < optimistic[1]
        ):
            return optimistic[0]
        return self.data.get(marker) if self.data else None

    def _set_optimistic_state(self, marker: str, value: int) -> int:
        """Publish a pending command immediately and return its generation."""
        generation = self._optimistic_generations.get(marker, 0) + 1
        self._optimistic_generations[marker] = generation
        self._optimistic_states[marker] = (value, None, generation)
        old_handle = self._optimistic_expiry_handles.pop(marker, None)
        if old_handle is not None:
            old_handle.cancel()
        self.async_update_listeners()
        return generation

    def _start_optimistic_hold(self, marker: str, generation: int) -> None:
        """Hold a successfully sent value over stale pool responses."""
        optimistic = self._optimistic_states.get(marker)
        if optimistic is None or optimistic[2] != generation:
            return
        loop = asyncio.get_running_loop()
        expires_at = loop.time() + self._optimistic_hold_seconds
        self._optimistic_states[marker] = (optimistic[0], expires_at, generation)
        old_handle = self._optimistic_expiry_handles.pop(marker, None)
        if old_handle is not None:
            old_handle.cancel()
        self._optimistic_expiry_handles[marker] = loop.call_later(
            self._optimistic_hold_seconds,
            self._expire_optimistic_state,
            marker,
            generation,
        )

    def _clear_optimistic_state(self, marker: str, generation: int) -> None:
        """Clear a failed command without removing a newer command's state."""
        optimistic = self._optimistic_states.get(marker)
        if optimistic is None or optimistic[2] != generation:
            return
        self._optimistic_states.pop(marker, None)
        handle = self._optimistic_expiry_handles.pop(marker, None)
        if handle is not None:
            handle.cancel()
        self.async_update_listeners()

    def _expire_optimistic_state(self, marker: str, generation: int) -> None:
        """Drop a held value and publish the latest polled state."""
        optimistic = self._optimistic_states.get(marker)
        if optimistic is None or optimistic[2] != generation:
            return
        self._optimistic_states.pop(marker, None)
        self._optimistic_expiry_handles.pop(marker, None)
        self.async_update_listeners()

    async def _async_write_marker(
        self,
        cmd: str,
        marker: str,
        value: int,
        *,
        optimistic_marker: str | None = None,
        optimistic_value: int | None = None,
    ) -> None:
        """Publish immediately, serialize writes, and hold successful values."""
        state_marker = optimistic_marker or marker
        state_value = value if optimistic_value is None else optimistic_value
        generation = self._set_optimistic_state(state_marker, state_value)
        lock = self._marker_command_locks.setdefault(marker, asyncio.Lock())
        async with lock:
            try:
                await self.api.async_send_command(cmd, marker, value)
            except IsygltApiError as err:
                self._clear_optimistic_state(state_marker, generation)
                raise HomeAssistantError(
                    f"Unable to write IPMS marker {marker}: {err}"
                ) from err
            self._start_optimistic_hold(state_marker, generation)
        await self.async_request_refresh()

    async def async_write_bit(
        self,
        marker: str,
        value: bool,
        *,
        optimistic_marker: str | None = None,
    ) -> None:
        """Write a bit, update its optimistic state, and refresh the pool."""
        cmd, command_value = bit_command(marker, value)
        await self._async_write_marker(
            cmd,
            marker,
            command_value,
            optimistic_marker=optimistic_marker,
            optimistic_value=int(value),
        )

    async def async_write_byte(
        self,
        marker: str,
        value: int,
        *,
        optimistic_marker: str | None = None,
    ) -> None:
        """Write a byte, update its optimistic state, and refresh the pool."""
        if not 0 <= value <= 255:
            raise ValueError("Byte value must be between 0 and 255")
        await self._async_write_marker(
            "WRITE_BYTE",
            marker,
            value,
            optimistic_marker=optimistic_marker,
        )

    async def async_write_word(self, marker: str, value: int) -> None:
        """Write a word and immediately refresh all polled state."""
        if not 0 <= value <= 65535:
            raise ValueError("Word value must be between 0 and 65535")
        await self._async_write_marker("WRITE_WORD", marker, value)

    async def async_pulse(self, marker: str, pulse_ms: int | None = None) -> None:
        """Pulse a bit and refresh state when the pulse has completed."""
        duration = self.master.get("pulse_ms", DEFAULT_PULSE_MS)
        if pulse_ms is not None:
            duration = pulse_ms
        lock = self._marker_command_locks.setdefault(marker, asyncio.Lock())
        async with lock:
            try:
                await self.api.async_pulse_bit(marker, duration)
            except IsygltApiError as err:
                raise HomeAssistantError(
                    f"Unable to pulse IPMS marker {marker}: {err}"
                ) from err
        await self.async_request_refresh()

    async def async_shutdown(self) -> None:
        """Cancel optimistic state timers and shut down the coordinator."""
        for handle in self._optimistic_expiry_handles.values():
            handle.cancel()
        self._optimistic_expiry_handles.clear()
        await super().async_shutdown()
