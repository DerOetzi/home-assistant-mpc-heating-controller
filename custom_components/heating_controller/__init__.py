from __future__ import annotations

import logging

import probatio as vol
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import Platform
from homeassistant.core import (
    CALLBACK_TYPE,
    Event,
    HomeAssistant,
    ServiceCall,
    callback,
)
from homeassistant.helpers import (
    config_validation as cv,
)
from homeassistant.helpers import (
    device_registry as dr,
)
from homeassistant.helpers import (
    entity_registry as er,
)
from homeassistant.helpers import (
    target,
)
from homeassistant.helpers.service import async_register_admin_service

from . import frontend
from .const import (
    ATTR_CAPACITY_FACTOR,
    ATTR_RESET_GAINS,
    ATTR_UA_FACTOR,
    CONF_ROOM_NAME,
    CONF_TRVS,
    DOMAIN,
    HUB_MINOR_VERSION,
    HUB_VERSION,
    SERVICE_RECALIBRATE,
    SERVICE_UNBLOCK,
    SUBENTRY_TYPE_FLOW,
    SUBENTRY_TYPE_HOT_WATER,
    SUBENTRY_TYPE_ROOM,
)
from .controller.mpc.models.capacity import (
    MAX_LEARNED_CAPACITY_FACTOR,
    MIN_LEARNED_CAPACITY_FACTOR,
)
from .controller.mpc.models.loss import MAX_LEARNED_UA_FACTOR, MIN_LEARNED_UA_FACTOR
from .coordinator import HeatingRoomCoordinator
from .flow_device import FlowDevice
from .hot_water_device import HotWaterDevice
from .hub import HeatingHub
from .profiles import (
    DeviceProfile,
    TrvResolveError,
    async_get_profiles,
    resolve_trv,
)
from .store import (
    FlowGateStateStore,
    GainStore,
    HubStore,
    LearningFactorsStore,
    async_remove_setpoint_correction_store,
    async_remove_valve_curve_store,
)

_LOGGER = logging.getLogger(__name__)

__all__ = ["DOMAIN"]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_REMOVED_PLANNER_KEYS = frozenset(
    {
        "mpc_demand_hysteresis_pct",
        "mpc_hold_time_s",
        "mpc_hold_override_demand_pct",
        "mpc_max_demand_step_pct",
    }
)
# Minor version 3: the learner's tolerance is a constant.
_REMOVED_TARGET_BAND_KEY = "target_band_c"
_REMOVED_SETPOINT_MODE_KEY = "trv_setpoint_mode"
# Minor version 5: comfort and PV boost are switches of the integration.
_REMOVED_HELPER_KEYS = frozenset({"comfort_condition_entities", "pv_boost_entity"})
_REMOVED_ROOM_HELPER_KEY = "room_comfort_condition_entities"


RECALIBRATE_SCHEMA = vol.All(
    vol.Schema(
        {
            **cv.TARGET_SERVICE_FIELDS,
            vol.Optional(ATTR_UA_FACTOR): vol.All(
                vol.Coerce(float),
                vol.Range(min=MIN_LEARNED_UA_FACTOR, max=MAX_LEARNED_UA_FACTOR),
            ),
            vol.Optional(ATTR_CAPACITY_FACTOR): vol.All(
                vol.Coerce(float),
                vol.Range(
                    min=MIN_LEARNED_CAPACITY_FACTOR, max=MAX_LEARNED_CAPACITY_FACTOR
                ),
            ),
            vol.Optional(ATTR_RESET_GAINS): cv.boolean,
        }
    ),
    cv.has_at_least_one_key(
        ATTR_UA_FACTOR,
        ATTR_CAPACITY_FACTOR,
        ATTR_RESET_GAINS,
    ),
)

PLATFORMS = [
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SWITCH,
]

type HeatingConfigEntry = ConfigEntry[HeatingHub]


