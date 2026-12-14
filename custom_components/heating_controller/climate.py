"""One climate entity per room: temperature, setpoint, mode and automation.

The room's mode is the preset. The HVAC mode tells automation from hand:
auto lets the comfort conditions choose, heat holds comfort, off holds
frost protection. A setpoint is the comfort temperature, held by hand.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    COMFORT_TEMPERATURE_MAX_C,
    COMFORT_TEMPERATURE_MIN_C,
    COMFORT_TEMPERATURE_STEP_C,
    CONF_BOOST_ENABLED,
    CONF_WINDOW_CONTACT_ENTITIES,
    DOMAIN,
    HeatMode,
)
from .controller.mpc.results import RoomMpcError
from .coordinator import HeatingRoomCoordinator
from .entity import HeatingControllerEntity, async_add_room_entities

_MANUAL_MODES = {
    HVACMode.HEAT: HeatMode.COMFORT,
    HVACMode.OFF: HeatMode.FROST_PROTECTION,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_room_entities(
        entry,
        async_add_entities,
        lambda coordinator: [RoomClimate(coordinator)],
    )


class RoomClimate(HeatingControllerEntity, ClimateEntity):
    # The room's main entity: it takes the device's name.
    _attr_name = None
    _attr_translation_key = "room_climate"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_min_temp = COMFORT_TEMPERATURE_MIN_C
    _attr_max_temp = COMFORT_TEMPERATURE_MAX_C
    _attr_target_temperature_step = COMFORT_TEMPERATURE_STEP_C
    # Configuration, not state: the card reads them, the recorder need not.
    _unrecorded_attributes = frozenset(
        {"window_contact_entities", "comfort_condition_entities"}
    )
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: HeatingRoomCoordinator) -> None:
        super().__init__(coordinator, "room_climate")
        self._attr_hvac_modes = [HVACMode.AUTO, HVACMode.HEAT, HVACMode.OFF]
        presets = [HeatMode.COMFORT.value, HeatMode.ECO.value]
        if coordinator.data.get(CONF_BOOST_ENABLED):
            presets.append(HeatMode.BOOST.value)
        presets.append(HeatMode.FROST_PROTECTION.value)
        self._attr_preset_modes = presets

    @property
    def available(self) -> bool:
        # Before the start the comfort switches are unread and the mode
        # would show the eco default.
        return self._coordinator.running

    @property
    def native_current_temperature(self) -> float | None:
        result = self._coordinator.mpc.get_room_temperature()
        return None if isinstance(result, RoomMpcError) else result.temperature_c

    @property
    def native_target_temperature(self) -> float | None:
        """The setpoint of the room's mode; an open window does not change it."""
        return self._coordinator.normal_target_temperature_c

    @property
    def preset_mode(self) -> str:
        return self._coordinator.state.current_heat_mode.value

    @property
    def hvac_mode(self) -> HVACMode:
        if self._coordinator.is_automation_active:
            return HVACMode.AUTO
        if self._coordinator.state.current_heat_mode is HeatMode.FROST_PROTECTION:
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self) -> HVACAction:
        if not self._coordinator.trv_active:
            return HVACAction.IDLE
        demand = self._coordinator.room_demand_pct
        return HVACAction.HEATING if demand else HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._coordinator.state
        return {
            # What the TRVs get: frost protection while a window is open.
            "applied_target_temperature_c": self._coordinator.mode_target_temperature_c,
            "window_frost": state.should_force_frost_protection(
                self._coordinator.blocked
            ),
            "pv_boost": state.is_pv_boost_applied,
            "window_contact_entities": list(
                self._coordinator.data.get(CONF_WINDOW_CONTACT_ENTITIES, [])
            ),
            # The room's own comfort switch; the card shows it as a toggle.
            "comfort_condition_entities": self._room_comfort_switches(),
        }

    def _room_comfort_switches(self) -> list[str]:
        if not self._coordinator.has_room_comfort_switch:
            return []
        entity_id = er.async_get(self.hass).async_get_entity_id(
            "switch", DOMAIN, f"{self._coordinator.room_id}_comfort"
        )
        return [entity_id] if entity_id else []

    async def async_set_temperature(self, **kwargs: Any) -> None:
        await self._coordinator.async_set_manual_comfort_temperature(
            float(kwargs[ATTR_TEMPERATURE])
        )

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._coordinator.async_set_manual_heat_mode(HeatMode(preset_mode))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode is HVACMode.AUTO:
            await self._coordinator.async_unblock()
            return
        await self._coordinator.async_set_manual_heat_mode(_MANUAL_MODES[hvac_mode])
