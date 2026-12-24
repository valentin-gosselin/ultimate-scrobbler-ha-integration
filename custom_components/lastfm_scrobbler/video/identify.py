"""Find out what a player is showing, without ever guessing.

In order: the ids the player gives, then the Plex server, then a search on
Trakt by title. A title is only accepted when exactly one result has that very
title and fits what the player says (the year or the length of a movie, the
season and episode of a show). Otherwise nothing is scrobbled, and the reason
is kept for the debug log and the diagnostics.
"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any
from urllib.parse import quote

from .media import EPISODE, MOVIE, Media, make_ids, normalize
from .plex import EXCLUDED, Plex
from .source import Raw
from .trakt import TraktClient, TraktError, TraktNotFound

# Results of a search looked at, and those whose translation is checked.
SEARCH_LIMIT = 10
TRANSLATED_LIMIT = 5
# A failed search is tried again after this long.
RETRY_SECONDS = 15 * 60
CACHE_SIZE = 500


class Identifier:
    """Identify playbacks for one video entry."""

    def __init__(
        self,
        client: TraktClient,
        plex: Plex | None,
        language: str,
        match_by_title: bool,
    ) -> None:
        """Use this account, this server and these preferences."""
        self._client = client
        self._plex = plex
        self._language = language.split("-")[0].lower()
        self._match_by_title = match_by_title
        self._searches: dict[tuple, tuple[Media | None, str, float]] = {}

    async def identify(self, raw: Raw) -> tuple[Media | None, str]:
        """Return the item, or None and why."""
        if (key := raw.plex_key) and self._plex:
            found = await self._plex.async_lookup(key)
            if found is EXCLUDED:
                return None, "in a Plex library that is not selected"
            if isinstance(found, Media):
                if found.ids or found.episode_ids:
                    return found, "identified by the Plex server"
                # An item Plex did not match: its title is still the right one.
                return await self.find(found, raw.duration)

        if raw.kind != EPISODE and raw.ids and raw.title:
            return Media(MOVIE, raw.title, raw.year, raw.ids), "ids given by the player"
        if (
            raw.kind == EPISODE
            and (raw.ids or raw.episode_ids)
            and (raw.episode_ids or None not in (raw.season, raw.episode))
        ):
            media = Media(
                EPISODE,
                raw.series or raw.title or "",
                ids=raw.ids,
                season=raw.season,
                number=raw.episode,
                episode_title=raw.title,
                episode_ids=raw.episode_ids,
            )
            return media, "ids given by the player"

        if raw.server is None and not self._match_by_title:
            return None, "no ids, and matching by title is off for this kind of player"
        if raw.series and None not in (raw.season, raw.episode):
            wanted = Media(EPISODE, raw.series, season=raw.season, number=raw.episode)
        elif raw.kind != EPISODE and raw.title:
            wanted = Media(MOVIE, raw.title, raw.year)
        else:
            return None, "no ids, and neither show + season + episode nor a movie title"
        return await self.find(wanted, raw.duration)

    async def find(self, wanted: Media, duration: int | None) -> tuple[Media | None, str]:
        """Look a title up on Trakt and return its only exact match."""
        key = (*wanted.key, wanted.year, round((duration or 0) / 60))
        if (known := self._searches.get(key)) and (
            known[0] or time.monotonic() - known[2] < RETRY_SECONDS
        ):
            return known[0], known[1]
        try:
            if wanted.kind == MOVIE:
                media, reason = await self._find_movie(wanted, duration)
            else:
                media, reason = await self._find_episode(wanted, duration)
        except TraktError as err:
            # Not kept: Trakt will be asked again at the next look.
            return None, f"Trakt could not be asked: {err}"
        if len(self._searches) >= CACHE_SIZE:
            self._searches.clear()
        self._searches[key] = (media, reason, time.monotonic())
        return media, reason

    async def _find_movie(
        self, wanted: Media, duration: int | None
    ) -> tuple[Media | None, str]:
        if not wanted.year and not duration:
            return None, f'"{wanted.title}": a movie title needs a year or a length'
        named = await self._same_title(MOVIE, wanted.title)
        if wanted.year:
            fitting = [item for item in named if item.get("year") == wanted.year]
            # Release years often differ by one between countries.
            fitting = fitting or [
                item for item in named if abs((item.get("year") or 0) - wanted.year) == 1
            ]
        else:
            fitting = [item for item in named if _close(item.get("runtime"), duration, 10)]
        if len(fitting) != 1:
            return None, _why(wanted.title, "movie", named, fitting)
        movie = fitting[0]
        media = Media(MOVIE, movie["title"], movie.get("year"), make_ids(movie["ids"]))
        return media, "found on Trakt by title"

    async def _find_episode(
        self, wanted: Media, duration: int | None
    ) -> tuple[Media | None, str]:
        named = await self._same_title(EPISODE, wanted.title)
        fitting: list[tuple[dict, dict]] = []
        for show in named:
            try:
                episode = await self._client.get(
                    f"/shows/{show['ids']['trakt']}/seasons/{wanted.season}"
                    f"/episodes/{wanted.number}?extended=full"
                )
            except TraktNotFound:
                continue
            fitting.append((show, episode or {}))
        if len(fitting) > 1 and duration:
            # Two shows of the same name: the length of the episode may tell.
            fitting = [
                pair for pair in fitting if _close(pair[1].get("runtime"), duration, 25)
            ]
        if len(fitting) != 1:
            return None, _why(wanted.title, "show", named, fitting)
        show, episode = fitting[0]
        media = replace(
            wanted,
            title=show["title"],
            year=show.get("year"),
            ids=make_ids(show["ids"]),
            episode_title=episode.get("title"),
        )
        return media, "found on Trakt by title"

    async def _same_title(self, kind: str, title: str) -> list[dict[str, Any]]:
        """Return the results of a search that carry exactly this title."""
        what = "show" if kind == EPISODE else MOVIE
        found = await self._client.get(
            f"/search/{what}?query={quote(title)}"
            f"&fields=title,translations,aliases&extended=full&limit={SEARCH_LIMIT}"
        )
        items = [row[what] for row in found or [] if row.get(what, {}).get("ids")]
        wanted = normalize(title)
        same = [item for item in items if normalize(item.get("title") or "") == wanted]
        if self._language == "en":
            return same
        # The title may be the one of the user's language.
        for item in items[:TRANSLATED_LIMIT]:
            if item in same:
                continue
            try:
                translations = await self._client.get(
                    f"/{what}s/{item['ids']['trakt']}/translations/{self._language}"
                )
            except TraktNotFound:
                continue
            if any(
                normalize(row.get("title") or "") == wanted for row in translations or []
            ):
                same.append(item)
        return same


def _close(runtime_minutes: Any, duration: int | None, percent: int) -> bool:
    """Whether a length given by Trakt fits the one of the player."""
    if not runtime_minutes or not duration:
        return False
    return abs(runtime_minutes * 60 - duration) <= max(300, duration * percent / 100)


def _why(title: str, what: str, named: list, fitting: list) -> str:
    if not named:
        return f'no {what} with the exact title "{title}" on Trakt'
    if not fitting:
        return f'"{title}" exists on Trakt, but not with this year, length or episode'
    return f'{len(fitting)} {what}s fit "{title}" on Trakt: not sure which one'
