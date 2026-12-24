"""Diagnostics, with everything secret left out."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import CONF_KIND, KIND_VIDEO

TO_REDACT = {
    "api_key",
    "api_secret",
    "session_key",
    "token",
    "password",
    "client_id",
    "client_secret",
    "access_token",
    "refresh_token",
    "plex_token",
    "plex_client_id",
    "plex_server_url",
    "url",
    "unique_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Describe an entry and, for movies and shows, why players are scrobbled or not."""
    info: dict[str, Any] = {"entry": async_redact_data(entry.as_dict(), TO_REDACT)}
    if (
        entry.data.get(CONF_KIND) == KIND_VIDEO
        and entry.state is ConfigEntryState.LOADED
    ):
        scrobbler = entry.runtime_data
        info["video"] = {
            "players": scrobbler.decisions,
            "pending": scrobbler.pending,
            "last_history_sync": scrobbler.last_sync,
            "plex_connected": bool(scrobbler.plex and scrobbler.plex.connected),
            "token_valid": scrobbler.client.token_valid,
        }
    return info
