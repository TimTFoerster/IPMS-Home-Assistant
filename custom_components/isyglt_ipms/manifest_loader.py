"""Load and validate IPMS manifests."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError

from .const import (
    CLIMATE_HVAC_MODES,
    CLIMATE_MODES,
    LIGHT_MODES,
    NUMERIC_MODES,
    PLATFORMS,
)
from .numeric import encode_numeric

_LIGHT_MODES = set(LIGHT_MODES)
_NUMERIC_MODES = set(NUMERIC_MODES)
_PLATFORMS = set(PLATFORMS)
_PLATFORM_MODES = {
    "light": _LIGHT_MODES,
    "number": _NUMERIC_MODES,
    "sensor": _NUMERIC_MODES,
    "climate": set(CLIMATE_MODES),
}
_REQUIRED_MARKERS = {
    "switch": ("state_marker",),
    "binary_sensor": ("state_marker",),
    "button": ("command_marker",),
    "number": ("marker",),
    "sensor": ("state_marker",),
    "climate": ("current_temp_marker", "target_temp_marker"),
}
_LIGHT_MARKERS = {
    "bit": ("state_marker",),
    "dimmer": ("brightness_marker",),
    "dimmer_tw": ("brightness_marker", "color_temp_marker"),
    "rgb": ("red_marker", "green_marker", "blue_marker"),
    "rgbw": ("red_marker", "green_marker", "blue_marker", "white_marker"),
}


# Markers read or written as single bits. The IPMS needs the bit number in
# the marker (IPM1:NE16.3); without it, reads return ERROR and bit commands
# do nothing.
_COMMON_BIT_FIELDS = ("enable_marker", "fault_marker")
_PLATFORM_BIT_FIELDS = {
    "switch": ("state_marker", "command_marker"),
    "binary_sensor": ("state_marker",),
    "button": ("command_marker",),
    "cover": (
        "up_marker",
        "down_marker",
        "stop_marker",
        "moving_up_marker",
        "moving_down_marker",
    ),
    "climate": ("comfort_marker", "valve_marker", "day_marker"),
}
_BIT_MARKER_PATTERN = re.compile(r"^[^:]+:[A-Z]+\d+\.[1-8]$", re.IGNORECASE)

# The IPMS (SymbolMapper in ipms_fat.jar) only addresses the master's marker
# areas M, SM, NE and NA, each numbered 0..255; virtual masters (IPV) also
# have V0..V999. Inputs and outputs (E, A, AE, AA, F, FA) and error bits (ER)
# are not reachable over HTTP: the PD program has to mirror them onto
# markers (e.g. KOPIE M218.3 = A23.4).
_MARKER_PATTERN = re.compile(
    r"^(?P<alias>[^:]+):(?P<type>[A-Z]+)(?P<number>\d+)(?:\.(?P<bit>\d+))?$"
)
_MASTER_MARKER_TYPES = ("M", "SM", "NE", "NA")
_MAX_MARKER_NUMBER = 255
_MAX_VIRTUAL_MARKER_NUMBER = 999
_WORD_MODES = ("word", "signed_word")

# Markers Home Assistant only reads. M0 is the master's system marker
# (reset flags and clock bits), written by the master's operating system
# every cycle; the PD help says programs may only read it.
_READ_ONLY_FIELDS = {
    "enable_marker",
    "fault_marker",
    "moving_up_marker",
    "moving_down_marker",
    "valve_marker",
    "current_temp_marker",
}
_READ_ONLY_PLATFORM_FIELDS = {
    "sensor": ("state_marker",),
    "binary_sensor": ("state_marker",),
}


def _bit_fields(entity: dict[str, Any]) -> tuple[str, ...]:
    """Return the fields of an entity that must address a single bit."""
    platform = entity.get("platform")
    fields = _PLATFORM_BIT_FIELDS.get(platform, ())
    if platform == "light" and entity.get("mode") == "bit":
        fields = ("state_marker", "command_marker")
    return (*_COMMON_BIT_FIELDS, *fields)


def _word_fields(entity: dict[str, Any]) -> tuple[str, ...]:
    """Return the fields that address the high byte of a two-byte word."""
    if entity.get("mode") not in _WORD_MODES:
        return ()
    return {"number": ("marker",), "sensor": ("state_marker",)}.get(
        entity.get("platform"), ()
    )


def _written_field(entity: dict[str, Any], field: str) -> bool:
    """Return whether Home Assistant may write the marker of a field."""
    if field in _READ_ONLY_FIELDS:
        return False
    return field not in _READ_ONLY_PLATFORM_FIELDS.get(entity.get("platform"), ())


def _validate_marker(
    entity: dict[str, Any], field: str, marker: str, *, bit: bool
) -> None:
    """Check that a marker is one the IPMS can read and write.

    ``bit`` says whether the field addresses one bit (``IPM1:NE16.3``) or a
    whole byte (``IPM1:M50``).
    """
    entity_id = entity["id"]
    match = _MARKER_PATTERN.match(marker)
    if match is None:
        raise ConfigEntryError(
            f"Entity {entity_id!r} field {field!r} has malformed marker "
            f"{marker!r}; expected e.g. IPM1:M50 or IPM1:NE16.3"
        )
    marker_type = match["type"]
    number = int(match["number"])
    virtual = match["alias"].startswith("IPV")
    allowed_types = (*_MASTER_MARKER_TYPES, "V") if virtual else _MASTER_MARKER_TYPES
    if marker_type not in allowed_types:
        raise ConfigEntryError(
            f"Entity {entity_id!r} field {field!r} uses {marker_type}-marker "
            f"{marker!r}; the IPMS can only address "
            f"{', '.join(allowed_types)} markers. Mirror inputs/outputs onto a "
            "marker in the PD program (e.g. KOPIE M218.3 = A23.4)"
        )
    maximum = _MAX_VIRTUAL_MARKER_NUMBER if marker_type == "V" else _MAX_MARKER_NUMBER
    if field in _word_fields(entity):
        # A word also uses the following marker as its low byte.
        maximum -= 1
    if number > maximum:
        raise ConfigEntryError(
            f"Entity {entity_id!r} field {field!r} marker {marker!r} is out of "
            f"range; {marker_type} markers go up to {marker_type}{maximum}"
        )
    if not bit and match["bit"] is not None:
        raise ConfigEntryError(
            f"Entity {entity_id!r} field {field!r} must address a whole byte "
            f"such as IPM1:M50, got bit marker {marker!r}"
        )
    if marker_type == "M" and number == 0 and _written_field(entity, field):
        raise ConfigEntryError(
            f"Entity {entity_id!r} field {field!r} must not write the system "
            f"marker M0 ({marker!r}); the master overwrites it every cycle"
        )


async def async_load_manifest(
    hass: HomeAssistant, path: Path
) -> dict[str, Any]:
    """Load a YAML/JSON manifest off the event loop and validate it."""
    try:
        manifest = await hass.async_add_executor_job(_load_manifest, path)
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as err:
        raise ConfigEntryError(f"Unable to read manifest {path}: {err}") from err
    _validate_manifest(manifest)
    return manifest


def resolve_manifest_path(config_dir: str, manifest_path: str) -> Path:
    """Resolve relative or absolute manifest paths inside the HA config directory."""
    if not manifest_path:
        raise ConfigEntryError("Manifest path must not be empty")

    config_root = Path(config_dir).resolve()
    requested_path = Path(manifest_path)
    if ".." in requested_path.parts:
        raise ConfigEntryError("Manifest path must not contain parent directories")

    resolved_path = (
        requested_path if requested_path.is_absolute() else config_root / requested_path
    ).resolve()
    try:
        resolved_path.relative_to(config_root)
    except ValueError as err:
        raise ConfigEntryError(
            "Manifest path must be inside the Home Assistant config directory"
        ) from err
    return resolved_path


def validate_manifest_master(
    manifest: dict[str, Any], master_alias: str
) -> None:
    """Ensure every entity marker belongs to the configured IPMS master."""
    manifest_alias = manifest["master"].get("alias")
    if manifest_alias != master_alias:
        raise ConfigEntryError(
            f"Manifest master alias {manifest_alias!r} does not match "
            f"configured alias {master_alias!r}"
        )

    marker_prefix = f"{master_alias}:"
    for entity in manifest["entities"]:
        for field, marker in entity.items():
            if field.endswith("_marker") and marker and not marker.startswith(
                marker_prefix
            ):
                raise ConfigEntryError(
                    f"Entity {entity['id']!r} marker {field!r} must belong to "
                    f"master {master_alias!r}"
                )


def _load_manifest(path: Path) -> Any:
    """Read a manifest from disk."""
    content = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        return json.loads(content)
    if path.suffix.lower() in (".yaml", ".yml"):
        return yaml.safe_load(content)
    raise ValueError(f"Unsupported manifest extension: {path.suffix}")


def _validate_manifest(manifest: Any) -> None:
    """Validate required manifest fields and entity platform/mode values."""
    if not isinstance(manifest, dict):
        raise ConfigEntryError("Manifest must contain a YAML/JSON object")

    missing = [key for key in ("schema_version", "master", "entities") if key not in manifest]
    if missing:
        raise ConfigEntryError(f"Manifest is missing required fields: {', '.join(missing)}")
    if (
        not isinstance(manifest["schema_version"], int)
        or isinstance(manifest["schema_version"], bool)
        or manifest["schema_version"] != 1
    ):
        raise ConfigEntryError(
            f"Unsupported schema_version {manifest['schema_version']!r}; expected 1"
        )
    if not isinstance(manifest["master"], dict):
        raise ConfigEntryError("Manifest field 'master' must be an object")
    if not isinstance(manifest["entities"], list):
        raise ConfigEntryError("Manifest field 'entities' must be a list")
    device_groups = manifest.get("device_groups", [])
    if not isinstance(device_groups, list):
        raise ConfigEntryError("Manifest field 'device_groups' must be a list")
    allowed_group_conditions = {
        "platform",
        "device_class",
        "mode",
        "id_prefix",
        "id_contains",
    }
    for index, rule in enumerate(device_groups):
        if not isinstance(rule, dict):
            raise ConfigEntryError(
                f"Device group rule at index {index} must be an object"
            )
        name = rule.get("name")
        if not isinstance(name, str) or not name:
            raise ConfigEntryError(
                f"Device group rule at index {index} must define a non-empty name"
            )
        unknown_conditions = set(rule) - allowed_group_conditions - {"name"}
        if unknown_conditions:
            raise ConfigEntryError(
                f"Device group rule {name!r} has unsupported fields: "
                f"{', '.join(sorted(unknown_conditions))}"
            )
        for field in ("platform", "device_class", "mode"):
            expected = rule.get(field)
            if expected is not None and not (
                isinstance(expected, str)
                or (
                    isinstance(expected, list)
                    and bool(expected)
                    and all(isinstance(value, str) and value for value in expected)
                )
            ):
                raise ConfigEntryError(
                    f"Device group rule {name!r} field {field!r} must be a "
                    "string or a non-empty list of strings"
                )
        for field in ("id_prefix", "id_contains"):
            expected = rule.get(field)
            if expected is not None and (
                not isinstance(expected, str) or not expected
            ):
                raise ConfigEntryError(
                    f"Device group rule {name!r} field {field!r} must be a "
                    "non-empty string"
                )
    if "locations" in manifest and not isinstance(manifest["locations"], list):
        raise ConfigEntryError("Manifest field 'locations' must be a list")
    location_ids: set[str] = set()
    for index, location in enumerate(manifest.get("locations", [])):
        if not isinstance(location, dict) or not isinstance(location.get("id"), str):
            raise ConfigEntryError(
                f"Location at index {index} must be an object with a string id"
            )
        if location["id"] in location_ids:
            raise ConfigEntryError(
                f"Manifest contains duplicate location id {location['id']!r}"
            )
        location_ids.add(location["id"])
        if not isinstance(location.get("room"), str) or not location["room"]:
            raise ConfigEntryError(
                f"Location {location['id']!r} must define a non-empty room"
            )
        for field in ("room", "building", "floor", "icon", "floor_icon"):
            value = location.get(field)
            if value is not None and not isinstance(value, str):
                raise ConfigEntryError(
                    f"Location {location['id']!r} field {field!r} must be a string"
                )
        floor_level = location.get("floor_level")
        if floor_level is not None and (
            isinstance(floor_level, bool) or not isinstance(floor_level, int)
        ):
            raise ConfigEntryError(
                f"Location {location['id']!r} field 'floor_level' must be an integer"
            )
        if (
            location.get("floor_icon") or location.get("floor_level") is not None
        ) and not location.get("floor"):
            raise ConfigEntryError(
                f"Location {location['id']!r} requires a floor when setting floor_icon "
                "or floor_level"
            )

    entity_ids: set[str] = set()
    for index, entity in enumerate(manifest["entities"]):
        if not isinstance(entity, dict):
            raise ConfigEntryError(f"Entity at index {index} must be an object")
        if not isinstance(entity.get("id"), str):
            raise ConfigEntryError(f"Entity at index {index} must define a string id")
        if "device_group" in entity and (
            not isinstance(entity["device_group"], str) or not entity["device_group"]
        ):
            raise ConfigEntryError(
                f"Entity {entity['id']!r} field 'device_group' must be a "
                "non-empty string"
            )
        if entity["id"] in entity_ids:
            raise ConfigEntryError(
                f"Manifest contains duplicate entity id {entity['id']!r}"
            )
        entity_ids.add(entity["id"])
        platform = entity.get("platform")
        if not isinstance(platform, str) or platform not in _PLATFORMS:
            raise ConfigEntryError(
                f"Entity at index {index} has unsupported platform {platform!r}; "
                f"expected one of {', '.join(sorted(_PLATFORMS))}"
            )
        mode = entity.get("mode")
        valid_modes = _PLATFORM_MODES.get(platform)
        if mode is not None and (
            not isinstance(mode, str)
            or valid_modes is None
            or mode not in valid_modes
        ):
            expected_modes = (
                ", ".join(sorted(valid_modes))
                if valid_modes is not None
                else "no mode is supported"
            )
            raise ConfigEntryError(
                f"Entity {entity.get('id', index)!r} has invalid mode {mode!r} "
                f"for platform {platform!r}; expected {expected_modes}"
            )
        if platform == "light" and mode is None:
            raise ConfigEntryError(
                f"Entity {entity.get('id', index)!r} requires a light mode"
            )
        if platform == "light":
            if not isinstance(mode, str) or mode not in _LIGHT_MARKERS:
                raise ConfigEntryError(
                    f"Entity {entity['id']!r} requires a valid light mode"
                )
            required_markers = _LIGHT_MARKERS[mode]
        else:
            required_markers = _REQUIRED_MARKERS.get(platform, ())
        if platform == "sensor" and (
            "high_marker" in entity or "low_marker" in entity
        ):
            raise ConfigEntryError(
                f"Sensor {entity['id']!r}: high_marker/low_marker are no longer "
                "supported; use mode: word with state_marker set to the high byte"
            )
        missing_markers = [
            marker for marker in required_markers if not entity.get(marker)
        ]
        if missing_markers:
            raise ConfigEntryError(
                f"Entity {entity['id']!r} is missing required marker fields: "
                f"{', '.join(missing_markers)}"
            )
        if platform == "cover" and not all(
            entity.get(marker) for marker in ("up_marker", "down_marker")
        ):
            raise ConfigEntryError(
                f"Cover {entity['id']!r} requires up_marker and down_marker"
            )
        for field, marker in entity.items():
            if field.endswith("_marker") and marker is not None and (
                not isinstance(marker, str) or not marker
            ):
                raise ConfigEntryError(
                    f"Entity {entity['id']!r} field {field!r} must be a non-empty "
                    "string marker"
                )
        bit_fields = _bit_fields(entity)
        for field in bit_fields:
            marker = entity.get(field)
            if isinstance(marker, str) and not _BIT_MARKER_PATTERN.match(marker):
                raise ConfigEntryError(
                    f"Entity {entity['id']!r} field {field!r} must address a "
                    f"single bit such as IPM1:NE16.3, got {marker!r}"
                )
        for field, marker in entity.items():
            if field.endswith("_marker") or field == "marker":
                if isinstance(marker, str):
                    _validate_marker(
                        entity, field, marker, bit=field in bit_fields
                    )
        for field in (
            "scale",
            "offset",
            "temperature_scale",
            "temperature_offset",
            "min_temp",
            "max_temp",
            "temperature_step",
        ):
            value = entity.get(field)
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
            ):
                raise ConfigEntryError(
                    f"Entity {entity['id']!r} field {field!r} must be numeric"
                )
        location_id = entity.get("location_id")
        if location_id is not None and (
            not isinstance(location_id, str) or location_id not in location_ids
        ):
            raise ConfigEntryError(
                f"Entity {entity['id']!r} references unknown location_id "
                f"{location_id!r}"
            )
        if entity.get("scale", 1) == 0 or entity.get("temperature_scale", 1.0) <= 0:
            raise ConfigEntryError(
                f"Entity {entity['id']!r} scale must not be zero"
            )
        if platform == "number":
            default_minimum, default_maximum = {
                "byte": (0, 255),
                "signed_byte": (-128, 127),
                "word": (0, 65535),
                "signed_word": (-32768, 32767),
            }[entity.get("mode", "byte")]
            minimum = entity.get("min_value", default_minimum)
            maximum = entity.get("max_value", default_maximum)
            step = entity.get("step", 1)
            if any(
                isinstance(value, bool) or not isinstance(value, (int, float))
                for value in (minimum, maximum, step)
            ) or minimum >= maximum or step <= 0:
                raise ConfigEntryError(
                    f"Number {entity['id']!r} requires min_value < max_value "
                    "and a positive numeric step"
                )
        if platform == "cover":
            _validate_cover(entity)
        if platform == "climate":
            _validate_climate(entity)
        if platform == "light" and mode == "dimmer_tw":
            minimum = entity.get("min_kelvin", 2700)
            maximum = entity.get("max_kelvin", 6500)
            if (
                not isinstance(minimum, (int, float))
                or not isinstance(maximum, (int, float))
                or isinstance(minimum, bool)
                or isinstance(maximum, bool)
                or minimum >= maximum
            ):
                raise ConfigEntryError(
                    f"Light {entity['id']!r} requires min_kelvin below max_kelvin"
                )


def _validate_cover(entity: dict[str, Any]) -> None:
    """Check the ROLLO timings of a cover."""
    entity_id = entity["id"]
    for field in ("impulse_time_ms", "tilt_step_ms"):
        value = entity.get(field)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0
        ):
            raise ConfigEntryError(
                f"Cover {entity_id!r} field {field!r} must be a positive number "
                "of milliseconds"
            )
    impulse_time_ms = entity.get("impulse_time_ms")
    tilt_step_ms = entity.get("tilt_step_ms")
    if (
        impulse_time_ms is not None
        and tilt_step_ms is not None
        and tilt_step_ms >= impulse_time_ms
    ):
        raise ConfigEntryError(
            f"Cover {entity_id!r} tilt_step_ms must be shorter than "
            "impulse_time_ms, otherwise ROLLO latches the motor"
        )


def _validate_climate(entity: dict[str, Any]) -> None:
    """Check climate ranges fit the configured byte encoding."""
    entity_id = entity["id"]
    hvac_mode = entity.get("hvac_mode", "heat")
    if hvac_mode not in CLIMATE_HVAC_MODES:
        raise ConfigEntryError(
            f"Climate {entity_id!r} has invalid hvac_mode {hvac_mode!r}; "
            f"expected {', '.join(CLIMATE_HVAC_MODES)}"
        )
    minimum = entity.get("min_temp", 5)
    maximum = entity.get("max_temp", 35)
    step = entity.get("temperature_step", entity.get("temperature_scale", 1.0))
    if minimum >= maximum or step <= 0:
        raise ConfigEntryError(
            f"Climate {entity_id!r} requires min_temp < max_temp and a "
            "positive temperature_step"
        )
    mode = entity.get("mode", "signed_byte")
    scale = entity.get("temperature_scale", 1.0)
    offset = entity.get("temperature_offset", 0.0)
    for field, value in (("min_temp", minimum), ("max_temp", maximum)):
        try:
            encode_numeric(value, mode, scale, offset)
        except ValueError as err:
            raise ConfigEntryError(
                f"Climate {entity_id!r} {field} {value} cannot be encoded as "
                f"{mode} with temperature_scale {scale} and temperature_offset "
                f"{offset}"
            ) from err
