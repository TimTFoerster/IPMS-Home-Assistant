"""Asynchronous HTTP client for the ISYGLT IPMS API."""

from __future__ import annotations

import asyncio
from itertools import count
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import logging

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession


_LOGGER = logging.getLogger(__name__)

_POOL_VALUE_TYPES = ("BIT", "BYTE", "WORD")
_RELEASE_ATTEMPTS = 2


class IsygltApiError(Exception):
    """Base exception for IPMS API failures."""


class IsygltConnectionError(IsygltApiError):
    """IPMS is unreachable or failed to return valid pool data."""


class IsygltCommandError(IsygltApiError):
    """IPMS rejected or failed to process a command."""


def normalize_ipms_url(url: str) -> str:
    """Normalize a server URL to the IPMS API base path."""
    parsed = urlsplit(url.strip())
    if (
        parsed.scheme.lower() not in ("http", "https")
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("IPMS URL must be an HTTP(S) URL without query or fragment")

    path = parsed.path.rstrip("/") or "/ipms"
    return urlunsplit((parsed.scheme.lower(), parsed.netloc, path, "", ""))


class IsygltApiClient:
    """Client for batch pool reads and URL-encoded ajax commands."""

    def __init__(self, hass: HomeAssistant, base_url: str) -> None:
        self._session = async_get_clientsession(hass)
        self._base_url = normalize_ipms_url(base_url)
        self._command_ids = count(1)

    async def async_read_pool(
        self, markers: list[tuple[str, str]]
    ) -> dict[str, Any]:
        """Read a batch of BIT/BYTE/WORD markers from jsonpooldata."""
        request_data = []
        for marker, value_type in markers:
            if value_type not in _POOL_VALUE_TYPES:
                raise ValueError(f"Unsupported IPMS value type: {value_type}")
            request_data.append(
                {"masterMarker": marker, "valueType": value_type, "length": 1}
            )

        try:
            async with self._session.post(
                f"{self._base_url}/jsonpooldata",
                json={"reqDataSet": request_data},
                headers={"Content-Type": "application/json"},
                timeout=aiohttp.ClientTimeout(total=5.0),
            ) as response:
                response.raise_for_status()
                payload = await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise IsygltConnectionError(f"Unable to read IPMS pool: {err}") from err

        if not isinstance(payload, dict):
            raise IsygltConnectionError("IPMS returned an invalid jsonpooldata response")
        if payload.get("poolStatus") == "COMM_ERROR":
            raise IsygltConnectionError("IPMS returned COMM_ERROR while reading pool")
        data_items = payload.get("responseDataSet")
        if not isinstance(data_items, list):
            data_items = payload.get("dataItems")
        if not isinstance(data_items, list):
            raise IsygltConnectionError("IPMS returned an invalid jsonpooldata response")
        if not isinstance(payload.get("masterCycleSet", {}), dict):
            raise IsygltConnectionError("IPMS returned an invalid masterCycleSet")

        data: dict[str, Any] = {}
        for item in data_items:
            if not isinstance(item, dict):
                continue
            marker = item.get("masterMarker", item.get("m"))
            if isinstance(marker, str):
                data[marker] = item.get("value", item.get("v"))

        return {
            "data": data,
            "poolStatus": payload.get("poolStatus"),
            "masterCycleSet": payload.get("masterCycleSet", {}),
        }

    async def async_send_command(self, cmd: str, marker: str, value: int) -> None:
        """Send a single command using the mandatory proxy query and form body."""
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("IPMS command VALUE must be an integer")
        try:
            async with self._session.post(
                f"{self._base_url}/ajaxcmdproxy",
                params={"$MCRQC$": "1"},
                data={
                    "CMD": cmd,
                    "ID": str(next(self._command_ids)),
                    "MARKER": marker,
                    "VALUE": str(value),
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=aiohttp.ClientTimeout(total=5.0),
            ) as response:
                response.raise_for_status()
                proxy_response = response.headers.get("$PROXY_RESPONSE$")
                body = await response.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise IsygltCommandError(f"Unable to send IPMS command: {err}") from err

        if proxy_response != "OK" or "COMM_ERROR" in body:
            raise IsygltCommandError(
                f"IPMS command failed (proxy response: {proxy_response!r})"
            )

    async def async_pulse_bit(self, marker: str, pulse_ms: int) -> None:
        """Set a bit, wait for the requested duration, then clear it.

        The bit is always released, even when setting it failed (the master
        may still have received the command) or the caller was cancelled.
        """
        try:
            await self.async_send_command("SET_BIT_SWITCH", marker, 1)
            await asyncio.sleep(pulse_ms / 1000)
        except BaseException:
            try:
                await self._async_release_bit(marker)
            except IsygltApiError as err:
                _LOGGER.error(
                    "IPMS marker %s may still be set after a failed pulse: %s",
                    marker,
                    err,
                )
            raise
        await self._async_release_bit(marker)

    async def _async_release_bit(self, marker: str) -> None:
        """Clear a pulsed bit; finish even if the caller is cancelled again."""
        release = asyncio.ensure_future(self._async_clear_with_retry(marker))
        release.add_done_callback(_log_orphaned_release_error)
        await asyncio.shield(release)

    async def _async_clear_with_retry(self, marker: str) -> None:
        """Clear a bit, retrying once because a stuck bit acts as a held key."""
        for attempt in range(1, _RELEASE_ATTEMPTS + 1):
            try:
                await self.async_send_command("CLR_BIT_SWITCH", marker, 1)
            except IsygltApiError as err:
                if attempt == _RELEASE_ATTEMPTS:
                    raise IsygltCommandError(
                        f"Unable to clear pulsed marker {marker}; it may still "
                        f"be set: {err}"
                    ) from err
            else:
                return


def _log_orphaned_release_error(task: asyncio.Future[None]) -> None:
    """Log a release failure whose caller was cancelled before it finished."""
    if task.cancelled():
        return
    err = task.exception()
    if err is not None:
        _LOGGER.error("%s", err)
