"""Movies and shows: a second kind of config entry, apart from music."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers import issue_registry as ir

from ..const import CONF_KIND, DOMAIN, KIND_VIDEO
from .card import async_register_card, async_unregister_card
from .const import CONF_TAKEOVER, PLATFORMS, TAKEOVER_PENDING, VOLATILE_KEYS
from .coordinator import TraktCoordinator
from .scrobbler import VideoScrobbler
from .services import DATA_VIDEO, async_update_services
from .trakt import async_refresh_done


def _settings(entry: ConfigEntry) -> dict:
    """Return what makes the configuration of an entry, tokens left out."""
    return {
        key: value for key, value in entry.data.items() if key not in VOLATILE_KEYS
    } | {"title": entry.title}


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a video scrobbler. Trakt being down is not a reason to fail."""
    old_sync = None
    if (entry.data.get(CONF_TAKEOVER) or {}).get(TAKEOVER_PENDING):
        from . import takeover  # noqa: PLC0415

        issue = f"takeover_failed_{entry.entry_id}"
        try:
            old_sync = await takeover.async_complete(hass, entry)
        except takeover.TakeoverError as err:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="takeover_failed",
                translation_placeholders={"entry": entry.title, "error": str(err)},
            )
            raise ConfigEntryError(f"Takeover failed: {err}") from err
        ir.async_delete_issue(hass, DOMAIN, issue)

    scrobbler = entry.runtime_data = VideoScrobbler(hass, entry)
    await scrobbler.async_start(old_sync)
    scrobbler.coordinator = TraktCoordinator(hass, entry, scrobbler.client)
    scrobbler.settings = _settings(entry)
    entry.async_create_background_task(
        hass, scrobbler.coordinator.async_refresh(), "first Trakt data"
    )
    entry.async_on_unload(entry.add_update_listener(_async_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    hass.data.setdefault(DATA_VIDEO, {})[entry.entry_id] = entry
    async_update_services(hass)
    await async_register_card(hass)
    return True


async def _async_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload after a change of settings, not after a renewed token."""
    if _settings(entry) != entry.runtime_data.settings:
        await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a video scrobbler."""
    # Whoever takes the tokens next must find the renewed ones.
    await async_refresh_done(hass, entry.entry_id)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
        hass.data[DATA_VIDEO].pop(entry.entry_id, None)
        async_update_services(hass)
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Take the card away with the last video entry."""
    if entry.data.get(CONF_TAKEOVER):
        from .takeover import async_release  # noqa: PLC0415

        await async_refresh_done(hass, entry.entry_id)
        async_release(hass, entry)
    ir.async_delete_issue(hass, DOMAIN, f"takeover_failed_{entry.entry_id}")
    ir.async_delete_issue(hass, DOMAIN, f"followed_players_silent_{entry.entry_id}")
    if not any(
        other.data.get(CONF_KIND) == KIND_VIDEO and other.entry_id != entry.entry_id
        for other in hass.config_entries.async_entries(entry.domain)
    ):
        await async_unregister_card(hass)
