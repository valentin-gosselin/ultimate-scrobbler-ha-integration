"""Ultimate Scrobbler: music, and movies and shows.

Each config entry is one or the other. Nothing of the video side is imported
before a video entry needs it, so a music entry cannot be affected by it.
"""

from __future__ import annotations

from homeassistant.config_entries import SOURCE_INTEGRATION_DISCOVERY
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.typing import ConfigType

from .const import CONF_KIND, DOMAIN, KIND_VIDEO
from .scrobbler import Scrobbler, ScrobblerConfigEntry, storage

PLATFORMS: list[Platform] = [Platform.MEDIA_PLAYER]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
OLD_VIDEO_DOMAIN = "trakt_scrobbler"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Offer to take over the installations of Trakt Scrobbler, if any."""
    taken = {
        (entry.data.get("takeover") or {}).get("entry_id")
        for entry in hass.config_entries.async_entries(DOMAIN)
    }
    for old in hass.config_entries.async_entries(OLD_VIDEO_DOMAIN):
        if not old.disabled_by and old.entry_id not in taken:
            discovery_flow.async_create_flow(
                hass,
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={"entry_id": old.entry_id},
            )
    return True


def is_video(entry: ScrobblerConfigEntry) -> bool:
    """Tell whether an entry scrobbles movies and shows."""
    return entry.data.get(CONF_KIND) == KIND_VIDEO


async def async_setup_entry(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> bool:
    """Set up a scrobbler."""
    if is_video(entry):
        from . import video  # noqa: PLC0415

        return await video.async_setup_entry(hass, entry)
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
    if is_video(entry):
        from . import video  # noqa: PLC0415

        return await video.async_unload_entry(hass, entry)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ScrobblerConfigEntry) -> None:
    """Delete the saved queues."""
    await storage(hass, entry.entry_id).async_remove()
    if is_video(entry):
        from . import video  # noqa: PLC0415

        await video.async_remove_entry(hass, entry)