async def async_setup_entry(hass: HomeAssistant, entry: HeatingConfigEntry) -> bool:
    await frontend.async_setup(hass)

    profiles = await async_get_profiles(hass)
    hub = HeatingHub(hass, entry)
    await _async_setup_rooms(hass, entry, hub, profiles)
    await _async_setup_house_devices(hass, entry, hub)
    await hub.async_setup()
    entry.runtime_data = hub

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hub.async_start_gate()
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    entry.async_on_unload(_async_track_room_devices(hass, entry))

    _async_register_services(hass)

    return True


async def _async_setup_rooms(
    hass: HomeAssistant,
    entry: HeatingConfigEntry,
    hub: HeatingHub,
    profiles: tuple[DeviceProfile, ...],
) -> None:
    """One coordinator per enabled room; disabled rooms only by name."""
    rooms: dict[str, HeatingRoomCoordinator] = hass.data.setdefault(DOMAIN, {})
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_ROOM:
            continue
        if _room_device_disabled(hass, entry, subentry.subentry_id):
            hub.disabled_rooms[subentry.subentry_id] = subentry.data[CONF_ROOM_NAME]
            continue
        coordinator = await _async_setup_room(hass, entry, subentry, profiles)
        if coordinator is not None:
            rooms[subentry.subentry_id] = coordinator
            hub.add_room(coordinator)


