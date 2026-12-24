"""Send the Plex watch history to Trakt, without creating duplicates.

Trakt does not refuse an item it already has: every line sent is a new play.
So what Trakt holds is read first, and a Plex line is skipped when Trakt has
the same item at about the same time.

"About" covers three things. A watch scrobbled live is dated when the
threshold was passed, and Plex marks the item watched later: up to the length
of the item later, more after a pause. What this scrobbler counted itself is
known with the time the viewing went on until, even the next day, and whether
or not Trakt has received it yet. And versions of Trakt Scrobbler up to 1.3.5
read the local time of Plex as UTC, so what they imported is off by exactly
the UTC offset of that day.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from .identify import Identifier
from .media import EPISODE, MOVIE, Media, Watch, iso, make_ids, merge_history, normalize
from .plex import Plex, PlexUnavailable, Viewed
from .trakt import TraktClient, TraktError, TraktNotFound

_LOGGER = logging.getLogger(__name__)

SAME_VIEWING = timedelta(minutes=30)
# Length assumed for an item Plex gives no duration for.
DEFAULT_RUNTIME = {MOVIE: timedelta(hours=3), EPISODE: timedelta(hours=1)}
SHIFT_TOLERANCE = timedelta(minutes=5)
# How far before the start date Trakt is read, to see the lines around it.
MARGIN = timedelta(days=1)
PAGE_SIZE = 1000
BATCH_SIZE = 100
FIRST_SYNC = timedelta(days=7)


def _keys(media: Media) -> set[tuple]:
    """Every way two lines can be recognised as the same item."""
    if media.kind == MOVIE:
        keys = {(MOVIE, *pair) for pair in media.ids}
        return keys or {(MOVIE, normalize(media.title), media.year)}
    keys = {(EPISODE, *pair) for pair in media.episode_ids}
    place = (media.season, media.number)
    keys |= {("show", *pair, *place) for pair in media.ids}
    if media.title:
        keys.add(("show", normalize(media.title), *place))
    return keys


class Known:
    """What Trakt already holds, by item."""

    def __init__(self) -> None:
        """Start empty."""
        self._spans: dict[tuple, list[tuple[datetime, datetime]]] = defaultdict(list)

    def add(self, media: Media, at: datetime, until: datetime | None = None) -> None:
        """Remember one line, or a viewing that went on until a later time."""
        for key in _keys(media):
            self._spans[key].append((at, until or at))

    def add_watches(self, watches: Iterable[Watch]) -> None:
        """Remember what this scrobbler counted itself."""
        for watch in watches:
            start = datetime.fromtimestamp(watch.watched_at, UTC)
            until = datetime.fromtimestamp(watch.seen_until or watch.watched_at, UTC)
            self.add(watch.media, start, until)

    def has(self, media: Media, at: datetime) -> bool:
        """Tell whether this viewing is already there."""
        # What plexapi read as local time, older versions sent as UTC.
        shift = at.astimezone().utcoffset() or timedelta()
        # Plex dates a viewing when it marks it watched, near the end.
        runtime = (
            timedelta(seconds=media.runtime)
            if media.runtime
            else DEFAULT_RUNTIME.get(media.kind, SAME_VIEWING)
        )
        later = max(runtime, SAME_VIEWING)
        for key in _keys(media):
            for start, until in self._spans.get(key, ()):
                if start - SAME_VIEWING <= at <= until + later:
                    return True
                if shift and abs(start - at - shift) <= SHIFT_TOLERANCE:
                    return True
        return False


def _from_trakt(row: dict[str, Any]) -> Media | None:
    """Read a line of the Trakt history."""
    if row.get("type") == MOVIE and (movie := row.get(MOVIE)):
        return Media(MOVIE, movie.get("title") or "", movie.get("year"), make_ids(movie.get("ids")))
    if row.get("type") == EPISODE and (episode := row.get(EPISODE)):
        show = row.get("show") or {}
        return Media(
            EPISODE,
            show.get("title") or "",
            ids=make_ids(show.get("ids")),
            season=episode.get("season"),
            number=episode.get("number"),
            episode_ids=make_ids(episode.get("ids")),
        )
    return None


async def async_import(
    client: TraktClient,
    plex: Plex,
    identifier: Identifier,
    since: datetime,
    dry_run: bool,
    counted: Iterable[Watch] = (),
) -> dict[str, Any]:
    """Import what was watched on Plex since a date. Returns the figures.

    `counted` is what the scrobbler counted itself, sent to Trakt or waiting.
    """
    summary: dict[str, Any] = {
        "found": 0,
        "already_present": 0,
        "unmatched": 0,
        "to_add": 0,
        "pushed": 0,
        "errors": 0,
        "dry_run": dry_run,
        "newest": None,
    }
    try:
        viewed = await plex.async_history(since)
        known = await _async_known(client, since - MARGIN)
        known.add_watches(counted)
    except (PlexUnavailable, TraktError, TraktNotFound) as err:
        _LOGGER.error("History import stopped: %s", err)
        summary["errors"] += 1
        return summary

    summary["found"] = len(viewed)
    summary["newest"] = max((item.at for item in viewed), default=None)
    wanted: list[Viewed] = []
    for item in sorted(viewed, key=lambda item: item.at):
        media = item.media
        if known.has(media, item.at):
            summary["already_present"] += 1
            continue
        if not media.ids and not media.episode_ids:
            # Plex did not match it: only a sure match on Trakt is sent.
            media, reason = await identifier.find(media, media.runtime)
            if media is None:
                _LOGGER.debug("Not imported, %s", reason)
                summary["unmatched"] += 1
                continue
        # Plex sometimes holds the same viewing twice.
        known.add(media, item.at)
        wanted.append(replace(item, media=media))

    summary["to_add"] = len(wanted)
    for item in wanted if dry_run else ():
        _LOGGER.info("[dry run] would add %s, watched %s", item.media.label, item.at)
    for start in range(0, 0 if dry_run else len(wanted), BATCH_SIZE):
        batch = wanted[start : start + BATCH_SIZE]
        body = merge_history(item.media.history_body(iso(item.at)) for item in batch)
        try:
            added = ((await client.post("/sync/history", body)) or {}).get("added", {})
        except (TraktError, TraktNotFound) as err:
            _LOGGER.error("%d watches not sent to Trakt: %s", len(batch), err)
            summary["errors"] += 1
            continue
        summary["pushed"] += (added.get("movies") or 0) + (added.get("episodes") or 0)
    _LOGGER.info("History import: %s", summary)
    return summary


async def _async_known(client: TraktClient, since: datetime) -> Known:
    known = Known()
    page, previous = 1, None
    while True:
        rows, headers = await client.request(
            "GET", f"/sync/history?start_at={iso(since)}&limit={PAGE_SIZE}&page={page}"
        )
        # Trakt may give fewer lines a page than asked: only an empty page, or
        # the number of pages it announces, tells the end. A page that repeats
        # the one before comes from a server that does not page at all.
        if not rows or rows == previous:
            return known
        for row in rows:
            media = _from_trakt(row)
            at = _parse(row.get("watched_at"))
            if media and at:
                known.add(media, at)
        try:
            if page >= int(headers["X-Pagination-Page-Count"]):
                return known
        except (KeyError, ValueError):
            pass
        page, previous = page + 1, rows


def _parse(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
