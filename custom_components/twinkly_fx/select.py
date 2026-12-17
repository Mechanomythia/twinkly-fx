"""Select entity: which show The Button plays (Cycle, or one show)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, add: AddEntitiesCallback) -> None:
    add([ShowSelect(hass.data[DOMAIN]["picker"])])


class ShowSelect(SelectEntity):
    _attr_has_entity_name = False
    _attr_name = "Twinkly FX show"
    _attr_unique_id = "twinkly_fx_show_select"
    _attr_icon = "mdi:playlist-music"
    _attr_should_poll = False

    def __init__(self, picker) -> None:
        self.picker = picker

    async def async_added_to_hass(self) -> None:
        self.picker.listeners.append(self.async_write_ha_state)
        self.async_on_remove(lambda: self.picker.listeners.remove(self.async_write_ha_state))

    @property
    def options(self) -> list[str]:
        return self.picker.options()

    @property
    def current_option(self) -> str:
        return self.picker.current_option

    @property
    def extra_state_attributes(self) -> dict:
        p = self.picker
        return {"next_show": p.name(p.next_show()), "cycle": [p.name(s) for s in p.order()]}

    async def async_select_option(self, option: str) -> None:
        await self.picker.select(option)
