"""Stateful in-process mock of the IPMS HTTP API used by integration tests.

The mock follows the servlets of a real IPMS server (``ipms_fat.jar``,
``AjaxJsonPoolRequester`` and ``AjaxCommandRouter``):

* ``POST {api}/jsonpooldata`` with ``{"reqDataSet": [...]}`` answers with
  ``poolStatus``, ``dataItems`` (``m``/``v``/``av``) and ``masterCycleSet``.
  Bit markers return the masked byte (``NE16.3`` -> ``0`` or ``4``), ``WORD``
  reads ``Mn`` (high) and ``Mn+1`` (low). Markers of an unknown or offline
  master come back as ``"v": "ERROR"``; if no marker could be read the answer
  is ``NO_LABELSET_DATA`` with empty ``dataItems`` and no ``masterCycleSet``.
* ``POST {api}/ajaxcmdproxy?$MCRQC$=1`` with a form body (``CMD``, ``ID``,
  ``MARKER``, ``VALUE``) answers with ``$PROXY_RESPONSE$`` and
  ``$MASTER_RESPONSE$`` headers. Without the query parameter it answers like
  Jetty: HTTP 200 with an empty body and no headers. Physical masters take
  the bit of SET/CLR_BIT_SWITCH from the marker; virtual masters (IPV) ignore
  CMD and store ``VALUE & mask``.

Values are stored per byte marker (``IPM1:NA64``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

MARKER_PATTERN = re.compile(
    r"^(?P<master>IP[MV]\d+):(?P<type>[A-Z]+)(?P<number>\d+)(?:\.(?P<bit>[1-8]))?$"
)


def _parse(marker: str) -> tuple[str, str, int, int]:
    """Return (master, type, number, mask); mask is 0 for byte markers."""
    match = MARKER_PATTERN.match(marker)
    if match is None:
        raise ValueError(f"bad marker {marker!r}")
    mask = 1 << (int(match["bit"]) - 1) if match["bit"] else 0
    return match["master"], match["type"], int(match["number"]), mask


def _byte_key(master: str, marker_type: str, number: int) -> str:
    return f"{master}:{marker_type}{number}"


def _cycle_key(alias: str) -> str:
    prefix, number = alias[:3], alias[3:]
    return f"{prefix}{int(number):03d}" if len(number) < 3 else alias


@dataclass
class IpmsCommand:
    """One command received on ajaxcmdproxy."""

    cmd: str
    marker: str
    value: int
    command_id: str


@dataclass
class MockIpmsServer:
    """Mutable IPMS state plus switches to simulate faults."""

    master_alias: str = "IPM1"
    api_path: str = "/ipms"
    state: dict[str, int] = field(default_factory=dict)
    commands: list[IpmsCommand] = field(default_factory=list)
    pool_requests: list[list[dict[str, Any]]] = field(default_factory=list)
    cycle: int = 31766
    freeze_cycle: bool = False
    master_offline: bool = False
    http_status: int = 200
    reject_commands: bool = False
    master_rejects_commands: bool = False
    host: str = "127.0.0.1"
    port: int = 0
    _runner: web.AppRunner | None = None

    # ----------------------------------------------------------------- state
    def read(self, marker: str) -> int:
        """Return a byte/word value, or 0/1 for a bit marker (test helper)."""
        master, marker_type, number, mask = _parse(marker)
        byte = self.state.get(_byte_key(master, marker_type, number), 0)
        return int(bool(byte & mask)) if mask else byte

    def read_word(self, marker: str) -> int:
        """Return Mn/Mn+1 as a big-endian word."""
        master, marker_type, number, _ = _parse(marker)
        high = self.state.get(_byte_key(master, marker_type, number), 0)
        low = self.state.get(_byte_key(master, marker_type, number + 1), 0)
        return (high << 8) | low

    def write(self, marker: str, value: int) -> None:
        """Write a byte value or set/clear one bit of its base byte."""
        master, marker_type, number, mask = _parse(marker)
        key = _byte_key(master, marker_type, number)
        if mask:
            byte = self.state.get(key, 0)
            self.state[key] = byte | mask if value else byte & ~mask
        else:
            self.state[key] = value & 0xFF

    def write_word(self, marker: str, value: int) -> None:
        """Write a big-endian word to Mn (high) and Mn+1 (low)."""
        master, marker_type, number, _ = _parse(marker)
        self.state[_byte_key(master, marker_type, number)] = (value >> 8) & 0xFF
        self.state[_byte_key(master, marker_type, number + 1)] = value & 0xFF

    def set_bit(self, marker: str, value: bool) -> None:
        """Convenience helper for tests simulating field-bus input changes."""
        self.write(marker, int(value))

    def commands_for(self, marker: str) -> list[tuple[str, int]]:
        """Return (CMD, VALUE) pairs that were sent for one marker."""
        return [(c.cmd, c.value) for c in self.commands if c.marker == marker]

    @property
    def cycle_key(self) -> str:
        """Return the masterCycleSet key, e.g. IPM1 -> IPM001."""
        return _cycle_key(self.master_alias)

    def _pool_value(self, marker: str, value_type: str | None) -> str:
        master, marker_type, number, mask = _parse(marker)
        if master != self.master_alias or self.master_offline:
            return "ERROR"
        byte = self.state.get(_byte_key(master, marker_type, number), 0)
        if mask:
            return str(byte & mask)
        if value_type == "WORD":
            return str(self.read_word(marker))
        if value_type in (None, "BYTE"):
            return str(byte)
        return "ERROR"  # e.g. BIT on a byte marker: "unknown value type"

    # -------------------------------------------------------------- handlers
    async def _handle_pool(self, request: web.Request) -> web.Response:
        if self.http_status != 200:
            return web.Response(status=self.http_status, text="error")
        payload = await request.json()
        req_items = payload.get("reqDataSet", [])
        self.pool_requests.append(req_items)
        if not self.freeze_cycle:
            self.cycle += 1
        items = [
            {
                "m": item["masterMarker"],
                "v": self._pool_value(item["masterMarker"], item.get("valueType")),
                "av": None,
            }
            for item in req_items
        ]
        if req_items and all(item["v"] == "ERROR" for item in items):
            return web.json_response(
                {
                    "poolStatus": "NO_LABELSET_DATA",
                    "id": "0",
                    "dataItems": [],
                    "statusItems": None,
                    "masterCycleSet": None,
                }
            )
        return web.json_response(
            {
                "poolStatus": "OK",
                "id": "0",
                "dataItems": items,
                "statusItems": None,
                "masterCycleSet": {self.cycle_key: self.cycle},
            }
        )

    async def _handle_cmd(self, request: web.Request) -> web.Response:
        if self.http_status != 200:
            return web.Response(status=self.http_status, text="error")
        if request.query.get("$MCRQC$") is None:
            # Real Jetty behaviour: silent 200 with Content-Length 0.
            return web.Response(status=200, body=b"")
        form = await request.post()
        cmd = str(form["CMD"])
        marker = str(form["MARKER"])
        try:
            value = int(str(form["VALUE"]))
        except ValueError:
            return web.Response(
                status=400, text="Command-Sequence with illegal value  - not handled"
            )
        self.commands.append(IpmsCommand(cmd, marker, value, str(form["ID"])))
        master, marker_type, number, mask = _parse(marker)
        if master.startswith("IPV"):
            # handleVirtualMarkerRequest: CMD is ignored, VALUE & mask stored.
            key = _byte_key(master, marker_type, number)
            if mask:
                self.state[key] = (self.state.get(key, 0) & ~mask) | (value & mask)
            else:
                self.state[key] = value
            return web.Response(
                text="",
                headers={
                    "$PROXY_RESPONSE$": "OK",
                    "$MASTER_RESPONSE$": f"1,{cmd},{form['ID']},0,{self.cycle}",
                },
            )
        if self.reject_commands or self.master_offline:
            return web.Response(text="", headers={"$PROXY_RESPONSE$": "COMM_ERROR"})
        if cmd in ("SET_BIT_SWITCH", "SET_BIT_PUSHBUTTON"):
            self.write(marker, 1)
            code = 4
        elif cmd in ("CLR_BIT_SWITCH", "CLR_BIT_PUSHBUTTON"):
            self.write(marker, 0)
            code = 6
        elif cmd == "WRITE_BYTE":
            self.write(marker, value & 0xFF)
            code = 2
        elif cmd == "WRITE_WORD":
            self.write_word(marker, value & 0xFFFF)
            code = 3
        else:
            # ProtocolWriter returns null: no headers at all.
            return web.Response(text="")
        result = 0 if self.master_rejects_commands else 1
        return web.Response(
            text="",
            headers={
                "$PROXY_RESPONSE$": "OK",
                "$MASTER_RESPONSE$": f"{result},{code},{form['ID']},0,{self.cycle}",
            },
        )

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        """Serve the mock API on a free localhost port."""
        app = web.Application()
        app.router.add_post(f"{self.api_path}/jsonpooldata", self._handle_pool)
        app.router.add_post(f"{self.api_path}/ajaxcmdproxy", self._handle_cmd)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port)
        await site.start()
        server = site._server  # noqa: SLF001 - only way to read the bound port
        assert server is not None
        self.port = server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        """Stop serving; the port then refuses connections."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
