"""The Plex history next to what was scrobbled live: never the same viewing twice."""

import asyncio
from datetime import UTC, datetime, timedelta
import time

from homeassistant.util import dt as dt_util
import pytest

from custom_components.lastfm_scrobbler.video.media import MOVIE, Media
from custom_components.lastfm_scrobbler.video.tracker import Playback, Tracker

from .test_video import PLEX, plex, plex_player, trakt  # noqa: F401
from .test_video_features import trakt_movie, viewed
from .test_video_units import PLEX_MOVIE
from .video_helpers import PLAYER, plex_movie, setup_video, show, wait

FILM = Media(MOVIE, "Heat", 1995, (("imdb", "tt1"),))


@pytest.fixture(autouse=True)
def utc(monkeypatch):
    """A server in UTC: frozen time and the local time of plexapi then agree."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def keep_what_is_sent(trakt):  # noqa: F811
    """Like Trakt, answer the history with every line that was posted."""

    def rows(url):
        if int(url.query.get("page", 1)) > 1:
            return []
        return [
            {"type": "movie", "watched_at": movie["watched_at"], "movie": movie}
            for body in trakt.posted("/sync/history")
            for movie in body.get("movies", [])
        ]

    trakt.answers["/sync/history"] = rows


def plays(trakt):  # noqa: F811
    return [
        movie["watched_at"]
        for body in trakt.posted("/sync/history")
        for movie in body.get("movies", [])
    ]


async def watch_live(hass, freezer, trakt, **options):  # noqa: F811
    """Play the two hour film until it counts."""
    keep_what_is_sent(trakt)
    plex_player(hass)
    entry = await setup_video(hass, **PLEX, **options)
    show(hass, media_duration=7200, **PLEX_MOVIE)
    await hass.async_block_till_done(wait_background_tasks=True)
    await wait(hass, freezer, 72 * options.get("scrobble_percentage", 80) + 20)
    assert len(plays(trakt)) == 1
    return entry


async def plex_marks_it_watched(hass, plex, entry):  # noqa: F811
    plex.rows = [viewed(plex_movie(), dt_util.utcnow())]
    hass.states.async_set(PLAYER, "unavailable")
    return await entry.runtime_data.async_sync_history()


async def test_counted_at_half_then_marked_by_plex_near_the_end(hass, freezer, trakt, plex):  # noqa: F811
    entry = await watch_live(hass, freezer, trakt, scrobble_percentage=50)
    await wait(hass, freezer, 48 * 60)
    summary = await plex_marks_it_watched(hass, plex, entry)
    assert (summary["already_present"], len(plays(trakt))) == (1, 1)


async def test_long_pause_before_the_end(hass, freezer, trakt, plex):  # noqa: F811
    entry = await watch_live(hass, freezer, trakt)
    show(hass, "paused", position=5800, media_duration=7200, **PLEX_MOVIE)
    await wait(hass, freezer, 3 * 3600)
    show(hass, position=5800, media_duration=7200, **PLEX_MOVIE)
    await wait(hass, freezer, 12 * 60)
    summary = await plex_marks_it_watched(hass, plex, entry)
    assert (summary["already_present"], len(plays(trakt))) == (1, 1)


async def test_end_watched_the_next_evening(hass, freezer, trakt, plex):  # noqa: F811
    entry = await watch_live(hass, freezer, trakt)
    hass.states.async_set(PLAYER, "unavailable")
    await wait(hass, freezer, 20)
    freezer.tick(timedelta(hours=22))
    show(hass, position=6100, media_duration=7200, **PLEX_MOVIE)
    await wait(hass, freezer, 900)
    assert len(plays(trakt)) == 1
    summary = await plex_marks_it_watched(hass, plex, entry)
    assert (summary["already_present"], len(plays(trakt))) == (1, 1)
    # Still known after a restart of Home Assistant.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    trakt.answers["/sync/history"] = []
    summary = await entry.runtime_data.async_import_history(
        dt_util.utcnow() - timedelta(days=3), True
    )
    assert summary["to_add"] == 0


async def test_second_viewing_days_later_is_imported(hass, freezer, trakt, plex):  # noqa: F811
    entry = await watch_live(hass, freezer, trakt)
    hass.states.async_set(PLAYER, "unavailable")
    await wait(hass, freezer, 20)
    freezer.tick(timedelta(days=3))
    summary = await plex_marks_it_watched(hass, plex, entry)
    assert (summary["pushed"], len(plays(trakt))) == (1, 2)


async def test_watch_still_waiting_for_trakt_is_not_imported(hass, freezer, trakt, plex):  # noqa: F811
    plex_player(hass)
    entry = await setup_video(hass, **PLEX)
    show(hass, media_duration=7200, position=5700, **PLEX_MOVIE)
    await hass.async_block_till_done(wait_background_tasks=True)
    trakt.statuses["/sync/history"] = 503
    await wait(hass, freezer, 130)
    assert entry.runtime_data.pending == 1
    # Trakt answers again, and the history sync runs before the next retry.
    del trakt.statuses["/sync/history"]
    trakt.calls.clear()
    entry.runtime_data.tracker.history = []
    summary = await plex_marks_it_watched(hass, plex, entry)
    assert (summary["already_present"], summary["to_add"]) == (1, 0)
    await wait(hass, freezer, 700)
    assert (len(plays(trakt)), entry.runtime_data.pending) == (1, 0)


async def test_two_imports_at_once_send_once(hass, trakt, plex, aioclient_mock):  # noqa: F811
    keep_what_is_sent(trakt)
    entry = await setup_video(hass, **PLEX)
    plex.rows = [viewed(plex_movie(), datetime(2026, 7, 14, 19, 30, tzinfo=UTC))]
    answer = trakt._handle

    async def slow(method, url, data):
        response = await answer(method, url, data)
        await asyncio.sleep(0.05)
        return response

    for mock in aioclient_mock._mocks:
        mock.side_effect = slow
    since = datetime(2026, 7, 1, tzinfo=UTC)
    scrobbler = entry.runtime_data
    await asyncio.gather(
        scrobbler.async_import_history(since, False),
        scrobbler.async_import_history(since, False),
    )
    assert len(plays(trakt)) == 1


async def test_history_of_trakt_is_read_to_its_last_page(hass, trakt, plex):  # noqa: F811
    seen = datetime(2026, 7, 14, 19, 30, tzinfo=UTC)
    trakt.page_size = 250
    trakt.answers["/sync/history"] = [
        trakt_movie(seen - timedelta(hours=hour), imdb=f"tt9{hour}") for hour in range(250)
    ] + [trakt_movie(seen, imdb="tt2222222")]
    plex.rows = [viewed(plex_movie(), seen)]
    entry = await setup_video(hass, **PLEX)
    summary = await entry.runtime_data.async_import_history(datetime(2026, 7, 1, tzinfo=UTC), True)
    assert (summary["already_present"], summary["to_add"]) == (1, 0)
    assert trakt.paths().count("/sync/history") == 2


def test_viewing_that_goes_on_after_it_counted_is_noted():
    tracker = Tracker(80)
    for second in range(0, 6000, 10):
        tracker.observe([Playback("tv", FILM, True, second, 7200)], second)
    (watch,) = tracker.history
    assert (watch.watched_at, watch.seen_until) == (5760, 5990)
