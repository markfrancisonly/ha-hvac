"""HVAC: whole-house heating and cooling."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import PLATFORMS
from .control import Control
from .frontend import async_register_card
from .house import House

type HvacConfigEntry = ConfigEntry[House]


async def async_setup_entry(hass: HomeAssistant, entry: HvacConfigEntry) -> bool:
    """Set up the house from its config entry; zones are its subentries."""
    await async_register_card(hass)
    house = House(hass, entry)
    house.control = Control(hass, house)
    entry.runtime_data = house
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    house.async_start()
    house.control.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    return True


async def _async_reload(hass: HomeAssistant, entry: HvacConfigEntry) -> None:
    """A changed setting or zone: start over."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HvacConfigEntry) -> bool:
    """Unload the house."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        entry.runtime_data.async_stop()
        entry.runtime_data.control.async_stop()
    return unloaded
