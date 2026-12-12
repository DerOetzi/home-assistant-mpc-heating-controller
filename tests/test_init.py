import probatio as vol
import pytest
from heating_controller.const import DOMAIN, HeatMode
from heating_controller.controller.mpc.types import LearningFactors
from heating_controller.store import LearningFactorsStore
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockUser
from test_coordinator import (
    ENTRY_DATA,
    TRV_EMITTER,
    _hub_entry,
    _room_data,
    _seed_entities,
)


async def test_setup_entry_registers_service_and_entities(hass: HomeAssistant) -> None:
    _seed_entities(hass)

    async def climate_handler(call: ServiceCall) -> None:
        pass

    async def switch_handler(call: ServiceCall) -> None:
        pass

    hass.services.async_register("climate", "set_temperature", climate_handler)
    hass.services.async_register("switch", "turn_on", switch_handler)
    hass.services.async_register("switch", "turn_off", switch_handler)

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.services.has_service(DOMAIN, "unblock")
    assert hass.states.get("select.wohnzimmer_heating_mode") is not None
    assert hass.states.get("button.wohnzimmer_unblock") is not None

    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.async_set_manual_heat_mode(HeatMode.ECO)
    assert coordinator.is_automation_active is False

    await hass.services.async_call(
        DOMAIN,
        "unblock",
        {"entity_id": "button.wohnzimmer_unblock"},
        blocking=True,
    )
    assert coordinator.is_automation_active is True

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_heating_mode_unavailable_until_the_room_runs(
    hass: HomeAssistant,
) -> None:
    _seed_entities(hass)

    async def handler(call: ServiceCall) -> None:
        pass

    hass.services.async_register("climate", "set_temperature", handler)
    hass.services.async_register("switch", "turn_on", handler)
    hass.services.async_register("switch", "turn_off", handler)
    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator = hass.data[DOMAIN][entry.entry_id]

    coordinator.running = False
    coordinator._notify_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("select.wohnzimmer_heating_mode").state == "unavailable"

    coordinator.running = True
    coordinator._notify_listeners()
    await hass.async_block_till_done()
    assert hass.states.get("select.wohnzimmer_heating_mode").state != "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_remove_entry_deletes_learning_factors_store(hass: HomeAssistant) -> None:
    _seed_entities(hass)

    async def climate_handler(call: ServiceCall) -> None:
        pass

    async def switch_handler(call: ServiceCall) -> None:
        pass

    hass.services.async_register("climate", "set_temperature", climate_handler)
    hass.services.async_register("switch", "turn_on", switch_handler)
    hass.services.async_register("switch", "turn_off", switch_handler)

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][entry.entry_id]
    from heating_controller.controller.mpc.types import LearningFactors

    await coordinator.persistence.factors.async_save(
        LearningFactors(ua_factor=1.1, capacity_factor=1.2)
    )
    assert await coordinator.persistence.factors.async_load() is not None

    assert await hass.config_entries.async_remove(entry.entry_id)

    from heating_controller.store import LearningFactorsStore

    leftover_store = LearningFactorsStore(hass, ENTRY_DATA["room_name"], entry.entry_id)
    assert await leftover_store.async_load() is None

    from heating_controller.store import FlowGateStateStore

    leftover_gate_store = FlowGateStateStore(
        hass, ENTRY_DATA["room_name"], entry.entry_id
    )
    assert await leftover_gate_store.async_load() is None


