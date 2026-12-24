"""The scrobbler integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .scrobbler import Scrobbler, ScrobblerConfigEntry, storage

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]


async def async_setup_entry(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> bool:
    """Set up a scrobbler."""
    entry.runtime_data = Scrobbler(hass, entry)
    await entry.runtime_data.async_start()
    # Also called when a destination is added, changed or removed.
    entry.async_on_unload(entry.add_update_listener(_async_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_reload(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> None:
    """Apply the new configuration."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> bool:
    """Unload a scrobbler."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> None:
    """Delete the saved queues."""
    await storage(hass, entry.entry_id).async_remove()
