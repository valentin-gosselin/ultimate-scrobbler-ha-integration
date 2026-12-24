"""Actions of the video side: history import, watchlist, watched, refresh."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.util.hass_dict import HassKey
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_set_service_schema
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from .const import CONF_TAKEOVER, OLD_DOMAIN
from .media import ID_KINDS, ids_body, make_ids
from .trakt import TraktError, TraktNotFound

DATA_VIDEO: HassKey[dict[str, ConfigEntry]] = HassKey(f"{DOMAIN}_video")
DATA_ALIASES: HassKey[set[str]] = HassKey(f"{DOMAIN}_aliases")

ENTRY = {vol.Optional("config_entry_id"): cv.string}
IDS = {vol.Optional(kind): cv.string for kind in ID_KINDS}
ITEM = {
    **ENTRY,
    **IDS,
    vol.Optional("title"): cv.string,
    vol.Optional("year"): vol.Coerce(int),
}
SCHEMAS = {
    "import_plex_history": vol.Schema(
        {
            **ENTRY,
            vol.Optional("start_date"): cv.datetime,
            vol.Optional("dry_run", default=True): cv.boolean,
        }
    ),
    "add_to_watchlist": vol.Schema(
        {**ITEM, vol.Required("media_type"): vol.In(["movie", "show"])}
    ),
    "remove_from_watchlist": vol.Schema(
        {**ITEM, vol.Required("media_type"): vol.In(["movie", "show"])}
    ),
    "mark_watched": vol.Schema(
        {
            **ITEM,
            vol.Required("media_type"): vol.In(["movie", "episode"]),
            vol.Optional("season"): vol.Coerce(int),
            vol.Optional("episode"): vol.Coerce(int),
        }
    ),
    "refresh_data": vol.Schema(ENTRY),
    "report_playback": vol.Schema(
        {
            **ENTRY,
            **IDS,
            vol.Optional("player", default="automation"): cv.string,
            vol.Required("state"): vol.In(["playing", "paused", "stopped"]),
            vol.Optional("media_type"): vol.In(["movie", "episode"]),
            vol.Optional("title"): cv.string,
            vol.Optional("series_title"): cv.string,
            vol.Optional("season"): vol.Coerce(int),
            vol.Optional("episode"): vol.Coerce(int),
            vol.Optional("year"): vol.Coerce(int),
            vol.Optional("duration"): vol.Coerce(float),
            vol.Optional("position"): vol.Coerce(float),
        }
    ),
}
# The actions `trakt_scrobbler` had, kept alive under its name after a takeover.
OLD_ACTIONS = (
    "import_plex_history",
    "add_to_watchlist",
    "remove_from_watchlist",
    "mark_watched",
    "refresh_data",
)


def _video_entries(hass: HomeAssistant) -> list[ConfigEntry]:
    """Return the video entries that are running."""
    return list(hass.data.get(DATA_VIDEO, {}).values())


def _entry(hass: HomeAssistant, call: ServiceCall) -> ConfigEntry:
    """Return the video entry an action is for: the one named, else the first."""
    entries = _video_entries(hass)
    wanted = call.data.get("config_entry_id")
    for entry in entries:
        if wanted in (None, entry.entry_id):
            return entry
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="no_video_entry"
    )


async def _post(entry: ConfigEntry, path: str, body: dict[str, Any]) -> Any:
    try:
        return await entry.runtime_data.client.post(path, body)
    except (TraktError, TraktNotFound) as err:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="trakt_failed",
            translation_placeholders={"error": str(err)},
        ) from err


def _item(data: dict[str, Any]) -> dict[str, Any]:
    item: dict[str, Any] = {key: data[key] for key in ("title", "year") if data.get(key)}
    if ids := make_ids(data):
        item["ids"] = ids_body(ids)
    return item


async def _import_history(call: ServiceCall) -> ServiceResponse:
    entry = _entry(call.hass, call)
    start = call.data.get("start_date")
    since = dt_util.as_utc(start) if start else dt_util.utcnow() - timedelta(days=30)
    summary = await entry.runtime_data.async_import_history(since, call.data["dry_run"])
    return summary if call.return_response else None


async def _watchlist(call: ServiceCall) -> None:
    entry = _entry(call.hass, call)
    section = "movies" if call.data["media_type"] == "movie" else "shows"
    path = "/sync/watchlist"
    if call.service == "remove_from_watchlist":
        path += "/remove"
    await _post(entry, path, {section: [_item(call.data)]})
    await entry.runtime_data.coordinator.async_request_refresh()


async def _mark_watched(call: ServiceCall) -> None:
    entry = _entry(call.hass, call)
    data, item = call.data, _item(call.data)
    if data["media_type"] == "movie":
        body = {"movies": [item]}
    elif "ids" not in item:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="episode_needs_ids"
        )
    elif data.get("season") is not None and data.get("episode") is not None:
        # The ids are those of the show.
        season = {"number": data["season"], "episodes": [{"number": data["episode"]}]}
        body = {"shows": [{"ids": item["ids"], "seasons": [season]}]}
    else:
        body = {"episodes": [{"ids": item["ids"]}]}
    await _post(entry, "/sync/history", body)
    await entry.runtime_data.coordinator.async_request_refresh()


async def _refresh(call: ServiceCall) -> None:
    await _entry(call.hass, call).runtime_data.coordinator.async_request_refresh()


async def _report(call: ServiceCall) -> None:
    data = call.data
    attributes = {
        "media_content_type": {"episode": "tvshow"}.get(
            data.get("media_type"), data.get("media_type")
        ),
        "media_title": data.get("title"),
        "media_series_title": data.get("series_title"),
        "media_season": data.get("season"),
        "media_episode": data.get("episode"),
        "year": data.get("year"),
        "media_duration": data.get("duration"),
        "media_position": data.get("position"),
        "media_position_updated_at": dt_util.utcnow(),
        **{f"{kind}_id": data.get(kind) for kind in ID_KINDS},
    }
    _entry(call.hass, call).runtime_data.async_report(
        data["player"], data["state"], attributes
    )


HANDLERS = {
    "import_plex_history": _import_history,
    "add_to_watchlist": _watchlist,
    "remove_from_watchlist": _watchlist,
    "mark_watched": _mark_watched,
    "refresh_data": _refresh,
    "report_playback": _report,
}


@callback
def async_update_services(hass: HomeAssistant) -> None:
    """Offer the actions while a video entry is loaded, and only then."""
    entries = _video_entries(hass)
    for name, handler in HANDLERS.items():
        if not entries:
            if hass.services.has_service(DOMAIN, name):
                hass.services.async_remove(DOMAIN, name)
        elif not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(
                DOMAIN,
                name,
                handler,
                schema=SCHEMAS[name],
                supports_response=SupportsResponse.OPTIONAL
                if name == "import_plex_history"
                else SupportsResponse.NONE,
            )

    # Automations written for Trakt Scrobbler go on working after a takeover,
    # as long as that integration is not running itself.
    taken_over = any(entry.data.get(CONF_TAKEOVER) for entry in entries)
    old_runs = any(
        entry.state is not ConfigEntryState.NOT_LOADED
        for entry in hass.config_entries.async_entries(OLD_DOMAIN)
    )
    aliases = hass.data.setdefault(DATA_ALIASES, set())
    if taken_over and not old_runs:
        for name in OLD_ACTIONS:
            if hass.services.has_service(OLD_DOMAIN, name):
                # Whatever the old integration left behind no longer works.
                hass.services.async_remove(OLD_DOMAIN, name)
            hass.services.async_register(
                OLD_DOMAIN,
                name,
                HANDLERS[name],
                schema=SCHEMAS[name],
                supports_response=SupportsResponse.OPTIONAL
                if name == "import_plex_history"
                else SupportsResponse.NONE,
            )
            # Described here, so that the old services.yaml is not looked for.
            async_set_service_schema(
                hass, OLD_DOMAIN, name, {"name": name, "description": f"{DOMAIN}.{name}"}
            )
            aliases.add(name)
    else:
        for name in aliases:
            hass.services.async_remove(OLD_DOMAIN, name)
        aliases.clear()