async def _setup_room(hass: HomeAssistant) -> MockConfigEntry:
    _seed_entities(hass)

    async def handler(call: ServiceCall) -> None:
        pass

    hass.services.async_register("climate", "set_temperature", handler)
    hass.services.async_register("switch", "turn_on", handler)
    hass.services.async_register("switch", "turn_off", handler)

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_recalibrate_sets_both_factors_and_persists_them(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]

    await hass.services.async_call(
        DOMAIN,
        "recalibrate",
        {
            "entity_id": "button.wohnzimmer_unblock",
            "ua_factor": 1.2,
            "capacity_factor": 0.8,
        },
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert coordinator.mpc.learned_ua_factor == 1.2
    assert coordinator.mpc.learned_capacity_factor == 0.8
    persisted = await coordinator.persistence.factors.async_load()
    assert (persisted.ua_factor, persisted.capacity_factor) == (1.2, 0.8)

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recalibrate_keeps_a_factor_that_is_left_out(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.mpc.recalibrate_learning_factors(
        LearningFactors(ua_factor=0.9, capacity_factor=1.3)
    )

    await hass.services.async_call(
        DOMAIN,
        "recalibrate",
        {"entity_id": "button.wohnzimmer_unblock", "ua_factor": 1.0},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert coordinator.mpc.learned_ua_factor == 1.0
    assert coordinator.mpc.learned_capacity_factor == 1.3

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recalibrate_resets_gains_and_keeps_the_factors(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.mpc.recalibrate_learning_factors(
        LearningFactors(ua_factor=0.9, capacity_factor=1.3)
    )
    gains = coordinator.mpc.gain_model
    gains.add_night_point(14.0, 230.0, 6.0, 20.0)

    await hass.services.async_call(
        DOMAIN,
        "recalibrate",
        {"entity_id": "button.wohnzimmer_unblock", "reset_gains": True},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )

    assert gains.night_points == 0
    assert coordinator.mpc.learned_ua_factor == 0.9
    assert coordinator.mpc.learned_capacity_factor == 1.3
    persisted = await coordinator.persistence.gains.async_load()
    assert persisted["night"] is None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_migration_drops_the_planner_options_and_target_band(
    hass: HomeAssistant,
) -> None:
    from heating_controller import async_migrate_entry

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "mpc_hold_time_s": 300.0,
            "target_band_c": 0.1,
            "trv_setpoint_mode": "relative",
        },
    )

    assert await async_migrate_entry(hass, entry)

    assert "mpc_hold_time_s" not in entry.data
    assert "target_band_c" not in entry.data
    assert "trv_setpoint_mode" not in entry.data
    assert entry.minor_version == 5


async def test_migration_from_minor_version_3_drops_the_setpoint_mode(
    hass: HomeAssistant,
) -> None:
    from heating_controller import async_migrate_entry

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "trv_setpoint_mode": "relative"}, minor_version=3
    )

    assert await async_migrate_entry(hass, entry)

    assert "trv_setpoint_mode" not in entry.data
    assert entry.minor_version == 5


async def test_migration_from_minor_version_2_drops_the_target_band(
    hass: HomeAssistant,
) -> None:
    from heating_controller import async_migrate_entry

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "target_band_c": 0.1}, minor_version=2
    )

    assert await async_migrate_entry(hass, entry)

    assert "target_band_c" not in entry.data
    assert entry.minor_version == 5


async def test_migration_from_minor_version_4_drops_the_helper_entities(
    hass: HomeAssistant,
) -> None:
    from heating_controller import async_migrate_entry

    entry = _hub_entry(_room_data(hass))
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(
        entry,
        data={
            **entry.data,
            "comfort_condition_entities": ["input_boolean.comfort"],
            "pv_boost_entity": "binary_sensor.pv_surplus",
        },
        minor_version=4,
    )
    subentry = entry.subentries[entry.entry_id]
    hass.config_entries.async_update_subentry(
        entry,
        subentry,
        data={
            **subentry.data,
            "room_comfort_condition_entities": ["input_boolean.guest"],
        },
    )

    assert await async_migrate_entry(hass, entry)

    assert "comfort_condition_entities" not in entry.data
    assert "pv_boost_entity" not in entry.data
    room = entry.subentries[entry.entry_id].data
    assert "room_comfort_condition_entities" not in room
    assert room["room_name"] == subentry.data["room_name"]
    assert entry.minor_version == 5


