"""Stable entity and device identifiers, independent of the IPMS address.

Up to config entry version 1, unique IDs and device identifiers started with
the IPMS URL (``http://192.168.1.10:8080/ipms|IPM1|<suffix>``). Changing the
server's IP address or host name therefore created new entities and devices
and orphaned the old ones. From version 2 on, all IDs start with the config
entry ID instead (``<entry_id>|<suffix>``). The config entry stands for one
IPMS master and keeps its ID when the connection settings change.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

MASTER_DEVICE_SUFFIX = "master"
CONNECTIVITY_SUFFIX = "connectivity"


def stable_id(entry_id: str, *parts: str) -> str:
    """Build an ID scoped to one config entry, without connection details."""
    return "|".join((entry_id, *parts))


def coordinator_entry_id(coordinator: Any) -> str:
    """Return the config entry ID that scopes a coordinator's IDs."""
    config_entry = getattr(coordinator, "config_entry", None)
    entry_id = getattr(config_entry, "entry_id", None)
    if not entry_id:
        raise ValueError("IPMS coordinator has no config entry")
    return entry_id


def legacy_id_suffix(
    legacy_id: str, master_alias: str, current_url: str | None
) -> str | None:
    """Return the part after ``<url>|<alias>|`` of a version 1 ID, or None.

    The current URL is matched exactly first. IDs left from an earlier address
    are recognised by their ``http(s)://`` prefix and the master alias.
    """
    if current_url:
        prefix = f"{current_url}|{master_alias}|"
        if legacy_id.startswith(prefix):
            return legacy_id[len(prefix) :] or None
    if not legacy_id.startswith(("http://", "https://")):
        return None
    marker = f"|{master_alias}|"
    index = legacy_id.find(marker)
    if index < 0:
        return None
    return legacy_id[index + len(marker) :] or None


def _is_current(legacy_id: str, master_alias: str, current_url: str | None) -> bool:
    return bool(current_url) and legacy_id.startswith(
        f"{current_url}|{master_alias}|"
    )


def async_migrate_registry_ids(
    hass: HomeAssistant,
    entry: ConfigEntry,
    master_alias: str,
    current_url: str | None,
) -> tuple[int, int]:
    """Move one entry's entities and devices from URL-based to stable IDs.

    IDs that match the entry's current URL are migrated first. Entities or
    devices left over from an older address are migrated only when their new
    ID is still free; otherwise they stay as they are, as orphans, which is
    what they already were. Returns the number of migrated entities and
    devices.
    """
    entity_registry = er.async_get(hass)
    migrated_entities = 0
    entity_entries = sorted(
        er.async_entries_for_config_entry(entity_registry, entry.entry_id),
        key=lambda item: not _is_current(item.unique_id, master_alias, current_url),
    )
    for entity_entry in entity_entries:
        if entity_entry.platform != DOMAIN:
            continue
        suffix = legacy_id_suffix(entity_entry.unique_id, master_alias, current_url)
        if suffix is None:
            continue
        new_unique_id = stable_id(entry.entry_id, suffix)
        conflict = entity_registry.async_get_entity_id(
            entity_entry.domain, DOMAIN, new_unique_id
        )
        if conflict is not None:
            _LOGGER.warning(
                "Not migrating %s to unique ID %s: already used by %s",
                entity_entry.entity_id,
                new_unique_id,
                conflict,
            )
            continue
        entity_registry.async_update_entity(
            entity_entry.entity_id, new_unique_id=new_unique_id
        )
        migrated_entities += 1

    device_registry = dr.async_get(hass)
    migrated_devices = 0
    devices = sorted(
        dr.async_entries_for_config_entry(device_registry, entry.entry_id),
        key=lambda device: not any(
            domain == DOMAIN and _is_current(value, master_alias, current_url)
            for domain, value in device.identifiers
        ),
    )
    for device in devices:
        new_identifiers: set[tuple[str, str]] = set()
        changed = False
        for domain, value in device.identifiers:
            suffix = (
                legacy_id_suffix(value, master_alias, current_url)
                if domain == DOMAIN
                else None
            )
            if suffix is None:
                new_identifiers.add((domain, value))
                continue
            new_identifiers.add((DOMAIN, stable_id(entry.entry_id, suffix)))
            changed = True
        if not changed:
            continue
        conflict_device = next(
            (
                other
                for identifier in new_identifiers
                if (other := device_registry.async_get_device(identifiers={identifier}))
                is not None
                and other.id != device.id
            ),
            None,
        )
        if conflict_device is not None:
            _LOGGER.warning(
                "Not migrating device %s: its new identifiers are used by %s",
                device.name,
                conflict_device.name,
            )
            continue
        device_registry.async_update_device(
            device.id, new_identifiers=new_identifiers
        )
        migrated_devices += 1

    return migrated_entities, migrated_devices
