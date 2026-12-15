"""Config and options flow tests through the real HA flow manager."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.isyglt_ipms.const import (
    CONF_IPMS_PORT,
    CONF_IPMS_URL,
    CONF_MANIFEST_PATH,
    CONF_SCAN_INTERVAL,
    DOMAIN,
)

from .conftest import entry_data
from .ipms_mock import MockIpmsServer


def _user_input(server: MockIpmsServer, **overrides: Any) -> dict[str, Any]:
    data = entry_data(server, **overrides)
    data.pop(CONF_IPMS_URL)
    return data


@pytest.fixture
def flow_env(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    ipms_server: MockIpmsServer,
    config_dir: Path,
) -> MockIpmsServer:
    """Mock server plus a config dir with the example manifest."""
    return ipms_server


async def _start_user_flow(hass: HomeAssistant) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    return result


async def test_user_flow_creates_entry_and_sets_up(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """A valid manifest and reachable server create a working entry."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env)
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "IPM1"
    expected_url = f"http://127.0.0.1:{flow_env.port}/ipms"
    assert result["data"][CONF_IPMS_URL] == expected_url
    entry = result["result"]
    assert entry.unique_id == f"{expected_url}#IPM1"
    assert entry.state is ConfigEntryState.LOADED
    # Flow validation probes the pool with a single marker of this master.
    assert flow_env.pool_requests[0] == [
        {"masterMarker": "IPM1:M0", "valueType": "BYTE", "length": 1}
    ]

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_user_flow_aborts_on_duplicate(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """The same server/master pair cannot be added twice."""
    data = entry_data(flow_env)
    MockConfigEntry(
        domain=DOMAIN,
        data=data,
        unique_id=f"{data[CONF_IPMS_URL]}#IPM1",
    ).add_to_hass(hass)

    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_flow_connection_refused(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """A closed port is reported as connection_refused."""
    port = flow_env.port
    await flow_env.stop()
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env, **{CONF_IPMS_PORT: port})
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "connection_refused"}


async def test_user_flow_invalid_response(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """A reachable server answering with errors is an invalid IPMS response."""
    flow_env.http_status = 500
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env)
    )
    assert result["errors"] == {"base": "invalid_ipms_response"}


async def test_user_flow_master_not_found(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """poolStatus NO_LABELSET_DATA (unknown or offline master) is reported."""
    flow_env.master_offline = True
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env)
    )
    assert result["errors"] == {"base": "master_not_found"}


async def test_user_flow_manifest_not_found(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """A missing manifest file gets its own error."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        _user_input(flow_env, **{CONF_MANIFEST_PATH: "isyglt/fehlt.yaml"}),
    )
    assert result["errors"] == {"base": "manifest_not_found"}


async def test_user_flow_wrong_master_alias(
    hass: HomeAssistant, flow_env: MockIpmsServer
) -> None:
    """A manifest for another master is rejected as invalid."""
    result = await _start_user_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], _user_input(flow_env, master_alias="IPM2")
    )
    assert result["errors"] == {"base": "invalid_manifest"}


async def test_options_flow_reloads_with_new_settings(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Saving options reloads the entry with the new scan interval."""
    old_coordinator = hass.data[DOMAIN][init_integration.entry_id]["coordinator"]
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _user_input(ipms_server, **{CONF_SCAN_INTERVAL: 5.0})
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert init_integration.options[CONF_SCAN_INTERVAL] == 5.0
    assert init_integration.state is ConfigEntryState.LOADED
    coordinator = hass.data[DOMAIN][init_integration.entry_id]["coordinator"]
    assert coordinator is not old_coordinator
    assert coordinator.update_interval.total_seconds() == 5.0


async def test_options_flow_rejects_unreachable_server(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Invalid options keep the form open and the entry untouched."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    ipms_server.http_status = 500
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _user_input(ipms_server, **{CONF_SCAN_INTERVAL: 5.0})
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_ipms_response"}
    assert CONF_SCAN_INTERVAL not in init_integration.options
    ipms_server.http_status = 200