async def _async_setup_house_devices(
    hass: HomeAssistant, entry: HeatingConfigEntry, hub: HeatingHub
) -> None:
    """The flow and hot-water devices, at most one each."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_TYPE_FLOW:
            hub.set_flow(FlowDevice(hass, hub, subentry))
        elif subentry.subentry_type == SUBENTRY_TYPE_HOT_WATER:
            hot_water = HotWaterDevice(hass, hub, subentry)
            await hot_water.async_setup()
            hub.set_hot_water(hot_water)


def _room_device_disabled(
    hass: HomeAssistant, entry: HeatingConfigEntry, room_id: str
) -> bool:
    return any(
        device.disabled and (DOMAIN, room_id) in device.identifiers
        for device in dr.async_entries_for_config_entry(
            dr.async_get(hass), entry.entry_id
        )
    )


@callback
def _async_track_room_devices(
    hass: HomeAssistant, entry: HeatingConfigEntry
) -> CALLBACK_TYPE:
    """Reload when a room's device is disabled or enabled.

    The registry only hides a disabled device's entities; the room's control
    and learning run in its coordinator, which setup leaves out.
    """

    @callback
    def _handle_device_update(event: Event[dr.EventDeviceRegistryUpdatedData]) -> None:
        if event.data["action"] != "update":
            return
        if "disabled_by" not in event.data["changes"]:
            return
        device = dr.async_get(hass).async_get(event.data["device_id"])
        if device is None:
            return
        if any(
            subentry.subentry_type == SUBENTRY_TYPE_ROOM
            and (DOMAIN, subentry.subentry_id) in device.identifiers
            for subentry in entry.subentries.values()
        ):
            hass.config_entries.async_schedule_reload(entry.entry_id)

    return hass.bus.async_listen(
        dr.EVENT_DEVICE_REGISTRY_UPDATED, _handle_device_update
    )


async def _async_setup_room(
    hass: HomeAssistant,
    entry: HeatingConfigEntry,
    subentry: ConfigSubentry,
    profiles: tuple[DeviceProfile, ...],
) -> HeatingRoomCoordinator | None:
    """Set up one room; a room that cannot bind its TRVs stays out."""
    try:
        trvs = [resolve_trv(hass, profiles, trv) for trv in subentry.data[CONF_TRVS]]
    except TrvResolveError as err:
        _LOGGER.error(
            "Room %s: %s; pick the TRV again through the room's reconfigure flow",
            subentry.data[CONF_ROOM_NAME],
            err,
        )
        return None
    coordinator = HeatingRoomCoordinator(
        hass, entry, subentry.subentry_id, {**entry.data, **subentry.data}, trvs
    )
    await coordinator.async_setup()
    return coordinator


async def _async_update_listener(
    hass: HomeAssistant, entry: HeatingConfigEntry
) -> None:
    """A changed hub or room reloads all rooms; a removed room drops its files."""
    hub: HeatingHub = entry.runtime_data
    room_names = {
        room_id: coordinator.room_name for room_id, coordinator in hub.rooms.items()
    } | hub.disabled_rooms
    for room_id, room_name in room_names.items():
        if room_id not in entry.subentries:
            await _async_remove_room_stores(hass, room_name, room_id)
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if entry.version < HUB_VERSION:
        _LOGGER.error(
            "Config entry %s has version %s, which is not supported any more. "
            "Remove it and add the room to the hub again",
            entry.title,
            entry.version,
        )
        return False
    if entry.minor_version < HUB_MINOR_VERSION:
        removed = set(_REMOVED_HELPER_KEYS)
        if entry.minor_version < 4:
            removed.add(_REMOVED_SETPOINT_MODE_KEY)
        if entry.minor_version < 3:
            removed.add(_REMOVED_TARGET_BAND_KEY)
        if entry.minor_version < 2:
            removed |= _REMOVED_PLANNER_KEYS
        for subentry in list(entry.subentries.values()):
            if _REMOVED_ROOM_HELPER_KEY in subentry.data:
                hass.config_entries.async_update_subentry(
                    entry,
                    subentry,
                    data={
                        key: value
                        for key, value in subentry.data.items()
                        if key != _REMOVED_ROOM_HELPER_KEY
                    },
                )
        data = {key: value for key, value in entry.data.items() if key not in removed}
        hass.config_entries.async_update_entry(
            entry, data=data, minor_version=HUB_MINOR_VERSION
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HeatingConfigEntry) -> bool:
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hub: HeatingHub = entry.runtime_data
        hub.async_unload()
        await hub.async_flush()
        for room_id, coordinator in hub.rooms.items():
            hass.data[DOMAIN].pop(room_id, None)
            coordinator.async_unload()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await HubStore(hass, entry.entry_id).async_remove()
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_ROOM:
            continue
        await _async_remove_room_stores(
            hass, subentry.data[CONF_ROOM_NAME], subentry.subentry_id
        )


async def _async_remove_room_stores(
    hass: HomeAssistant, room_name: str, room_id: str
) -> None:
    await LearningFactorsStore(hass, room_name, room_id).async_remove()
    await FlowGateStateStore(hass, room_name, room_id).async_remove()
    await async_remove_valve_curve_store(hass, room_name, room_id)
    await GainStore(hass, room_name, room_id).async_remove()
    await async_remove_setpoint_correction_store(hass, room_name, room_id)


def _referenced_coordinators(
    hass: HomeAssistant, call: ServiceCall
) -> list[HeatingRoomCoordinator]:
    entity_registry = er.async_get(hass)
    selected = target.async_extract_referenced_entity_ids(
        hass, target.TargetSelection(call.data)
    )

    room_ids: set[str] = set()
    for entity_id in selected.referenced | selected.indirectly_referenced:
        entity_entry = entity_registry.async_get(entity_id)
        if entity_entry is not None and entity_entry.config_subentry_id is not None:
            room_ids.add(entity_entry.config_subentry_id)

    coordinators: dict[str, HeatingRoomCoordinator] = hass.data.get(DOMAIN, {})
    return [coordinators[room_id] for room_id in room_ids if room_id in coordinators]


def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_UNBLOCK):
        return

    async def async_handle_unblock(call: ServiceCall) -> None:
        for coordinator in _referenced_coordinators(hass, call):
            await coordinator.async_unblock()

    async def async_handle_recalibrate(call: ServiceCall) -> None:
        for coordinator in _referenced_coordinators(hass, call):
            await coordinator.async_recalibrate(
                call.data.get(ATTR_UA_FACTOR),
                call.data.get(ATTR_CAPACITY_FACTOR),
                call.data.get(ATTR_RESET_GAINS, False),
            )

    hass.services.async_register(DOMAIN, SERVICE_UNBLOCK, async_handle_unblock)
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_RECALIBRATE,
        async_handle_recalibrate,
        schema=RECALIBRATE_SCHEMA,
    )
