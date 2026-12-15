"""Tests for address-independent IDs and the version 1 -> 2 migration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntries, ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

import custom_components.isyglt_ipms as integration
from custom_components.isyglt_ipms.binary_sensor import (
    IsygltBinarySensor,
    IsygltMasterConnectivitySensor,
)
from custom_components.isyglt_ipms.config_flow import IsygltConfigFlow
from custom_components.isyglt_ipms.const import DOMAIN
from custom_components.isyglt_ipms.ids import legacy_id_suffix, stable_id

OLD_URL = "http://192.168.1.10:8080/ipms"
OLDER_URL = "http://10.0.0.5:8080/ipms"
NEW_URL = "http://192.168.1.20:8080/ipms"


def _settings(host: str) -> dict[str, Any]:
    return {
        "ipms_scheme": "http://",
        "ipms_host": host,
        "ipms_port": 8080,
        "ipms_api_path": "/ipms",
        "master_alias": "IPM1",
        "manifest_path": "isyglt/",
    }


def _run(
    tmp_path: Path,
    test: Callable[[HomeAssistant], Awaitable[None]],
) -> None:
    """Run a test against a bare Home Assistant with real registries."""

    async def runner() -> None:
        hass = HomeAssistant(str(tmp_path))
        hass.config_entries = ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        await dr.async_load(hass)
        await er.async_load(hass)
        try:
            await test(hass)
        finally:
            await hass.async_stop(force=True)

    asyncio.run(runner())


def _add_entry(
    hass: HomeAssistant,
    *,
    version: int = 1,
    data: dict[str, Any] | None = None,
    options: dict[str, Any] | None = None,
) -> ConfigEntry:
    entry = ConfigEntry(
        domain=DOMAIN,
        data=data or {**_settings("192.168.1.10"), "ipms_url": OLD_URL},
        options=options or {},
        version=version,
        minor_version=1,
        title="IPM1",
        source="user",
        unique_id=f"{OLD_URL}#IPM1",
        discovery_keys={},
        subentries_data=None,
    )
    # Register without setting the integration up; only migration is tested.
    hass.config_entries._entries[entry.entry_id] = entry
    return entry


def test_new_ids_do_not_contain_the_ipms_address() -> None:
    def coordinator(url: str) -> Any:
        return SimpleNamespace(
            master={"alias": "IPM1", "ipms_url": url},
            manifest={"locations": [{"id": "eg_wz", "room": "Wohnzimmer"}]},
            config_entry=SimpleNamespace(entry_id="entry123"),
            hass=object(),
            last_update_success=True,
            master_online=True,
            async_add_listener=lambda *_args: lambda: None,
        )

    config = {
        "id": "eg_wz_fenster",
        "name": "Fenster",
        "platform": "binary_sensor",
        "mode": "bit",
        "state_marker": "IPM1:M1.1",
        "location_id": "eg_wz",
    }
    before = IsygltBinarySensor(coordinator(OLD_URL), config, {})
    after = IsygltBinarySensor(coordinator(NEW_URL), config, {})

    assert before.unique_id == after.unique_id == "entry123|eg_wz_fenster"
    assert before.device_info == after.device_info
    assert before.device_info["identifiers"] == {(DOMAIN, "entry123|eg_wz")}

    connectivity = IsygltMasterConnectivitySensor(coordinator(NEW_URL))
    assert connectivity.unique_id == "entry123|connectivity"
    assert connectivity.device_info["identifiers"] == {(DOMAIN, "entry123|master")}


def test_entities_need_a_config_entry_for_their_ids() -> None:
    coordinator = SimpleNamespace(master={"alias": "IPM1"}, config_entry=None)
    with pytest.raises(ValueError):
        IsygltMasterConnectivitySensor(coordinator)


@pytest.mark.parametrize(
    ("legacy_id", "current_url", "expected"),
    [
        (f"{OLD_URL}|IPM1|eg_licht", OLD_URL, "eg_licht"),
        (f"{OLD_URL}|IPM1|eg_wz|Fenster", OLD_URL, "eg_wz|Fenster"),
        (f"{OLDER_URL}|IPM1|eg_licht", OLD_URL, "eg_licht"),
        (f"{OLD_URL}|IPM1|eg_licht", None, "eg_licht"),
        ("http://[fd00::1]:8080/ipms|IPM1|master", None, "master"),
        ("entry123|eg_licht", OLD_URL, None),
        (f"{OLD_URL}|IPM2|eg_licht", OLD_URL, None),
        (f"{OLD_URL}|IPM1|", OLD_URL, None),
    ],
)
def test_legacy_id_suffix(
    legacy_id: str, current_url: str | None, expected: str | None
) -> None:
    assert legacy_id_suffix(legacy_id, "IPM1", current_url) == expected


def test_config_flow_creates_version_2_entries() -> None:
    assert IsygltConfigFlow.VERSION == integration.CONFIG_ENTRY_VERSION == 2


def test_migration_moves_entities_and_devices_to_stable_ids(tmp_path: Path) -> None:
    async def test(hass: HomeAssistant) -> None:
        entry = _add_entry(hass)
        other_entry = _add_entry(hass, version=2)
        entities = er.async_get(hass)
        devices = dr.async_get(hass)

        master = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{OLD_URL}|IPM1|master")},
            name="ISYGLT IPM1",
        )
        room = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{OLD_URL}|IPM1|eg_wz")},
            name="IPM1 - Wohnzimmer",
        )
        devices.async_update_device(room.id, area_id="wohnzimmer")
        group = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{OLD_URL}|IPM1|eg_wz|Fenster")},
            name="Fenster",
            via_device=(DOMAIN, f"{OLD_URL}|IPM1|master"),
        )
        foreign = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("other_domain", f"{OLD_URL}|IPM1|eg_wz")},
            name="Fremdgerät",
        )
        light = entities.async_get_or_create(
            "light",
            DOMAIN,
            f"{OLD_URL}|IPM1|eg_licht",
            config_entry=entry,
            device_id=room.id,
            suggested_object_id="wohnzimmer_licht",
        )
        entities.async_update_entity(light.entity_id, name="Mein Licht")
        connectivity = entities.async_get_or_create(
            "binary_sensor",
            DOMAIN,
            f"{OLD_URL}|IPM1|connectivity",
            config_entry=entry,
            device_id=master.id,
        )
        other_light = entities.async_get_or_create(
            "light",
            DOMAIN,
            f"{OLD_URL}|IPM2|og_licht",
            config_entry=other_entry,
        )

        assert await integration.async_migrate_entry(hass, entry)

        assert entry.version == 2
        light_after = entities.async_get(light.entity_id)
        assert light_after is not None
        assert light_after.unique_id == f"{entry.entry_id}|eg_licht"
        assert light_after.name == "Mein Licht"
        assert light_after.device_id == room.id
        assert (
            entities.async_get(connectivity.entity_id).unique_id
            == f"{entry.entry_id}|connectivity"
        )
        # Another config entry's entities are left alone.
        assert (
            entities.async_get(other_light.entity_id).unique_id
            == f"{OLD_URL}|IPM2|og_licht"
        )

        assert devices.async_get(master.id).identifiers == {
            (DOMAIN, f"{entry.entry_id}|master")
        }
        room_after = devices.async_get(room.id)
        assert room_after.identifiers == {(DOMAIN, f"{entry.entry_id}|eg_wz")}
        assert room_after.area_id == "wohnzimmer"
        group_after = devices.async_get(group.id)
        assert group_after.identifiers == {
            (DOMAIN, f"{entry.entry_id}|eg_wz|Fenster")
        }
        assert group_after.via_device_id == master.id
        assert devices.async_get(foreign.id).identifiers == {
            ("other_domain", f"{OLD_URL}|IPM1|eg_wz")
        }

        # The IDs that new entities build now match the migrated registry.
        coordinator = SimpleNamespace(
            master={"alias": "IPM1", "ipms_url": NEW_URL},
            config_entry=entry,
        )
        sensor = IsygltMasterConnectivitySensor(coordinator)
        assert sensor.unique_id == stable_id(entry.entry_id, "connectivity")
        assert devices.async_get_device(
            identifiers=sensor.device_info["identifiers"]
        ).id == master.id

    _run(tmp_path, test)


def test_migration_prefers_current_address_over_leftovers(tmp_path: Path) -> None:
    """IDs from an earlier address only move when their new ID is still free."""

    async def test(hass: HomeAssistant) -> None:
        # The address was changed from .10 to .20 through the options flow.
        entry = _add_entry(hass, options=_settings("192.168.1.20"))
        entities = er.async_get(hass)
        devices = dr.async_get(hass)

        orphan = entities.async_get_or_create(
            "light", DOMAIN, f"{OLD_URL}|IPM1|eg_licht", config_entry=entry
        )
        current = entities.async_get_or_create(
            "light", DOMAIN, f"{NEW_URL}|IPM1|eg_licht", config_entry=entry
        )
        only_old = entities.async_get_or_create(
            "switch", DOMAIN, f"{OLD_URL}|IPM1|eg_steckdose", config_entry=entry
        )
        orphan_device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{OLD_URL}|IPM1|eg_wz")},
        )
        current_device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{NEW_URL}|IPM1|eg_wz")},
        )

        assert await integration.async_migrate_entry(hass, entry)

        assert (
            entities.async_get(current.entity_id).unique_id
            == f"{entry.entry_id}|eg_licht"
        )
        assert (
            entities.async_get(orphan.entity_id).unique_id
            == f"{OLD_URL}|IPM1|eg_licht"
        )
        assert (
            entities.async_get(only_old.entity_id).unique_id
            == f"{entry.entry_id}|eg_steckdose"
        )
        assert devices.async_get(current_device.id).identifiers == {
            (DOMAIN, f"{entry.entry_id}|eg_wz")
        }
        assert devices.async_get(orphan_device.id).identifiers == {
            (DOMAIN, f"{OLD_URL}|IPM1|eg_wz")
        }
        assert entry.version == 2

    _run(tmp_path, test)


def test_migration_is_a_no_op_for_current_entries(tmp_path: Path) -> None:
    async def test(hass: HomeAssistant) -> None:
        entry = _add_entry(hass, version=2)
        entities = er.async_get(hass)
        light = entities.async_get_or_create(
            "light", DOMAIN, f"{entry.entry_id}|eg_licht", config_entry=entry
        )

        assert await integration.async_migrate_entry(hass, entry)
        assert entities.async_get(light.entity_id).unique_id == (
            f"{entry.entry_id}|eg_licht"
        )
        assert entry.version == 2

    _run(tmp_path, test)


def test_migration_refuses_entries_from_a_newer_version(tmp_path: Path) -> None:
    async def test(hass: HomeAssistant) -> None:
        entry = _add_entry(hass, version=3)
        assert not await integration.async_migrate_entry(hass, entry)
        assert entry.version == 3

    _run(tmp_path, test)


def test_migration_survives_invalid_connection_settings(tmp_path: Path) -> None:
    """Without a usable current URL, legacy IDs are still recognised."""

    async def test(hass: HomeAssistant) -> None:
        entry = _add_entry(hass, data={**_settings("bad host"), "ipms_url": OLD_URL})
        entities = er.async_get(hass)
        light = entities.async_get_or_create(
            "light", DOMAIN, f"{OLD_URL}|IPM1|eg_licht", config_entry=entry
        )

        assert await integration.async_migrate_entry(hass, entry)
        assert entities.async_get(light.entity_id).unique_id == (
            f"{entry.entry_id}|eg_licht"
        )

    _run(tmp_path, test)
