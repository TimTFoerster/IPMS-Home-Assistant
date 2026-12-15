"""Stateful in-process mock of the IPMS HTTP API used by integration tests.

The mock follows the documented wire format of a real IPMS server:

* ``POST {api}/jsonpooldata`` with ``{"reqDataSet": [...]}`` answers with
  ``poolStatus``, ``dataItems`` (``m``/``v``/``av``) and ``masterCycleSet``.
* ``POST {api}/ajaxcmdproxy?$MCRQC$=1`` with a form body (``CMD``, ``ID``,
  ``MARKER``, ``VALUE``) answers with the ``$PROXY_RESPONSE$: OK`` header.
  Without the mandatory query parameter it answers like Jetty: HTTP 200 with
  an empty body and no proxy header.

Bit markers (``IPM1:NA64.1``) address bit 1..8 of their base byte
(``IPM1:NA64``), exactly like the ISYGLT addressing scheme.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from aiohttp import web

BIT_PATTERN = re.compile(r"^(?P<base>[A-Za-z0-9]+:[A-Za-z]+\d+)\.(?P<bit>[1-8])$")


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
    comm_error: bool = False
    http_status: int = 200
    reject_commands: bool = False
    host: str = "127.0.0.1"
    port: int = 0
    _runner: web.AppRunner | None = None

    # ----------------------------------------------------------------- state
    def read(self, marker: str) -> int:
        """Return a byte value or a single bit of its base byte."""
        match = BIT_PATTERN.match(marker)
        if match:
            byte = self.state.get(match["base"], 0)
            return (byte >> (int(match["bit"]) - 1)) & 1
        return self.state.get(marker, 0)

    def write(self, marker: str, value: int) -> None:
        """Write a byte/word value or set/clear one bit of its base byte."""
        match = BIT_PATTERN.match(marker)
        if match:
            mask = 1 << (int(match["bit"]) - 1)
            byte = self.state.get(match["base"], 0)
            self.state[match["base"]] = byte | mask if value else byte & ~mask
        else:
            self.state[marker] = value

    def set_bit(self, marker: str, value: bool) -> None:
        """Convenience helper for tests simulating field-bus input changes."""
        self.write(marker, int(value))

    def commands_for(self, marker: str) -> list[tuple[str, int]]:
        """Return (CMD, VALUE) pairs that were sent for one marker."""
        return [(c.cmd, c.value) for c in self.commands if c.marker == marker]

    @property
    def cycle_key(self) -> str:
        """Return the masterCycleSet key, e.g. IPM1 -> IPM001."""
        alias = self.master_alias
        if alias.startswith("IPM") and alias[3:].isdigit():
            return f"IPM{int(alias[3:]):03d}"
        return alias

    # -------------------------------------------------------------- handlers
    async def _handle_pool(self, request: web.Request) -> web.Response:
        if self.http_status != 200:
            return web.Response(status=self.http_status, text="error")
        payload = await request.json()
        req_items = payload.get("reqDataSet", [])
        self.pool_requests.append(req_items)
        if self.comm_error:
            return web.json_response(
                {"poolStatus": "COMM_ERROR", "id": "0", "dataItems": []}
            )
        if not self.freeze_cycle:
            self.cycle += 1
        items = []
        for item in req_items:
            marker = item["masterMarker"]
            value = self.read(marker)
            if item.get("valueType") == "BIT":
                value &= 1
            elif item.get("valueType") == "BYTE":
                value &= 0xFF
            items.append({"m": marker, "v": str(value), "av": None})
        return web.json_response(
            {
                "poolStatus": "OK",
                "id": "0",
                "dataItems": items,
                "masterCycleSet": {self.cycle_key: self.cycle},
            }
        )

    async def _handle_cmd(self, request: web.Request) -> web.Response:
        if self.http_status != 200:
            return web.Response(status=self.http_status, text="error")
        if request.query.get("$MCRQC$") != "1":
            # Real Jetty behaviour: silent 200 with Content-Length 0.
            return web.Response(status=200, body=b"")
        form = await request.post()
        cmd = str(form["CMD"])
        marker = str(form["MARKER"])
        value = int(str(form["VALUE"]))
        self.commands.append(IpmsCommand(cmd, marker, value, str(form["ID"])))
        if self.reject_commands or self.comm_error:
            return web.Response(
                text="COMM_ERROR", headers={"$PROXY_RESPONSE$": "COMM_ERROR"}
            )
        if cmd in ("SET_BIT_SWITCH", "SET_BIT_PUSHBUTTON"):
            self.write(marker, 1)
        elif cmd in ("CLR_BIT_SWITCH", "CLR_BIT_PUSHBUTTON"):
            self.write(marker, 0)
        elif cmd == "WRITE_BYTE":
            self.write(marker, value & 0xFF)
        elif cmd == "WRITE_WORD":
            self.write(marker, value & 0xFFFF)
        else:
            return web.Response(
                text="unknown", headers={"$PROXY_RESPONSE$": "UNKNOWN_CMD"}
            )
        return web.Response(
            text="",
            headers={
                "$PROXY_RESPONSE$": "OK",
                "$MASTER_RESPONSE$": f"1,4,1,0,{self.cycle}",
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
