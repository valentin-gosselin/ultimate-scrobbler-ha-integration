"""Read from Trakt what the sensors show."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from .const import (
    CONF_UPCOMING_DAYS,
    DEFAULT_UPCOMING_DAYS,
    GROUP_NEXT,
    GROUP_RECOMMENDATIONS,
    GROUP_STATS,
    GROUP_UPCOMING,
    GROUP_WATCHLIST,
    GROUPS,
    group_option,
)
from .trakt import TraktAuthError, TraktClient, TraktError, TraktNotFound

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(hours=3)
# One request for each show: only the most recently watched ones are checked.
NEXT_TO_WATCH_SHOWS = 40


def enabled_groups(entry: ConfigEntry) -> set[str]:
    """Return the sensor groups the user wants."""
    return {
        group
        for group, default in GROUPS.items()
        if entry.data.get(group_option(group), default)
    }


class TraktCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Data of the enabled sensor groups. A group that failed is left out."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: TraktClient
    ) -> None:
        """Read with the client of the entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=UPDATE_INTERVAL,
        )
        self._client = client
        self._groups = enabled_groups(entry)

    async def _async_update_data(self) -> dict[str, Any]:
        readers = {
            GROUP_UPCOMING: self._upcoming,
            GROUP_NEXT: self._next_to_watch,
            GROUP_WATCHLIST: self._watchlist,
            GROUP_STATS: self._stats,
            GROUP_RECOMMENDATIONS: self._recommendations,
        }
        data: dict[str, Any] = {}
        failures = []
        for group in sorted(self._groups):
            try:
                data |= await readers[group]()
            except TraktAuthError as err:
                # Home Assistant then asks the user to connect again.
                raise ConfigEntryAuthFailed(str(err)) from err
            except (TraktError, TraktNotFound) as err:
                failures.append(f"{group}: {err}")
        if failures and not data:
            raise UpdateFailed("; ".join(failures))
        for failure in failures:
            _LOGGER.debug("Trakt data not updated, %s", failure)
        return data

    async def _upcoming(self) -> dict[str, Any]:
        days = self.config_entry.data.get(CONF_UPCOMING_DAYS, DEFAULT_UPCOMING_DAYS)
        start = dt_util.utcnow().strftime("%Y-%m-%d")
        shows = await self._client.get(
            f"/calendars/my/shows/{start}/{days}?extended=full"
        )
        movies = await self._client.get(
            f"/calendars/my/movies/{start}/{days}?extended=full"
        )
        return {
            # Season 0 holds extras, not episodes somebody follows.
            "upcoming_shows": [
                item for item in shows or [] if (item.get("episode") or {}).get("season")
            ],
            "upcoming_movies": movies or [],
        }

    async def _next_to_watch(self) -> dict[str, Any]:
        watched = await self._client.get("/sync/watched/shows?extended=noseasons")
        watched = sorted(
            watched or [], key=lambda item: item.get("last_watched_at") or "", reverse=True
        )
        found = []
        for item in watched[:NEXT_TO_WATCH_SHOWS]:
            show = item.get("show") or {}
            trakt_id = (show.get("ids") or {}).get("trakt")
            if not trakt_id:
                continue
            try:
                progress = await self._client.get(
                    f"/shows/{trakt_id}/progress/watched"
                    "?hidden=false&specials=false&count_specials=false"
                )
                if not (progress or {}).get("next_episode"):
                    continue
                # The list of watched shows has no pictures.
                full = await self._client.get(f"/shows/{trakt_id}?extended=full,images")
            except TraktNotFound:
                continue
            for key in ("images", "genres", "rating"):
                if (full or {}).get(key):
                    show = {**show, key: full[key]}
            found.append(
                {
                    "show": show,
                    "next_episode": progress["next_episode"],
                    "aired": progress.get("aired"),
                    "completed": progress.get("completed"),
                    "last_watched_at": item.get("last_watched_at"),
                }
            )
        return {"next_to_watch": found}

    async def _watchlist(self) -> dict[str, Any]:
        return {"watchlist": await self._client.get("/sync/watchlist?extended=full") or []}

    async def _stats(self) -> dict[str, Any]:
        stats = await self._client.get("/users/me/stats") or {}
        counted = sum(
            (stats.get(kind) or {}).get("watched") or 0 for kind in ("movies", "episodes")
        )
        plays = None
        if not counted:
            # Trakt sometimes answers zeros for an account with a long history.
            # The history itself tells whether that can be true.
            plays = {
                kind: await self._client.count(f"/sync/history/{kind}")
                for kind in ("movies", "episodes")
            }
        return {"stats": stats, "plays": plays}

    async def _recommendations(self) -> dict[str, Any]:
        return {
            f"reco_{kind}": await self._client.get(
                f"/recommendations/{kind}?limit=20&extended=full"
            )
            or []
            for kind in ("shows", "movies")
        }
