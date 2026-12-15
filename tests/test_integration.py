"""End-to-end tests: real HA instance against the stateful mock IPMS server."""

from __future__ import annotations

from datetime import timedelta

import pytest
from homeassistant.components.binary_sensor import DOMAIN as BINARY_SENSOR_DOMAIN
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN, SERVICE_PRESS
from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_PRESET_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    PRESET_COMFORT,
    PRESET_ECO,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
)
from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_RGB_COLOR,
    DOMAIN as LIGHT_DOMAIN,
)
from homeassistant.components.number import (
    ATTR_VALUE,
    DOMAIN as NUMBER_DOMAIN,
    SERVICE_SET_VALUE,
)
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_CLOSE_COVER,
    SERVICE_OPEN_COVER,
    SERVICE_STOP_COVER,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    floor_registry as fr,
)
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.isyglt_ipms.const import DOMAIN

from .conftest import entity_id_for
from .ipms_mock import MockIpmsServer


async def _poll(hass: HomeAssistant) -> None:
    """Fire the coordinator's scan timer and let the poll finish.

    The coordinator schedules on the loop clock up to two scan intervals
    ahead, so jump three seconds (this also expires optimistic holds).
    """
    seconds = 3
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    # Scheduled refreshes run as background tasks.
    await hass.async_block_till_done(wait_background_tasks=True)


def _state(hass: HomeAssistant, manifest_id: str):
    state = hass.states.get(entity_id_for(hass, manifest_id))
    assert state is not None
    return state


# --------------------------------------------------------------------- setup


