"""What is being watched, and how Trakt wants it described."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

MOVIE = "movie"
EPISODE = "episode"
# The ids Trakt can match on.
ID_KINDS = ("trakt", "imdb", "tmdb", "tvdb")

type Ids = tuple[tuple[str, str], ...]


def make_ids(values: Mapping[str, Any] | None) -> Ids:
    """Keep the ids Trakt understands, as text, in a fixed order."""
    values = values or {}
    return tuple(
        (kind, str(values[kind]))
        for kind in ID_KINDS
        if values.get(kind) not in (None, "", 0)
    )


def normalize(title: str) -> str:
    """Reduce a title to what makes it the same title.

    "Bref." and "bref", "Law & Order" and "Law and Order", "Amélie" and
    "Amelie" are the same. Anything further apart is another title.
    """
    text = unicodedata.normalize("NFKD", title.casefold().replace("&", " and "))
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def ids_body(ids: Ids) -> dict[str, str | int]:
    """Write ids the way Trakt documents them: numbers, except IMDb."""
    return {
        kind: int(value) if kind != "imdb" and value.isdecimal() else value
        for kind, value in ids
    }


@dataclass(frozen=True)
class Media:
    """A movie or an episode, identified well enough for Trakt."""

    kind: str
    # Title of the movie, or of the show.
    title: str
    year: int | None = None
    # Ids of the movie, or of the show.
    ids: Ids = ()
    season: int | None = None
    number: int | None = None
    episode_title: str | None = None
    episode_ids: Ids = ()
    # Length in seconds, for players that do not give one.
    runtime: int | None = None

    @property
    def key(self) -> tuple[Any, ...]:
        """Identity of what is watched, whatever the player showing it."""
        return (self.kind, normalize(self.title), self.season, self.number)

    @property
    def label(self) -> str:
        """Name used in the logs and on the entity."""
        if self.kind == EPISODE:
            return f"{self.title} S{self.season:02d}E{self.number:02d}"
        return f"{self.title} ({self.year})" if self.year else self.title

    def scrobble_body(self) -> dict[str, Any]:
        """Describe the item for the scrobble endpoints."""
        if self.kind == MOVIE:
            return {"movie": self._described()}
        if not self.ids and self.episode_ids:
            return {"episode": {"ids": ids_body(self.episode_ids)}}
        return {
            "show": self._described(),
            "episode": {"season": self.season, "number": self.number},
        }

    def history_body(self, watched_at: str) -> dict[str, Any]:
        """Describe the item for /sync/history, with the time it was watched."""
        if self.kind == MOVIE:
            return {"movies": [{**self._described(), "watched_at": watched_at}]}
        if self.episode_ids:
            # The ids of the episode itself are the surest match.
            return {
                "episodes": [{"ids": ids_body(self.episode_ids), "watched_at": watched_at}]
            }
        episode = {"number": self.number, "watched_at": watched_at}
        season = {"number": self.season, "episodes": [episode]}
        return {"shows": [{**self._described(), "seasons": [season]}]}

    def _described(self) -> dict[str, Any]:
        item: dict[str, Any] = {"title": self.title}
        if self.year:
            item["year"] = self.year
        if self.ids:
            item["ids"] = ids_body(self.ids)
        return item


@dataclass(frozen=True)
class Watch:
    """Something watched far enough to count, with the time it did."""

    media: Media
    watched_at: int
    # Last time the same viewing was still seen playing, after it counted.
    seen_until: int | None = None

    @property
    def label(self) -> str:
        """Name used in the logs."""
        return self.media.label

    @property
    def watched_at_iso(self) -> str:
        """Time in the format of Trakt."""
        return iso(datetime.fromtimestamp(self.watched_at, UTC))


def iso(moment: datetime) -> str:
    """Format a time the way Trakt does."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def merge_history(bodies: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """Put several /sync/history bodies in one request."""
    merged: dict[str, list[Any]] = {}
    for body in bodies:
        for section, items in body.items():
            merged.setdefault(section, []).extend(items)
    return merged


def save_watch(watch: Watch) -> dict[str, Any]:
    """Turn a watch into what the storage file holds."""
    saved = {"watched_at": watch.watched_at, **asdict(watch.media)}
    if watch.seen_until:
        saved["seen_until"] = watch.seen_until
    return saved


def load_watch(item: Mapping[str, Any]) -> Watch:
    """Read a watch back from the storage file."""
    fields = dict(item)
    watched_at = fields.pop("watched_at")
    seen_until = fields.pop("seen_until", None)
    for key in ("ids", "episode_ids"):
        fields[key] = tuple((kind, value) for kind, value in fields.get(key) or ())
    return Watch(Media(**fields), watched_at, seen_until)
