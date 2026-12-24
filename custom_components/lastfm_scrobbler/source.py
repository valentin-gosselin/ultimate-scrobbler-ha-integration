"""Read what the media_player entities are playing.

Every quirk of the players (lists of artists, radio metadata, Music Assistant
providers...) is handled here, so the tracker only sees clean observations.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .const import (
    PROVIDER_FILTER_ALLOWLIST,
    PROVIDER_FILTER_BLOCKLIST,
    PROVIDER_FILTER_OFF,
)
from .tracker import Observation, Track

# Artists whose real name contains a slash, which Music Assistant otherwise
# uses to separate several artists.
SLASH_ARTISTS = {"ac/dc"}
# A player reporting a position this far past the end of the track is stuck.
STALE_MARGIN_SECONDS = 60


@dataclass(frozen=True)
class ProviderFilter:
    """Which Music Assistant providers may be scrobbled."""

    mode: str = PROVIDER_FILTER_OFF
    providers: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def create(cls, mode: str, providers: Iterable[str] | None) -> ProviderFilter:
        """Build a filter from the raw options."""
        names = (name.strip().lower() for name in providers or [] if name)
        return cls(mode, frozenset(name for name in names if name))

    def allows(self, providers: Iterable[str]) -> bool:
        """Tell whether a track coming from these providers may be scrobbled.

        Both the instance id ("tidal--f4QvvBiv") and its domain ("tidal") can be
        listed. A track without a known provider is always allowed.
        """
        names = set(providers)
        if self.mode == PROVIDER_FILTER_OFF or not names:
            return True
        names |= {name.split("--", 1)[0] for name in names}
        listed = not self.providers.isdisjoint(names)
        if self.mode == PROVIDER_FILTER_BLOCKLIST:
            return not listed
        if self.mode == PROVIDER_FILTER_ALLOWLIST:
            return listed
        return True


def read_player(
    entity_id: str,
    attributes: Mapping[str, Any],
    now: float,
    *,
    music_only: bool = False,
) -> Observation | None:
    """Turn the attributes of a playing media_player into an observation.

    Returns None when the player has nothing that could be scrobbled.
    """
    content_type = attributes.get("media_content_type")
    if music_only and content_type is not None and content_type != "music":
        return None

    artist = clean_text(attributes.get("media_artist"))
    title = clean_text(attributes.get("media_title"))
    if not artist or not title:
        return None

    content_id = attributes.get("media_content_id")
    from_mass = bool(attributes.get("mass_player_type"))
    if from_mass and "/" in artist and artist.lower() not in SLASH_ARTISTS:
        # The main artist comes first.
        artist = artist.split("/")[0].strip() or artist

    album = clean_text(attributes.get("media_album_name"))
    album_artist = clean_text(attributes.get("media_album_artist"))
    duration = to_seconds(attributes.get("media_duration"))
    allowed = True
    radio = from_mass and isinstance(content_id, str) and "radio" in content_id

    if radio:
        # The album is the station name and the duration is meaningless.
        station, album, album_artist, duration = album, None, None, None
    else:
        station = album or clean_text(attributes.get("media_station"))
    if not duration and station and station.lower() in artist.lower():
        # Station jingle or news, credited to the station itself.
        allowed = False

    position = read_position(attributes, now)
    return Observation(
        player=entity_id,
        track=Track(artist, title, album, album_artist, duration),
        position=position,
        allowed=allowed,
        # A self-titled album looks the same on a player giving no duration.
        guessed=not allowed and not radio,
        provider=_provider(content_id),
        stale=bool(
            duration
            and position is not None
            and position > duration + STALE_MARGIN_SECONDS
        ),
    )


def _provider(content_id: Any) -> str | None:
    """Return the provider of a Music Assistant URI: "tidal--A://track/1"."""
    if not isinstance(content_id, str) or "://" not in content_id:
        return None
    return content_id.split("://", 1)[0].strip().lower() or None


def clean_text(value: Any) -> str | None:
    """Clean a text attribute. Emby and Jellyfin may return lists."""
    if isinstance(value, (list, tuple)):
        value = next((item for item in value if item), None)
    if value is None:
        return None
    return str(value).strip() or None


def to_seconds(value: Any) -> int | None:
    try:
        seconds = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return seconds if seconds > 0 else None


def read_position(attributes: Mapping[str, Any], now: float) -> float | None:
    """Return the current position: the reported one plus the time since then."""
    updated_at = attributes.get("media_position_updated_at")
    if isinstance(updated_at, str):
        # Players mirrored from elsewhere give text, with a time zone or nothing.
        try:
            updated_at = datetime.fromisoformat(updated_at)
        except ValueError:
            return None
        if updated_at.tzinfo is None:
            return None
    if isinstance(updated_at, datetime):
        updated_at = updated_at.timestamp()
    if isinstance(updated_at, bool) or not isinstance(updated_at, (int, float)):
        return None
    try:
        position = float(attributes.get("media_position") or 0)
    except (TypeError, ValueError):
        return None
    return position + max(now - updated_at, 0)
