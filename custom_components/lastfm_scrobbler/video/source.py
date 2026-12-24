"""Read what a media_player is showing, without trusting any attribute.

Players differ a lot: the Plex integration gives a numeric content id and puts
the year in the title, Apple TV gives season and episode as text, Kodi gives a
dictionary of ids as content id, and many give nothing at all.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..source import clean_text, read_position, to_seconds
from .media import EPISODE, ID_KINDS, MOVIE, Ids, make_ids

# Integrations of media servers: what they play is a movie or an episode of a
# library, with a reliable title, season and episode.
MEDIA_SERVERS = ("plex", "jellyfin", "emby", "kodi")
# Never movies or shows worth a scrobble.
SKIPPED_APPS = ("youtube", "spotify", "soundcloud", "twitch", "vimeo", "dailymotion")
SKIPPED_TYPES = ("music", "playlist", "podcast", "channel", "game", "image", "app")
STALE_MARGIN_SECONDS = 60
_YEAR_IN_TITLE = re.compile(r"^(?P<title>.+?)\s*\((?P<year>(?:19|20)\d{2})\)$")
_PLEX_KEY = re.compile(r"/library/metadata/(\d+)")


@dataclass(frozen=True)
class Raw:
    """What a playing or paused player says, cleaned but not yet identified."""

    player: str
    playing: bool
    kind: str | None = None
    title: str | None = None
    series: str | None = None
    season: int | None = None
    episode: int | None = None
    year: int | None = None
    duration: int | None = None
    position: float | None = None
    # Ids of the movie or of the show, and ids of the episode itself.
    ids: Ids = ()
    episode_ids: Ids = ()
    content_id: str | None = None
    # Integration of a media server the playback comes from, when known.
    server: str | None = None

    @property
    def fingerprint(self) -> tuple[Any, ...]:
        """What identifies the item, whatever its position."""
        return (
            self.server,
            self.content_id,
            self.kind,
            self.title,
            self.series,
            self.season,
            self.episode,
            self.year,
            self.ids,
            self.episode_ids,
        )

    @property
    def plex_key(self) -> str | None:
        """What to look up on the Plex server: a rating key or a plex:// GUID."""
        content_id = self.content_id or ""
        if content_id.startswith("plex://"):
            return content_id
        if content_id.isdigit():
            return content_id if self.server == "plex" else None
        found = _PLEX_KEY.search(content_id)
        return found.group(1) if found else None


def read_player(
    entity_id: str,
    state: str,
    attributes: Mapping[str, Any],
    now: float,
    platform: str | None = None,
) -> Raw | None:
    """Turn a media_player into a raw playback, None if there is nothing."""
    if state not in ("playing", "paused"):
        return None
    content_type = _lower(attributes.get("media_content_type"))
    app = _lower(attributes.get("app_name"))
    raw_id = attributes.get("media_content_id")
    content_id = None if raw_id is None or isinstance(raw_id, Mapping) else str(raw_id)
    lowered_id = (content_id or "").lower()
    if (
        content_type in SKIPPED_TYPES
        or any(name in app for name in SKIPPED_APPS)
        or "youtube.com" in lowered_id
        or "youtu.be" in lowered_id
    ):
        return None

    title = clean_text(attributes.get("media_title"))
    series = clean_text(attributes.get("media_series_title")) or clean_text(
        attributes.get("show_name")
    )
    season = _number(attributes, "media_season", "season")
    episode = _number(attributes, "media_episode", "episode")
    year = _number(attributes, "year", "media_year")
    if not title and not series and not content_id:
        return None

    explicit = _lower(attributes.get("media_type")) or content_type
    if explicit == MOVIE:
        kind = MOVIE
    elif explicit in ("tvshow", EPISODE) or series or episode is not None:
        kind = EPISODE
    else:
        kind = None

    if kind != EPISODE and title and (found := _YEAR_IN_TITLE.match(title)):
        # The Plex integration writes "Title (2026)".
        title, year = found["title"], year or int(found["year"])

    ids = make_ids({name: attributes.get(f"{name}_id") for name in ID_KINDS})
    # Kodi gives the ids of the item itself as content id.
    own_ids = make_ids(raw_id) if isinstance(raw_id, Mapping) else ()
    episode_ids: Ids = ()
    if own_ids and kind == EPISODE:
        episode_ids = own_ids
    elif own_ids:
        ids = ids or own_ids

    duration = to_seconds(attributes.get("media_duration"))
    playing = state == "playing"
    position = read_position(attributes, now) if playing else None
    if position is None:
        position = _float(attributes.get("media_position"))
    if playing and duration and position and position > duration + STALE_MARGIN_SECONDS:
        # A player stuck on "playing" long after the end.
        return None

    return Raw(
        player=entity_id,
        playing=playing,
        kind=kind,
        title=title,
        series=series,
        season=season,
        episode=episode,
        year=year,
        duration=duration,
        position=position,
        ids=ids,
        episode_ids=episode_ids,
        content_id=content_id,
        server=_server(platform, app, lowered_id),
    )


def looks_like_video(state: str, attributes: Mapping[str, Any]) -> bool:
    """Whether a player we do not follow is showing a movie or an episode."""
    if state != "playing":
        return False
    content_type = _lower(attributes.get("media_content_type"))
    return content_type in (MOVIE, "tvshow", EPISODE) or bool(
        clean_text(attributes.get("media_series_title"))
    )


def _server(platform: str | None, app: str, content_id: str) -> str | None:
    if platform in MEDIA_SERVERS:
        return platform
    for name in MEDIA_SERVERS:
        # A Cast device or a TV box running the app of the server.
        if name in app:
            return name
    if content_id.startswith("plex://") or _PLEX_KEY.search(content_id):
        return "plex"
    return None


def _lower(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def _number(attributes: Mapping[str, Any], *names: str) -> int | None:
    """Read a whole number. Apple TV gives text, and "None" when it has none."""
    for name in names:
        value = attributes.get(name)
        if isinstance(value, bool):
            continue
        try:
            number = int(float(value))
        except (TypeError, ValueError, OverflowError):
            continue
        if number >= 0:
            return number
    return None


def _float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        return max(float(value), 0.0)
    except (TypeError, ValueError):
        return None