async def test_recalibrate_rejects_disturbance(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "recalibrate",
            {
                "entity_id": "button.wohnzimmer_unblock",
                "ua_factor": 1.0,
                "disturbance_w": 0,
            },
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recalibrate_needs_at_least_one_factor(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "recalibrate",
            {"entity_id": "button.wohnzimmer_unblock"},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recalibrate_rejects_a_factor_out_of_range(
    hass: HomeAssistant, hass_admin_user: MockUser
) -> None:
    entry = await _setup_room(hass)

    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN,
            "recalibrate",
            {"entity_id": "button.wohnzimmer_unblock", "ua_factor": 2.5},
            blocking=True,
            context=Context(user_id=hass_admin_user.id),
        )

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_recalibrate_is_admin_only(
    hass: HomeAssistant, hass_read_only_user: MockUser
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]

    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            "recalibrate",
            {"entity_id": "button.wohnzimmer_unblock", "ua_factor": 1.5},
            blocking=True,
            context=Context(user_id=hass_read_only_user.id),
        )

    assert coordinator.mpc.learned_ua_factor == 1.0

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removing_a_room_drops_its_stores_and_keeps_the_hub(
    hass: HomeAssistant,
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.persistence.factors.async_save(
        LearningFactors(ua_factor=0.8, capacity_factor=1.0)
    )

    hass.config_entries.async_remove_subentry(entry, entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.entry_id not in hass.data[DOMAIN]
    assert _not_running(hass, "select.wohnzimmer_heating_mode")
    leftover = LearningFactorsStore(hass, ENTRY_DATA["room_name"], entry.entry_id)
    assert await leftover.async_load() is None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_room_whose_trv_is_gone_stays_out(hass: HomeAssistant) -> None:
    _register_noop_services(hass)
    _seed_entities(hass)
    entry = _hub_entry({**ENTRY_DATA, "trvs": [{"device_id": "gone", **TRV_EMITTER}]})
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.entry_id not in hass.data[DOMAIN]

    assert await hass.config_entries.async_unload(entry.entry_id)


def _not_running(hass: HomeAssistant, entity_id: str) -> bool:
    """No entity behind the id: no state, or only the registry's placeholder."""
    state = hass.states.get(entity_id)
    return state is None or bool(state.attributes.get("restored"))


async def _set_room_device_disabled(
    hass: HomeAssistant, entry: MockConfigEntry, disabled: bool
) -> None:
    registry = dr.async_get(hass)
    device = registry.async_get_device_by_identifier(
        (DOMAIN, entry.entry_id), entry.entry_id
    )
    assert device is not None
    registry.async_update_device(
        device.id, disabled_by=dr.DeviceEntryDisabler.USER if disabled else None
    )
    await hass.async_block_till_done()


async def test_disabling_a_room_device_takes_the_room_out_and_keeps_its_data(
    hass: HomeAssistant,
) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.persistence.factors.async_save(
        LearningFactors(ua_factor=0.8, capacity_factor=1.0)
    )

    await _set_room_device_disabled(hass, entry, True)

    assert entry.state is ConfigEntryState.LOADED
    assert entry.entry_id not in hass.data[DOMAIN]
    assert entry.runtime_data.rooms == {}
    assert _not_running(hass, "select.wohnzimmer_heating_mode")
    kept = LearningFactorsStore(hass, ENTRY_DATA["room_name"], entry.entry_id)
    assert await kept.async_load() is not None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_disabled_room_is_no_lead_room(hass: HomeAssistant) -> None:
    _register_noop_services(hass)
    _seed_entities(hass)
    entry = _hub_entry(
        {**_room_data(hass), "lead_heating_limit": True, "lead_flow": True}
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    hold = hass.states.get("sensor.heizung_lead_rooms_hold_flow_temperature")
    assert hold.attributes["rooms"] == ["Wohnzimmer"]

    await _set_room_device_disabled(hass, entry, True)

    hold = hass.states.get("sensor.heizung_lead_rooms_hold_flow_temperature")
    assert hold.attributes["rooms"] == []

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_enabling_a_room_device_brings_the_room_back(
    hass: HomeAssistant,
) -> None:
    entry = await _setup_room(hass)
    await _set_room_device_disabled(hass, entry, True)
    assert entry.entry_id not in hass.data[DOMAIN]

    await _set_room_device_disabled(hass, entry, False)

    assert entry.entry_id in hass.data[DOMAIN]
    assert entry.runtime_data.disabled_rooms == {}

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_disabled_room_stays_out_after_a_restart(hass: HomeAssistant) -> None:
    entry = await _setup_room(hass)
    await _set_room_device_disabled(hass, entry, True)

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.entry_id not in hass.data[DOMAIN]

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removing_a_disabled_room_drops_its_stores(hass: HomeAssistant) -> None:
    entry = await _setup_room(hass)
    coordinator = hass.data[DOMAIN][entry.entry_id]
    await coordinator.persistence.factors.async_save(
        LearningFactors(ua_factor=0.8, capacity_factor=1.0)
    )
    await _set_room_device_disabled(hass, entry, True)

    hass.config_entries.async_remove_subentry(entry, entry.entry_id)
    await hass.async_block_till_done()

    leftover = LearningFactorsStore(hass, ENTRY_DATA["room_name"], entry.entry_id)
    assert await leftover.async_load() is None

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_hub_reports_the_lead_rooms(hass: HomeAssistant) -> None:
    _register_noop_services(hass)
    _seed_entities(hass)
    hass.states.async_set("sensor.flow_curve", "36.0")
    entry = _hub_entry(
        {
            **_room_data(hass),
            "lead_heating_limit": True,
            "lead_flow": True,
            "flow_curve_entity": "sensor.flow_curve",
        }
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    coordinator = hass.data[DOMAIN][entry.entry_id]
    hold_c = coordinator.normal_gated_hold_flow_temperature_c
    assert hold_c is not None

    hold = hass.states.get("sensor.heizung_lead_rooms_hold_flow_temperature")
    assert float(hold.state) == round(hold_c, 1)
    assert hold.attributes["room"] == "Wohnzimmer"
    assert hold.attributes["rooms"] == ["Wohnzimmer"]
    assert hass.states.get("sensor.heizung_lead_rooms_minimum_flow_temperature") is None

    demand = hass.states.get("binary_sensor.heizung_lead_rooms_heating_demand")
    assert demand.state == ("on" if round(hold_c, 1) >= 30.0 else "off")

    reserve = hass.states.get("sensor.heizung_flow_reserve_hold")
    if round(hold_c, 1) > 0:
        assert float(reserve.state) == round(36.0 - round(hold_c, 1), 1)

    hass.states.async_set("input_number.flow_threshold", "unavailable")
    await hass.async_block_till_done()
    demand = hass.states.get("binary_sensor.heizung_lead_rooms_heating_demand")
    assert demand.state == "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_hub_without_lead_rooms_reports_nothing(hass: HomeAssistant) -> None:
    entry = await _setup_room(hass)

    hold = hass.states.get("sensor.heizung_lead_rooms_hold_flow_temperature")
    assert hold.state == "unknown"
    assert hold.attributes["rooms"] == []
    demand = hass.states.get("binary_sensor.heizung_lead_rooms_heating_demand")
    assert demand.state == "unavailable"
    assert hass.states.get("sensor.heizung_flow_reserve_hold") is None

    assert await hass.config_entries.async_unload(entry.entry_id)


def _register_noop_services(hass: HomeAssistant) -> None:
    async def handler(call: ServiceCall) -> None:
        pass

    hass.services.async_register("climate", "set_temperature", handler)
    hass.services.async_register("switch", "turn_on", handler)
    hass.services.async_register("switch", "turn_off", handler)
