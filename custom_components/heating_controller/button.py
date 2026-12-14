from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import (
    FlowEntity,
    HotWaterEntity,
    async_add_flow_entities,
    async_add_hot_water_entities,
)
from .flow_device import FlowDevice
from .hot_water_device import HotWaterDevice


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_hot_water_entities(
        entry,
        async_add_entities,
        lambda hot_water: (
            [LegionellaStartButton(hot_water)] if hot_water.legionella_enabled else []
        ),
    )
    async_add_flow_entities(
        entry,
        async_add_entities,
        lambda flow: [FlowFeedbackResetButton(flow)],
    )


class FlowFeedbackResetButton(FlowEntity, ButtonEntity):
    """Set the feedback back to zero."""

    _attr_translation_key = "flow_feedback_reset"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:restore"

    def __init__(self, flow: FlowDevice) -> None:
        super().__init__(flow, "flow_feedback_reset")

    async def async_press(self) -> None:
        self._flow.reset_feedback()


class LegionellaStartButton(HotWaterEntity, ButtonEntity):
    """Start a legionella cycle now, regardless of schedule and forecast."""

    _attr_translation_key = "legionella_start"
    _attr_icon = "mdi:bacteria-outline"

    def __init__(self, hot_water: HotWaterDevice) -> None:
        super().__init__(hot_water, "legionella_start")

    async def async_press(self) -> None:
        self._hot_water.start_legionella()
