"""Asynchronous HTTP client for the ISYGLT IPMS API."""

from __future__ import annotations

import asyncio
import logging
from itertools import count
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession


_LOGGER = logging.getLogger(__name__)

_RELEASE_ATTEMPTS = 2

POOL_VALUE_TYPES = ("BIT", "BYTE", "WORD")
POOL_ITEM_ERROR = "ERROR"


def bit_command(marker: str, value: bool) -> tuple[str, int]:
    """Return CMD and VALUE that set or clear one bit marker.

    Physical masters take the bit from the marker suffix and ignore VALUE.
    Virtual masters (IPV) ignore CMD and store ``VALUE & mask``, so VALUE
    must carry the bit itself: its mask to set it (``NE16.3`` -> 4), 0 to
    clear it.
    """
    if not value:
        return "CLR_BIT_SWITCH", 0
    _, _, bit = marker.rpartition(".")
    mask = 1 << (int(bit) - 1) if bit.isdigit() and 1 <= int(bit) <= 8 else 1
    return "SET_BIT_SWITCH", mask


def master_cycle_key(alias: str) -> str:
    """Return the masterCycleSet key of an alias (IPM1 -> IPM001, IPV2 -> IPV002)."""
    prefix, number = alias[:3], alias[3:]
    if prefix in ("IPM", "IPV") and number.isdigit() and len(number) < 3:
        return f"{prefix}{int(number):03d}"
    return alias


def is_virtual_master(alias: str) -> bool:
    """Return whether an alias addresses a virtual master (IPV...)."""
    return alias.startswith("IPV")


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
        """Read a batch of BIT/BYTE/WORD markers from jsonpooldata.

        Server behaviour (AjaxJsonPoolRequester in ipms_fat.jar):

        * ``poolStatus`` is ``OK`` when at least one marker could be read.
          When none could be read (unknown or offline master) it is
          ``NO_LABELSET_DATA`` with an empty ``dataItems`` list and no
          ``masterCycleSet`` (``null``).
        * A single unreadable marker comes back as ``{"m": ..., "v": "ERROR"}``.
        * Bit markers (``NE16.3``) return the masked byte (``0`` or ``4``),
          not ``0``/``1``.
        * ``WORD`` reads two bytes big-endian (``Mn`` high, ``Mn+1`` low).
        """
        request_data = []
        for marker, value_type in markers:
            if value_type not in POOL_VALUE_TYPES:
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
        data_items = payload.get("responseDataSet")
        if not isinstance(data_items, list):
            data_items = payload.get("dataItems")
        if data_items is None:
            data_items = []
        if not isinstance(data_items, list):
            raise IsygltConnectionError("IPMS returned an invalid jsonpooldata response")
        cycle_set = payload.get("masterCycleSet")
        if cycle_set is None:
            cycle_set = {}
        if not isinstance(cycle_set, dict):
            raise IsygltConnectionError("IPMS returned an invalid masterCycleSet")

        data: dict[str, Any] = {}
        for item in data_items:
            if not isinstance(item, dict):
                continue
            marker = item.get("masterMarker", item.get("m"))
            value = item.get("value", item.get("v"))
            if isinstance(marker, str) and value != POOL_ITEM_ERROR:
                data[marker] = value

        return {
            "data": data,
            "poolStatus": payload.get("poolStatus"),
            "masterCycleSet": cycle_set,
        }

    async def async_send_command(self, cmd: str, marker: str, value: int) -> None:
        """Send a single command using the mandatory proxy query and form body.

        Server behaviour (AjaxCommandRouter in ipms_fat.jar):

        * Without ``$MCRQC$`` or with a missing parameter the servlet answers
          HTTP 200 without any header; an unparsable VALUE gives HTTP 400.
        * ``$PROXY_RESPONSE$: OK`` only says the telegram left the server.
          Whether the master accepted it is the first field of
          ``$MASTER_RESPONSE$`` (``1`` = OK). For virtual masters (IPV) a
          rejected command still has ``$PROXY_RESPONSE$: OK`` but
          ``$MASTER_RESPONSE$: MASTER_PROTOCOLL_ERROR``.
        """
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
                master_response = response.headers.get("$MASTER_RESPONSE$")
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise IsygltCommandError(f"Unable to send IPMS command: {err}") from err

        if proxy_response != "OK":
            raise IsygltCommandError(
                f"IPMS command failed (proxy response: {proxy_response!r})"
            )
        if master_response is not None and master_response.split(",", 1)[0] != "1":
            raise IsygltCommandError(
                f"IPMS master rejected command (master response: {master_response!r})"
            )

    async def async_write_bit(self, marker: str, value: bool) -> None:
        """Set or clear one bit marker."""
        cmd, command_value = bit_command(marker, value)
        await self.async_send_command(cmd, marker, command_value)

    async def async_pulse_bit(self, marker: str, pulse_ms: int) -> None:
        """Set a bit, wait for the requested duration, then clear it.

        The bit is always released, even when setting it failed (the master
        may still have received the command) or the caller was cancelled.
        """
        try:
            await self.async_write_bit(marker, True)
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
                await self.async_write_bit(marker, False)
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