async def test_setup_creates_entities_for_every_platform(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Every manifest entity plus the connectivity sensor is registered."""
    registry = er.async_get(hass)
    entries = er.async_entries_for_config_entry(registry, init_integration.entry_id)
    platforms = {entry.domain for entry in entries}
    assert platforms == {
        LIGHT_DOMAIN,
        SWITCH_DOMAIN,
        COVER_DOMAIN,
        BUTTON_DOMAIN,
        NUMBER_DOMAIN,
        CLIMATE_DOMAIN,
        "sensor",
        BINARY_SENSOR_DOMAIN,
    }
    # 16 manifest entities + master connectivity diagnostic
    assert len(entries) == 17


async def test_setup_reads_initial_state_from_pool(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """The first jsonpooldata poll is mapped to entity states."""
    assert _state(hass, "og_bad_sk4").state == STATE_ON

    spiegel = _state(hass, "og_bad_spiegel")
    assert spiegel.state == STATE_ON
    assert spiegel.attributes[ATTR_BRIGHTNESS] == 180

    tw = _state(hass, "eg_wz_tw")
    assert tw.attributes[ATTR_BRIGHTNESS] == 128
    assert tw.attributes[ATTR_COLOR_TEMP_KELVIN] == 2700

    assert _state(hass, "eg_wz_rgb").attributes[ATTR_RGB_COLOR] == (255, 0, 0)
    assert _state(hass, "eg_wz_rgbw").state == STATE_OFF
    assert _state(hass, "og_bad_whirlpool").state == STATE_OFF
    assert float(_state(hass, "og_bad_bwm_nachlauf").state) == 15
    assert float(_state(hass, "aussen_temp").state) == -10
    assert float(_state(hass, "aussen_lux").state) == 300
    assert _state(hass, "eg_wz_bwm").state == STATE_ON

    climate = _state(hass, "eg_wz_heizung")
    assert climate.attributes["current_temperature"] == 21
    assert climate.attributes[ATTR_TEMPERATURE] == 22
    assert climate.attributes[ATTR_PRESET_MODE] == PRESET_COMFORT
    assert climate.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING


async def test_setup_polls_all_state_markers_in_one_request(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Command-only markers are not polled; state markers are batched."""
    request = ipms_server.pool_requests[-1]
    markers = {item["masterMarker"]: item["valueType"] for item in request}
    assert markers["IPM1:NA64.1"] == "BIT"
    assert markers["IPM1:M56"] == "BYTE"
    assert markers["IPM1:NE64.1"] == "BIT"
    assert "IPM1:NE95.1" not in markers  # button command marker
    assert "IPM1:NE74.1" not in markers  # cover command marker
    assert all(item["length"] == 1 for item in request)


async def test_setup_creates_floors_areas_and_assigns_devices(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Manifest locations become HA floors/areas and devices are placed."""
    floors = fr.async_get(hass)
    areas = ar.async_get(hass)
    og = floors.async_get_floor_by_name("OG")
    eg = floors.async_get_floor_by_name("EG")
    assert og is not None and og.level == 1
    assert eg is not None and eg.level == 0

    bad = areas.async_get_area_by_name("Bad")
    wz = areas.async_get_area_by_name("Wohnzimmer")
    assert bad is not None and bad.floor_id == og.floor_id
    assert wz is not None and wz.floor_id == eg.floor_id
    assert bad.icon == "mdi:shower"

    entity = er.async_get(hass).async_get(entity_id_for(hass, "og_bad_sk4"))
    assert entity is not None
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device is not None and device.area_id == bad.id


async def test_device_group_creates_group_device(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """device_groups rules bundle matching entities into one device."""
    entity = er.async_get(hass).async_get(entity_id_for(hass, "eg_wz_heizung"))
    assert entity is not None
    device = dr.async_get(hass).async_get(entity.device_id)
    assert device is not None
    assert device.name == "Heizkreis Wohnzimmer"
    assert device.via_device_id is not None


async def test_setup_retries_when_ipms_unreachable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """An unreachable server leads to a setup retry, not a hard failure."""
    await ipms_server.stop()
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_setup_with_offline_master_loads_and_recovers(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """IPMS answering NO_LABELSET_DATA loads with the master offline.

    The server is reachable, so setup succeeds; entities stay unavailable
    until the master delivers data again.
    """
    ipms_server.master_offline = True
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.LOADED
    sk4 = _state(hass, "og_bad_sk4")
    assert sk4.state == STATE_UNAVAILABLE
    connectivity = hass.states.get(_connectivity_entity(hass))
    assert connectivity is not None and connectivity.state == STATE_OFF

    ipms_server.master_offline = False
    await _poll(hass)
    assert _state(hass, "og_bad_sk4").state == STATE_ON
    connectivity = hass.states.get(_connectivity_entity(hass))
    assert connectivity is not None and connectivity.state == STATE_ON


async def test_setup_fails_on_invalid_manifest(
    hass: HomeAssistant, config_entry: MockConfigEntry, config_dir
) -> None:
    """A broken manifest is a permanent configuration error."""
    (config_dir / "isyglt" / "anlage.yaml").write_text(
        "schema_version: 2\nmaster: {}\nentities: []\n", encoding="utf-8"
    )
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR


async def test_unload_entry(
    hass: HomeAssistant, init_integration: MockConfigEntry
) -> None:
    """Unloading removes runtime data and makes entities unavailable."""
    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED
    assert init_integration.entry_id not in hass.data.get(DOMAIN, {})
    assert _state(hass, "og_bad_sk4").state == STATE_UNAVAILABLE


# ------------------------------------------------------------------- polling


async def test_polling_picks_up_field_bus_changes(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Changes made on the bus show up after the next scan interval."""
    ipms_server.set_bit("IPM1:NA64.1", False)
    ipms_server.set_bit("IPM1:M198.7", False)
    ipms_server.write("IPM1:M56", 42)
    ipms_server.write("IPM1:NE31", 5)
    ipms_server.write("IPM1:NE50", 2)
    ipms_server.write("IPM1:NE51", 0)
    requests_before = len(ipms_server.pool_requests)

    await _poll(hass)

    assert len(ipms_server.pool_requests) == requests_before + 1
    assert _state(hass, "og_bad_sk4").state == STATE_OFF
    assert _state(hass, "eg_wz_bwm").state == STATE_OFF
    assert _state(hass, "og_bad_spiegel").attributes[ATTR_BRIGHTNESS] == 42
    assert float(_state(hass, "aussen_temp").state) == 5
    assert float(_state(hass, "aussen_lux").state) == 512


async def test_server_outage_marks_entities_unavailable_and_recovers(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """HTTP errors make entities unavailable until the server answers again."""
    ipms_server.http_status = 500
    await _poll(hass)
    assert _state(hass, "og_bad_sk4").state == STATE_UNAVAILABLE
    connectivity = hass.states.get(_connectivity_entity(hass))
    assert connectivity is not None and connectivity.state == STATE_OFF

    ipms_server.http_status = 200
    await _poll(hass)
    assert _state(hass, "og_bad_sk4").state == STATE_ON
    connectivity = hass.states.get(_connectivity_entity(hass))
    assert connectivity is not None and connectivity.state == STATE_ON


async def test_frozen_master_cycle_marks_master_offline(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """A master cycle counter that stops counting means the master is offline."""
    ipms_server.freeze_cycle = True
    for _ in range(3):
        await _poll(hass)
    assert _state(hass, "og_bad_sk4").state == STATE_ON

    await _poll(hass)
    sk4 = _state(hass, "og_bad_sk4")
    assert sk4.state == STATE_UNAVAILABLE
    connectivity = hass.states.get(_connectivity_entity(hass))
    assert connectivity is not None and connectivity.state == STATE_OFF

    ipms_server.freeze_cycle = False
    await _poll(hass)
    assert _state(hass, "og_bad_sk4").state == STATE_ON


async def test_enable_and_fault_markers_lock_entity(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """enable_marker=0 or fault_marker=1 make the entity unavailable."""
    ipms_server.set_bit("IPM1:NE64.1", False)
    await _poll(hass)
    assert _state(hass, "og_bad_spiegel").state == STATE_UNAVAILABLE

    ipms_server.set_bit("IPM1:NE64.1", True)
    ipms_server.set_bit("IPM1:NE64.2", True)
    await _poll(hass)
    assert _state(hass, "og_bad_spiegel").state == STATE_UNAVAILABLE

    ipms_server.set_bit("IPM1:NE64.2", False)
    await _poll(hass)
    assert _state(hass, "og_bad_spiegel").state == STATE_ON


def _connectivity_entity(hass: HomeAssistant) -> str:
    registry = er.async_get(hass)
    return next(
        entry.entity_id
        for entry in registry.entities.values()
        if entry.platform == DOMAIN and entry.unique_id.endswith("|connectivity")
    )


# ------------------------------------------------------------------ commands


async def test_bit_light_turn_off_and_on(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Bit lights send SET/CLR_BIT_SWITCH to the command marker."""
    entity_id = entity_id_for(hass, "og_bad_sk4")
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.commands_for("IPM1:NA64.1") == [("CLR_BIT_SWITCH", 0)]
    assert ipms_server.read("IPM1:NA64.1") == 0
    assert hass.states.get(entity_id).state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.commands_for("IPM1:NA64.1")[-1] == ("SET_BIT_SWITCH", 1)
    assert hass.states.get(entity_id).state == STATE_ON


async def test_commands_carry_increasing_ids(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Every ajaxcmdproxy request uses a fresh, increasing ID."""
    entity_id = entity_id_for(hass, "og_bad_whirlpool")
    for service in (SERVICE_TURN_ON, SERVICE_TURN_OFF):
        await hass.services.async_call(
            SWITCH_DOMAIN, service, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    ids = [int(command.command_id) for command in ipms_server.commands]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)


async def test_dimmer_turn_off_and_restore_brightness(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Dimmers write 0 on off and restore the last brightness on on."""
    entity_id = entity_id_for(hass, "og_bad_spiegel")
    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.read("IPM1:M56") == 0
    assert hass.states.get(entity_id).state == STATE_OFF

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.read("IPM1:M56") == 180

    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, ATTR_BRIGHTNESS: 77},
        blocking=True,
    )
    assert ipms_server.commands_for("IPM1:M56")[-1] == ("WRITE_BYTE", 77)
    assert hass.states.get(entity_id).attributes[ATTR_BRIGHTNESS] == 77


async def test_tunable_white_writes_scaled_color_temperature(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Kelvin values are mapped linearly onto the 0..255 TW byte."""
    entity_id = entity_id_for(hass, "eg_wz_tw")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, ATTR_COLOR_TEMP_KELVIN: 6500},
        blocking=True,
    )
    assert ipms_server.read("IPM1:M33") == 255
    assert hass.states.get(entity_id).attributes[ATTR_COLOR_TEMP_KELVIN] == 6500


async def test_rgb_light_writes_each_channel(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """RGB lights write one byte per colour channel."""
    entity_id = entity_id_for(hass, "eg_wz_rgb")
    await hass.services.async_call(
        LIGHT_DOMAIN,
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: entity_id, ATTR_RGB_COLOR: (10, 20, 30)},
        blocking=True,
    )
    assert [ipms_server.read(f"IPM1:M{n}") for n in (38, 39, 40)] == [10, 20, 30]

    await hass.services.async_call(
        LIGHT_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert [ipms_server.read(f"IPM1:M{n}") for n in (38, 39, 40)] == [0, 0, 0]
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_switch_only_changes_its_own_bit(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Writing bit .2 must not touch other bits of the same byte."""
    ipms_server.state["IPM1:M49"] = 0b1000_0001
    entity_id = entity_id_for(hass, "og_bad_whirlpool")
    await hass.services.async_call(
        SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.state["IPM1:M49"] == 0b1000_0011
    assert hass.states.get(entity_id).state == STATE_ON


async def test_button_press_pulses_set_then_clear(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Buttons pulse their command marker and leave it cleared."""
    entity_id = entity_id_for(hass, "eg_zentral_aus")
    await hass.services.async_call(
        BUTTON_DOMAIN, SERVICE_PRESS, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.commands_for("IPM1:NE95.1") == [
        ("SET_BIT_SWITCH", 1),
        ("CLR_BIT_SWITCH", 0),
    ]
    assert ipms_server.read("IPM1:NE95.1") == 0


async def test_cover_open_close_and_stop(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Covers pulse up/down, and stop pulses the currently moving direction."""
    entity_id = entity_id_for(hass, "eg_wz_leinwand")
    await hass.services.async_call(
        COVER_DOMAIN, SERVICE_OPEN_COVER, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    # VALUE carries the bit mask (.2 -> 2) so virtual masters work too.
    assert ipms_server.commands_for("IPM1:NE73.2") == [
        ("SET_BIT_SWITCH", 2),
        ("CLR_BIT_SWITCH", 0),
    ]

    # Bus reports "moving down"; stop must pulse the down marker.
    ipms_server.set_bit("IPM1:NA73.1", True)
    await _poll(hass)
    assert hass.states.get(entity_id).state == "closing"
    await hass.services.async_call(
        COVER_DOMAIN, SERVICE_STOP_COVER, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert ipms_server.commands_for("IPM1:NE73.1") == [
        ("SET_BIT_SWITCH", 1),
        ("CLR_BIT_SWITCH", 0),
    ]

    await hass.services.async_call(
        COVER_DOMAIN, SERVICE_CLOSE_COVER, {ATTR_ENTITY_ID: entity_id}, blocking=True
    )
    assert len(ipms_server.commands_for("IPM1:NE73.1")) == 4


async def test_number_set_value(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Byte numbers write WRITE_BYTE with the raw value."""
    entity_id = entity_id_for(hass, "og_bad_bwm_nachlauf")
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 60},
        blocking=True,
    )
    assert ipms_server.commands_for("IPM1:M101") == [("WRITE_BYTE", 60)]
    await _poll(hass)
    assert float(hass.states.get(entity_id).state) == 60


async def test_climate_set_temperature_and_preset(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Target temperature and comfort preset are written to the bus."""
    entity_id = entity_id_for(hass, "eg_wz_heizung")
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        {ATTR_ENTITY_ID: entity_id, ATTR_TEMPERATURE: 19},
        blocking=True,
    )
    assert ipms_server.read("IPM1:M92") == 19

    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_PRESET_MODE,
        {ATTR_ENTITY_ID: entity_id, ATTR_PRESET_MODE: PRESET_ECO},
        blocking=True,
    )
    assert ipms_server.read("IPM1:NE1.1") == 0
    state = hass.states.get(entity_id)
    assert state.attributes[ATTR_TEMPERATURE] == 19
    assert state.attributes[ATTR_PRESET_MODE] == PRESET_ECO


async def test_rejected_command_raises_and_keeps_polled_state(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """A COMM_ERROR proxy answer surfaces as an error; no optimistic state stays."""
    ipms_server.reject_commands = True
    entity_id = entity_id_for(hass, "og_bad_whirlpool")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF
    assert ipms_server.read("IPM1:M49.2") == 0


async def test_master_rejecting_command_raises(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """$PROXY_RESPONSE$ OK with a master result other than 1 is an error."""
    ipms_server.master_rejects_commands = True
    entity_id = entity_id_for(hass, "og_bad_whirlpool")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: entity_id}, blocking=True
        )
    await hass.async_block_till_done()
    assert hass.states.get(entity_id).state == STATE_OFF


async def test_word_number_polls_and_writes_word(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    ipms_server: MockIpmsServer,
) -> None:
    """Word numbers read WORD (Mn high, Mn+1 low) and write WRITE_WORD."""
    request = ipms_server.pool_requests[-1]
    markers = {item["masterMarker"]: item["valueType"] for item in request}
    assert markers["IPM1:M120"] == "WORD"
    assert float(_state(hass, "eg_wz_rollo_laufzeit").state) == 300

    entity_id = entity_id_for(hass, "eg_wz_rollo_laufzeit")
    await hass.services.async_call(
        NUMBER_DOMAIN,
        SERVICE_SET_VALUE,
        {ATTR_ENTITY_ID: entity_id, ATTR_VALUE: 1000},
        blocking=True,
    )
    assert ipms_server.commands_for("IPM1:M120") == [("WRITE_WORD", 1000)]
    assert ipms_server.read("IPM1:M120") == 3
    assert ipms_server.read("IPM1:M121") == 232
    await _poll(hass)
    assert float(_state(hass, "eg_wz_rollo_laufzeit").state) == 1000
