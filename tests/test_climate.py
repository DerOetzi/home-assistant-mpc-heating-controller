"""The room climate: mode as preset, automation as HVAC mode, comfort as setpoint."""

from __future__ import annotations

from heating_controller.const import DOMAIN
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers.entity_platform import DATA_DOMAIN_PLATFORM_ENTITIES
from test_coordinator import _hub_entry, _room_data, _seed_entities
from test_sensor import _register_stub_services

ENTITY_ID = "climate.wohnzimmer"


async def _setup(hass: HomeAssistant):
    _seed_entities(hass)
    _register_stub_services(hass)
    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    (room,) = entry.runtime_data.rooms.values()
    return room


async def _call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call(
        "climate", service, {"entity_id": ENTITY_ID, **data}, blocking=True
    )
    await hass.async_block_till_done()


async def test_unavailable_until_the_gate_opens(hass: HomeAssistant) -> None:
    """At HA start the comfort switches are not settled before the gate opens."""
    hass.set_state(CoreState.not_running)
    room = await _setup(hass)
    assert hass.states.get(ENTITY_ID).state == STATE_UNAVAILABLE

    await room.async_start()
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == "auto"
    assert state.attributes["temperature"] == room.normal_target_temperature_c
    assert state.attributes["preset_mode"] == room.normal_heat_mode.value
    assert (
        state.attributes["applied_target_temperature_c"]
        == room.mode_target_temperature_c
    )
    assert state.attributes["window_frost"] is False
    assert state.attributes["pv_boost"] is False


async def test_open_window_keeps_the_mode_and_setpoint(hass: HomeAssistant) -> None:
    room = await _setup(hass)
    before = hass.states.get(ENTITY_ID).attributes["temperature"]

    hass.states.async_set("binary_sensor.fenster_wohnzimmer", "on")
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == "auto"
    assert state.attributes["temperature"] == before
    assert state.attributes["preset_mode"] != "frost_protection"
    assert state.attributes["window_frost"] is True
    assert state.attributes[
        "applied_target_temperature_c"
    ] == room.state.determine_base_target_temperature(room.current_heat_mode)


async def test_preset_holds_the_mode_by_hand(hass: HomeAssistant) -> None:
    room = await _setup(hass)

    await _call(hass, "set_preset_mode", preset_mode="eco")

    state = hass.states.get(ENTITY_ID)
    assert state.attributes["preset_mode"] == "eco"
    assert state.state == "heat"
    assert room.is_automation_active is False


async def test_hvac_modes(hass: HomeAssistant) -> None:
    room = await _setup(hass)

    await _call(hass, "set_hvac_mode", hvac_mode="off")
    state = hass.states.get(ENTITY_ID)
    assert state.state == "off"
    assert state.attributes["preset_mode"] == "frost_protection"

    await _call(hass, "turn_on")
    state = hass.states.get(ENTITY_ID)
    assert state.state == "heat"
    assert state.attributes["preset_mode"] == "comfort"

    await _call(hass, "set_hvac_mode", hvac_mode="auto")
    assert hass.states.get(ENTITY_ID).state == "auto"
    assert room.is_automation_active is True


async def test_setpoint_sets_comfort_and_holds_it(hass: HomeAssistant) -> None:
    room = await _setup(hass)

    # The tests stub climate.set_temperature to record the TRV writes.
    entity = hass.data[DATA_DOMAIN_PLATFORM_ENTITIES][("climate", DOMAIN)][ENTITY_ID]
    await entity.async_set_temperature(temperature=23.5)
    await hass.async_block_till_done()

    state = hass.states.get(ENTITY_ID)
    assert state.state == "heat"
    assert state.attributes["preset_mode"] == "comfort"
    assert state.attributes["temperature"] == 23.5
    assert room.state.comfort_temperature_c == 23.5
    number = hass.states.get("number.wohnzimmer_comfort_temperature")
    assert float(number.state) == 23.5


async def test_room_climate_is_the_device_entity(hass: HomeAssistant) -> None:
    await _setup(hass)
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.runtime_data.rooms
    assert hass.states.get("select.wohnzimmer_heating_mode") is None
    assert hass.states.get("sensor.wohnzimmer_target_temperature") is None
    assert hass.states.get("sensor.wohnzimmer_base_temperature") is None
