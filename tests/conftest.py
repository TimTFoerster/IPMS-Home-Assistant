"""Shared fixtures for the ISYGLT IPMS tests."""

from __future__ import annotations

import shutil
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.isyglt_ipms.const import (
    CONF_IPMS_API_PATH,
    CONF_IPMS_HOST,
    CONF_IPMS_PORT,
    CONF_IPMS_SCHEME,
    CONF_MANIFEST_PATH,
    CONF_MASTER_ALIAS,
    CONF_PULSE_MS,
    CONF_SCAN_INTERVAL,
    DOMAIN,
)

from .ipms_mock import MockIpmsServer

ROOT = Path(__file__).parents[1]
EXAMPLE_MANIFEST = ROOT / "examples" / "anlage.example.yaml"
MANIFEST_REL_PATH = "isyglt/anlage.yaml"

# Field-bus state matching the markers of examples/anlage.example.yaml.
INITIAL_STATE: dict[str, int] = {
    "IPM1:NA64": 0b0000_0001,  # og_bad_sk4 (bit light) on
    "IPM1:M56": 180,  # og_bad_spiegel brightness
    "IPM1:NE64": 0b0000_0001,  # .1 enable=1, .2 fault=0 for og_bad_spiegel
    "IPM1:M32": 128,  # eg_wz_tw brightness
    "IPM1:M33": 0,  # eg_wz_tw colour temperature -> 2700 K
    "IPM1:M38": 255,  # eg_wz_rgb red
    "IPM1:M39": 0,
    "IPM1:M40": 0,
    "IPM1:M49": 0,  # .2 whirlpool switch off
    "IPM1:NA73": 0,  # cover moving bits
    "IPM1:M101": 15,  # BWM follow-up time (number)
    "IPM1:M120": 1,  # shutter run time word, high byte
    "IPM1:M121": 44,  # ... low byte -> 300
    "IPM1:M96": 21,  # climate current temperature
    "IPM1:M92": 22,  # climate target temperature
    "IPM1:NE1": 0b0000_0001,  # .1 comfort preset on
    "IPM1:NA1": 0b0001_0000,  # .5 valve open
    "IPM1:NE31": 246,  # outdoor temperature, signed byte -10 °C
    "IPM1:NE50": 1,  # lux high byte
    "IPM1:NE51": 44,  # lux low byte -> 300 lx
    "IPM1:M198": 0b0100_0000,  # .7 motion detected
}

PULSE_MS = 20


def entry_data(server: MockIpmsServer, **overrides: Any) -> dict[str, Any]:
    """Return config entry data pointing at the mock server."""
    data = {
        CONF_IPMS_SCHEME: "http://",
        CONF_IPMS_HOST: server.host,
        CONF_IPMS_PORT: server.port,
        CONF_IPMS_API_PATH: server.api_path,
        CONF_MASTER_ALIAS: server.master_alias,
        CONF_MANIFEST_PATH: MANIFEST_REL_PATH,
        CONF_SCAN_INTERVAL: 1.0,
        CONF_PULSE_MS: PULSE_MS,
    }
    data.update(overrides)
    return data


def entry_url(data: dict[str, Any]) -> str:
    """Return the normalized IPMS URL of config entry data."""
    return (
        f"http://{data[CONF_IPMS_HOST]}:{data[CONF_IPMS_PORT]}"
        f"{data[CONF_IPMS_API_PATH]}"
    )


@pytest.fixture
async def ipms_server(socket_enabled: None) -> AsyncGenerator[MockIpmsServer]:
    """Run a stateful mock IPMS server on localhost."""
    server = MockIpmsServer(state=dict(INITIAL_STATE))
    await server.start()
    yield server
    await server.stop()


@pytest.fixture
def config_dir(hass: HomeAssistant, tmp_path: Path) -> Path:
    """Use an isolated HA config directory containing the example manifest."""
    hass.config.config_dir = str(tmp_path)
    target = tmp_path / MANIFEST_REL_PATH
    target.parent.mkdir(parents=True)
    shutil.copy(EXAMPLE_MANIFEST, target)
    return tmp_path


@pytest.fixture
def config_entry(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    ipms_server: MockIpmsServer,
    config_dir: Path,
) -> MockConfigEntry:
    """Return a config entry for the mock server, added to hass."""
    data = entry_data(ipms_server)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=ipms_server.master_alias,
        data=data,
        unique_id=f"{entry_url(data)}#{ipms_server.master_alias}",
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def init_integration(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> AsyncGenerator[MockConfigEntry]:
    """Set up the integration against the mock server and unload afterwards."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    yield config_entry
    if config_entry.state is ConfigEntryState.LOADED:
        assert await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()


def entity_id_for(hass: HomeAssistant, manifest_id: str) -> str:
    """Resolve the HA entity_id of a manifest entity via its unique_id."""
    registry = er.async_get(hass)
    matches = [
        entry.entity_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN and entry.unique_id.endswith(f"|{manifest_id}")
    ]
    assert len(matches) == 1, f"{manifest_id}: {matches}"
    return matches[0]
