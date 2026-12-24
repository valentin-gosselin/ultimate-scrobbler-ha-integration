"""Entities of a video entry: what is watched, Trakt data, history sync."""

from __future__ import annotations

from typing import Any

from homeassistant.components.button import ButtonEntity
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from . import umc
from .const import (
    GROUP_NEXT,
    GROUP_RECOMMENDATIONS,
    GROUP_STATS,
    GROUP_UPCOMING,
    GROUP_WATCHLIST,
)
from .coordinator import TraktCoordinator, enabled_groups
from .media import EPISODE
from .scrobbler import VideoScrobbler
from .trakt import expires_at


def device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the device grouping the entities of an entry."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        manufacturer="Trakt",
        entry_type=DeviceEntryType.SERVICE,
    )


class _Entity:
    """What the entities of a video entry share."""

    _attr_has_entity_name = True

    def _identify(self, entry: ConfigEntry, key: str) -> None:
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(entry)


class VideoMediaPlayer(_Entity, MediaPlayerEntity):
    """The movie or episode being watched, as seen by the scrobbler."""

    _attr_should_poll = False
    _attr_name = None

    def __init__(self, entry: ConfigEntry) -> None:
        """Show the scrobbler of this entry."""
        self._scrobbler: VideoScrobbler = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_scrobbler"
        self._attr_device_info = device_info(entry)

    async def async_added_to_hass(self) -> None:
        """Follow the scrobbler."""
        self.async_on_remove(
            self._scrobbler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def _session(self) -> Any:
        return self._scrobbler.tracker.current

    @property
    def state(self) -> MediaPlayerState:
        """Return whether something is being followed."""
        if (session := self._session) is None:
            return MediaPlayerState.IDLE
        return MediaPlayerState.PLAYING if session.playing else MediaPlayerState.PAUSED

    @property
    def _media(self) -> Any:
        return self._session.media if self._session else None

    @property
    def media_content_type(self) -> MediaType | None:
        """Return whether a movie or an episode is watched."""
        if not (media := self._media):
            return None
        return MediaType.TVSHOW if media.kind == EPISODE else MediaType.MOVIE

    @property
    def media_title(self) -> str | None:
        """Return the title of the movie or of the episode."""
        if not (media := self._media):
            return None
        return media.episode_title if media.kind == EPISODE else media.title

    @property
    def media_series_title(self) -> str | None:
        """Return the title of the show."""
        media = self._media
        return media.title if media and media.kind == EPISODE else None

    @property
    def media_season(self) -> str | None:
        """Return the season."""
        media = self._media
        return str(media.season) if media and media.kind == EPISODE else None

    @property
    def media_episode(self) -> str | None:
        """Return the episode."""
        media = self._media
        return str(media.number) if media and media.kind == EPISODE else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the progress, the last scrobble and what is still waiting."""
        last = self._scrobbler.last_watch
        attributes: dict[str, Any] = {
            "last_scrobble": last.label if last else None,
            "pending_scrobbles": self._scrobbler.pending,
        }
        if media := self._media:
            attributes |= {
                "progress": self._session.progress,
                "media_type": media.kind,
                "watching": self._session.playing,
            }
            if media.year:
                attributes["year"] = media.year
        return attributes


class _DataSensor(_Entity, CoordinatorEntity[TraktCoordinator], SensorEntity):
    """A sensor counting the items of a list read from Trakt."""

    _key: str

    def __init__(self, coordinator: TraktCoordinator, entry: ConfigEntry, key: str) -> None:
        """Show one list of the coordinator."""
        super().__init__(coordinator)
        self._key = key
        self._identify(entry, key)

    @property
    def available(self) -> bool:
        """Return whether Trakt gave this list."""
        return super().available and self._key in (self.coordinator.data or {})

    @property
    def _items(self) -> list[dict[str, Any]]:
        return (self.coordinator.data or {}).get(self._key) or []

    @property
    def native_value(self) -> int | None:
        """Return the number of items."""
        return len(self._items)


class UpcomingSensor(_DataSensor):
    """Shows or movies about to be released."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the items, in the format of the Upcoming Media Card."""
        shows = self._key == "upcoming_shows"
        mapper = umc.show_calendar_to_umc if shows else umc.movie_calendar_to_umc
        items = [mapper(item) for item in self._items]
        first = items[0] if items else {}
        return {
            "count": len(items),
            "next_title": first.get("title"),
            "next_air_date": first.get("airdate"),
            "data": umc.umc_data(
                items, "No upcoming shows" if shows else "No upcoming movies"
            ),
        }


class NextToWatchSensor(_DataSensor):
    """Next episode to watch of each show in progress."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the episodes."""
        shows = [
            {
                "show": (item.get("show") or {}).get("title"),
                "season": (item.get("next_episode") or {}).get("season"),
                "number": (item.get("next_episode") or {}).get("number"),
                "episode_title": (item.get("next_episode") or {}).get("title"),
                "aired_episodes": item.get("aired"),
                "watched_episodes": item.get("completed"),
            }
            for item in self._items
        ]
        items = [umc.next_to_watch_to_umc(item) for item in self._items]
        return {
            "count": len(shows),
            "shows": shows,
            "data": umc.umc_data(items, "Nothing to watch"),
        }


class WatchlistSensor(_DataSensor):
    """Movies and shows of the watchlist."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the items."""
        items = []
        for item in self._items:
            kind = item.get("type")
            media = item.get(kind) or {}
            items.append(
                {
                    "type": kind,
                    "title": media.get("title"),
                    "year": media.get("year"),
                    "ids": media.get("ids"),
                }
            )
        return {"count": len(items), "items": items}


class RecommendationsSensor(_DataSensor):
    """Shows or movies Trakt recommends."""

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the items."""
        kind = self._key.removeprefix("reco_")
        mapped = [umc.recommendation_to_umc(item, kind) for item in self._items]
        items = [
            {
                "title": item.get("title"),
                "year": item.get("year"),
                "ids": shown.get("ids"),
                "media_type": shown.get("media_type"),
                "overview": item.get("overview"),
                "poster": shown.get("poster"),
                "fanart": shown.get("fanart"),
                "rating": shown.get("rating"),
                "link": shown.get("deep_link"),
            }
            for item, shown in zip(self._items, mapped, strict=True)
        ]
        return {
            "count": len(items),
            "items": items,
            "data": umc.umc_data(mapped, "No recommendations"),
        }


class StatsSensor(_DataSensor):
    """Number of movies and episodes watched."""

    @property
    def _stats(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("stats") or {}

    @property
    def _plays(self) -> dict[str, int | None]:
        return (self.coordinator.data or {}).get("plays") or {}

    @property
    def native_value(self) -> int | None:
        """Return the movies and episodes watched, when Trakt can be believed."""
        watched = sum(
            (self._stats.get(kind) or {}).get("watched") or 0
            for kind in ("movies", "episodes")
        )
        if not watched and any(self._plays.values()):
            # Zeros from Trakt while the history is not empty: unknown.
            return None
        return watched

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the details."""
        movies = self._stats.get("movies") or {}
        episodes = self._stats.get("episodes") or {}
        reliable = self.native_value is not None
        minutes = (movies.get("minutes") or 0) + (episodes.get("minutes") or 0)
        plays = self._plays
        return {
            "movies_watched": movies.get("watched") if reliable else None,
            "movies_plays": movies.get("plays") if reliable else plays.get("movies"),
            "episodes_watched": episodes.get("watched") if reliable else None,
            "episodes_plays": episodes.get("plays")
            if reliable
            else plays.get("episodes"),
            "shows_watched": (self._stats.get("shows") or {}).get("watched")
            if reliable
            else None,
            "total_minutes": minutes if reliable else None,
            "total_days": round(minutes / 1440, 1) if reliable else None,
            "reliable": reliable,
        }


class StatusSensor(_Entity, SensorEntity):
    """Whether Trakt and Plex are connected."""

    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "degraded"]

    def __init__(self, entry: ConfigEntry) -> None:
        """Show the health of this entry."""
        self._entry = entry
        self._scrobbler: VideoScrobbler = entry.runtime_data
        self._identify(entry, "status")

    async def async_added_to_hass(self) -> None:
        """Follow the scrobbler."""
        self.async_on_remove(
            self._scrobbler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def native_value(self) -> str:
        """Return ok, or degraded when something needs attention."""
        scrobbler = self._scrobbler
        plex_down = scrobbler.plex is not None and not scrobbler.plex.connected
        return "degraded" if plex_down or not scrobbler.client.token_valid else "ok"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return what the state is made of."""
        scrobbler = self._scrobbler
        end = expires_at(self._entry.data)
        return {
            "token_valid": scrobbler.client.token_valid,
            "token_expires_at": dt_util.utc_from_timestamp(end).isoformat()
            if end
            else None,
            "plex_configured": scrobbler.plex is not None,
            "plex_connected": bool(scrobbler.plex and scrobbler.plex.connected),
            "last_history_sync": scrobbler.last_sync.isoformat()
            if scrobbler.last_sync
            else None,
            "pending_scrobbles": scrobbler.pending,
        }


class SyncHistoryButton(_Entity, ButtonEntity):
    """Send what was watched on Plex since the last time to Trakt."""

    def __init__(self, entry: ConfigEntry) -> None:
        """Sync the history of this entry."""
        self._scrobbler: VideoScrobbler = entry.runtime_data
        self._identify(entry, "sync_history")

    async def async_press(self) -> None:
        """Run the sync."""
        await self._scrobbler.async_sync_history()


def sensors(entry: ConfigEntry, coordinator: TraktCoordinator) -> list[SensorEntity]:
    """Return the sensors of the enabled groups, and the status."""
    groups = enabled_groups(entry)
    entities: list[SensorEntity] = [StatusSensor(entry)]
    if GROUP_UPCOMING in groups:
        entities += [
            UpcomingSensor(coordinator, entry, key)
            for key in ("upcoming_shows", "upcoming_movies")
        ]
    if GROUP_NEXT in groups:
        entities.append(NextToWatchSensor(coordinator, entry, "next_to_watch"))
    if GROUP_WATCHLIST in groups:
        entities.append(WatchlistSensor(coordinator, entry, "watchlist"))
    if GROUP_STATS in groups:
        entities.append(StatsSensor(coordinator, entry, "stats"))
    if GROUP_RECOMMENDATIONS in groups:
        entities += [
            RecommendationsSensor(coordinator, entry, key)
            for key in ("reco_shows", "reco_movies")
        ]
    return entities
