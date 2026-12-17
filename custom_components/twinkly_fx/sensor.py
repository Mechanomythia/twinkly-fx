"""Sensor: the show The Button plays next (follows the Cycle)."""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    add([NextShowSensor(hass.data[DOMAIN]["picker"])])


class NextShowSensor(SensorEntity):
    _attr_has_entity_name = False
    _attr_name = "Twinkly FX next show"
    _attr_unique_id = "twinkly_fx_next_show"
    _attr_icon = "mdi:skip-next"
    _attr_should_poll = False

    def __init__(self, picker) -> None:
        self.picker = picker

    async def async_added_to_hass(self) -> None:
        self.picker.listeners.append(self.async_write_ha_state)
        self.async_on_remove(lambda: self.picker.listeners.remove(self.async_write_ha_state))

    @property
    def native_value(self) -> str | None:
        p = self.picker
        return p.name(p.next_show())

    @property
    def extra_state_attributes(self) -> dict:
        p = self.picker
        return {"mode": p.current_option, "show_id": p.next_show()}
