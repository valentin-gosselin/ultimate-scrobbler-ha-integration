"""Sensors, actions, card, history import and isolation from music."""

import time
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.lastfm_scrobbler.const import DOMAIN
from custom_components.lastfm_scrobbler.video.plex import to_utc
from custom_components.lastfm_scrobbler.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .test_integration import V1_DATA, lastfm, play  # noqa: F401
from .test_integration import setup as setup_music
from .test_integration import wait as wait_music
from .test_video import PLEX, plex, trakt  # noqa: F401
from .video_helpers import (
    PLAYER,
    SCROBBLER,
    plex_episode,
    plex_movie,
    setup_video,
    show,
    video_data,
    wait,
)

ALL_SENSORS = {
    "enable_upcoming": True,
    "enable_next_to_watch": True,
    "enable_watchlist": True,
    "enable_stats": True,
    "enable_recommendations": True,
}
HEAT = {"title": "Heat", "year": 1995, "ids": {"trakt": 1, "imdb": "tt0113277"}}
DARK = {"title": "Dark", "year": 2017, "ids": {"trakt": 2, "tvdb": 334824}}


def sensor(hass, name):
    return hass.states.get(f"sensor.movies_and_shows_{name}")


async def test_sensors(hass, trakt):
    trakt.answers |= {
        "/calendars/my/shows/2026-12-24/30": [
            {
                "first_aired": "2026-12-25T02:00:00.000Z",
                "episode": {"season": 3, "number": 1, "title": "Back"},
                "show": DARK,
            },
            {"episode": {"season": 0, "number": 9, "title": "Extra"}, "show": DARK},
        ],
        "/calendars/my/movies/2026-12-24/30": [{"released": "2026-12-30", "movie": HEAT}],
        "/sync/watched/shows": [
            {"show": DARK, "last_watched_at": "2026-12-01T20:00:00.000Z"},
            {"show": {"title": "Done", "ids": {"trakt": 3}}, "last_watched_at": "2026"},
        ],
        "/shows/2/progress/watched": {
            "aired": 26,
            "completed": 10,
            "next_episode": {"season": 2, "number": 1, "title": "Beginnings"},
        },
        "/shows/3/progress/watched": {"aired": 8, "completed": 8, "next_episode": None},
        "/shows/2": {**DARK, "rating": 8.74},
        "/sync/watchlist": [{"type": "movie", "movie": HEAT}],
        "/users/me/stats": {
            "movies": {"watched": 100, "plays": 120, "minutes": 12000},
            "episodes": {"watched": 900, "plays": 950, "minutes": 40000},
            "shows": {"watched": 50},
        },
        "/recommendations/shows": [DARK],
        "/recommendations/movies": [HEAT],
    }
    with freeze(2026, 12, 24):
        await setup_video(hass, **ALL_SENSORS)

    # Specials are not episodes somebody waits for.
    assert sensor(hass, "upcoming_shows").state == "1"
    data = sensor(hass, "upcoming_shows").attributes["data"]
    assert data[1]["title"] == "Dark"
    assert sensor(hass, "upcoming_movies").attributes["next_title"] == "Heat"
    assert sensor(hass, "next_to_watch").state == "1"
    assert sensor(hass, "next_to_watch").attributes["shows"] == [
        {
            "show": "Dark",
            "season": 2,
            "number": 1,
            "episode_title": "Beginnings",
            "aired_episodes": 26,
            "watched_episodes": 10,
        }
    ]
    assert sensor(hass, "watchlist").attributes["items"][0]["title"] == "Heat"
    assert sensor(hass, "stats").state == "1000"
    assert sensor(hass, "stats").attributes["total_days"] == 36.1
    assert sensor(hass, "recommended_shows").state == "1"
    assert sensor(hass, "recommended_movies").attributes["items"][0]["title"] == "Heat"
    assert sensor(hass, "status").state == "ok"
    assert hass.states.get("button.movies_and_shows_sync_plex_history")


def freeze(year, month, day):
    from freezegun import freeze_time  # noqa: PLC0415

    return freeze_time(datetime(year, month, day, 12, tzinfo=UTC))


async def test_zero_stats_with_a_history_are_not_shown_as_zero(hass, trakt):
    # What Trakt answers for some accounts, whatever they watched.
    trakt.answers["/users/me/stats"] = {
        "movies": {"watched": 0, "plays": 0, "minutes": 0},
        "episodes": {"watched": 0, "plays": 0, "minutes": 0},
    }
    trakt.item_count = 8295
    entry = await setup_video(hass, enable_stats=True)
    assert sensor(hass, "stats").state == "unknown"
    assert sensor(hass, "stats").attributes["reliable"] is False
    assert sensor(hass, "stats").attributes["episodes_plays"] == 8295

    # A new account really has nothing.
    trakt.item_count = 0
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert sensor(hass, "stats").state == "0"


async def test_one_group_failing_leaves_the_others(hass, trakt):
    trakt.statuses["/sync/watchlist"] = 500
    await setup_video(hass, enable_stats=True, enable_watchlist=True)
    assert sensor(hass, "watchlist").state == "unavailable"
    assert sensor(hass, "stats").state == "0"


async def test_trakt_down_at_start_does_not_block(hass, freezer, trakt):
    trakt.status = 503
    entry = await setup_video(hass, **ALL_SENSORS)
    assert entry.state is ConfigEntryState.LOADED
    assert sensor(hass, "stats").state == "unavailable"
    assert hass.states.get(SCROBBLER).state == "idle"
    trakt.status = None
    await wait(hass, freezer, 3 * 3600 + 10)
    assert sensor(hass, "stats").state == "0"


async def test_actions(hass, trakt):
    entry = await setup_video(hass, enable_watchlist=True)
    call = hass.services.async_call
    await call(
        DOMAIN,
        "add_to_watchlist",
        {"media_type": "show", "title": "Dark", "tvdb": "334824", "year": 2017},
        blocking=True,
    )
    assert trakt.posted("/sync/watchlist") == [
        {"shows": [{"title": "Dark", "year": 2017, "ids": {"tvdb": 334824}}]}
    ]
    await call(
        DOMAIN,
        "remove_from_watchlist",
        {"media_type": "movie", "imdb": "tt0113277", "config_entry_id": entry.entry_id},
        blocking=True,
    )
    assert trakt.posted("/sync/watchlist/remove") == [
        {"movies": [{"ids": {"imdb": "tt0113277"}}]}
    ]
    # The sensors are read again after a change.
    assert trakt.paths("GET").count("/sync/watchlist") >= 2

    await call(
        DOMAIN,
        "mark_watched",
        {"media_type": "episode", "trakt": "2", "season": 1, "episode": 3},
        blocking=True,
    )
    await call(DOMAIN, "mark_watched", {"media_type": "episode", "tvdb": "9"}, blocking=True)
    await call(DOMAIN, "mark_watched", {"media_type": "movie", "title": "Heat"}, blocking=True)
    assert trakt.posted("/sync/history") == [
        {
            "shows": [
                {
                    "ids": {"trakt": 2},
                    "seasons": [{"number": 1, "episodes": [{"number": 3}]}],
                }
            ]
        },
        {"episodes": [{"ids": {"tvdb": 9}}]},
        {"movies": [{"title": "Heat"}]},
    ]
    with pytest.raises(ServiceValidationError):
        await call(DOMAIN, "mark_watched", {"media_type": "episode"}, blocking=True)
    with pytest.raises(ServiceValidationError):
        await call(DOMAIN, "refresh_data", {"config_entry_id": "other"}, blocking=True)
    await call(DOMAIN, "refresh_data", {}, blocking=True)

    # The actions leave with the last video entry.
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.async_services().get(DOMAIN)


async def test_playback_reported_by_an_automation(hass, freezer, trakt):
    await setup_video(hass, media_players=[])
    report = {
        "player": "android_tv",
        "media_type": "episode",
        "series_title": "Dark",
        "season": 1,
        "episode": 3,
        "tvdb": "334824",
        "duration": 3000,
    }
    call = hass.services.async_call
    await call(DOMAIN, "report_playback", {"state": "playing", "position": 0} | report, blocking=True)
    await wait(hass, freezer, 70)
    assert hass.states.get(SCROBBLER).attributes["media_series_title"] == "Dark"
    await wait(hass, freezer, 2420)
    await call(DOMAIN, "report_playback", {"state": "playing", "position": 2500} | report, blocking=True)
    await wait(hass, freezer, 10)
    assert len(trakt.posted("/sync/history")) == 1
    await call(DOMAIN, "report_playback", {"state": "stopped"} | report, blocking=True)
    await wait(hass, freezer, 10)
    assert hass.states.get(SCROBBLER).state == "idle"


async def test_card_is_served_and_registered(hass, trakt, hass_client):
    assert await async_setup_component(hass, "lovelace", {})
    resources = hass.data["lovelace"].resources
    await resources.async_create_item(
        {"res_type": "module", "url": "/trakt_scrobbler/trakt-card.js?v=1.3.0-10"}
    )
    entry = await setup_video(hass)
    # Ours is added, the one of the absent Trakt Scrobbler is cleaned up.
    assert [item["url"] for item in resources.async_items()] == [
        "/lastfm_scrobbler/trakt-card.js?v=2.0.0"
    ]
    client = await hass_client()
    response = await client.get("/lastfm_scrobbler/trakt-card.js")
    script = await response.text()
    assert 'customElements.get("trakt-card")' in script
    assert 'callService("lastfm_scrobbler", "mark_watched"' in script
    assert "trakt_scrobbler" not in script

    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(resources.async_items()) == 1
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert resources.async_items() == []


async def test_diagnostics_hide_secrets_and_explain(hass, freezer, trakt, plex):
    entry = await setup_video(hass, **PLEX)
    show(hass, media_title="Whatever", app_name="Some app")
    await wait(hass, freezer, 20)
    info = await async_get_config_entry_diagnostics(hass, entry)
    text = str(info)
    for secret in ("access-1", "refresh-1", "plex-token", "192.168.1.2", "trakt-app"):
        assert secret not in text
    assert "matching by title is off" in info["video"]["players"][PLAYER]


# --- Plex history ---------------------------------------------------------


def viewed(item, when):
    """A history row the way plexapi builds it: local time without a zone."""
    item.viewedAt = datetime.fromtimestamp(when.timestamp())
    return item


@pytest.fixture
def paris(monkeypatch):
    """Run as on a server in Paris, with Home Assistant set to another zone."""
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def trakt_movie(when, **ids):
    return {
        "type": "movie",
        "watched_at": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "movie": {"title": "x", "ids": ids},
    }


def trakt_episode(when, season=1, number=5, show=None, **ids):
    return {
        "type": "episode",
        "watched_at": when.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "episode": {"season": season, "number": number, "ids": ids},
        "show": {"title": "Station Eleven", "ids": show or {}},
    }


async def import_history(hass, **data):
    return await hass.services.async_call(
        DOMAIN,
        "import_plex_history",
        {"start_date": "2026-01-01 00:00:00"} | data,
        blocking=True,
        return_response=True,
    )


async def test_history_import_uses_the_real_time(hass, trakt, plex, paris):
    await hass.config.async_set_time_zone("America/New_York")
    seen = datetime(2026, 7, 14, 19, 30, tzinfo=UTC)
    plex.rows = [viewed(plex_movie(), seen), viewed(plex_episode(), seen)]
    await setup_video(hass, **PLEX)

    summary = await import_history(hass)
    assert summary["dry_run"] is True
    assert (summary["found"], summary["to_add"], summary["pushed"]) == (2, 2, 0)
    assert trakt.posted("/sync/history") == []

    summary = await import_history(hass, dry_run=False)
    assert summary["pushed"] == 2
    body = trakt.posted("/sync/history")[0]
    # 21:30 in Paris is 19:30 UTC, whatever the zone of Home Assistant.
    assert body["movies"][0]["watched_at"] == "2026-07-14T19:30:00.000Z"
    assert body["movies"][0]["ids"] == {"imdb": "tt2222222", "tmdb": 222}
    assert body["episodes"][0]["watched_at"] == "2026-07-14T19:30:00.000Z"
    # Only the owner of the token, never the other users of the server.
    assert {call[1] for call in plex.history_calls} == {1}


async def test_history_import_skips_what_trakt_has(hass, trakt, plex, paris):
    seen = datetime(2026, 7, 14, 19, 30, tzinfo=UTC)
    minutes = lambda count: seen + timedelta(minutes=count)  # noqa: E731
    rows = {
        # Scrobbled live, a few minutes before Plex marked it watched.
        1: (plex_movie(1, guids=[], title="Live"), trakt_movie(minutes(-9), tmdb=1)),
        # Imported by a version reading the local time of Plex as UTC: about +2 h.
        2: (plex_movie(2, title="Shifted"), trakt_movie(minutes(119), imdb="tt2")),
        # Same movie, but really watched again the next day.
        3: (plex_movie(3, title="Again"), trakt_movie(minutes(-1440), imdb="tt3")),
        # Another movie at the same time.
        4: (plex_movie(4, title="Other"), trakt_movie(minutes(0), imdb="tt999")),
        # Known by another id than the first one.
        5: (plex_movie(5, title="Second id"), trakt_movie(minutes(3), tmdb=5)),
    }
    for key, (item, _) in rows.items():
        if key != 1:
            item.guids = [
                type(item)(id=f"imdb://tt{key}"),
                type(item)(id=f"tmdb://{key}"),
            ]
    rows[1][0].guids = [type(rows[1][0])(id="tmdb://1")]
    episode = plex_episode(6)
    plex.items = {key: item for key, (item, _) in rows.items()} | {6: episode}
    plex.items[75000] = type(episode)(guids=[type(episode)(id="tvdb://370001")])
    plex.rows = [viewed(item, seen) for item in plex.items.values() if item is not plex.items[75000]]
    # The same viewing twice in Plex is sent once.
    plex.rows.append(viewed(plex_movie(4, title="Other"), minutes(2)))
    trakt.answers["/sync/history"] = [known for _, known in rows.values()] + [
        # The episode is known by its show, season and number only.
        trakt_episode(minutes(-5), show={"tvdb": 370001}, trakt=77)
    ]
    await setup_video(hass, **PLEX)

    summary = await import_history(hass, dry_run=False)
    assert summary["found"] == 7
    assert summary["already_present"] == 5
    body = trakt.posted("/sync/history")[0]
    assert sorted(movie["title"] for movie in body["movies"]) == ["Again", "Other"]
    assert "episodes" not in body


async def test_history_items_plex_did_not_match_are_never_guessed(hass, trakt, plex):
    seen = datetime(2026, 7, 14, 19, 30, tzinfo=UTC)
    plex.items = {
        1: plex_movie(1, title="Heat", year=1995, guids=[]),
        2: plex_movie(2, title="Home video", year=2020, guids=[]),
    }
    plex.rows = [viewed(item, seen) for item in plex.items.values()]
    trakt.answers["/search/movie"] = lambda url: (
        [{"movie": HEAT}] if url.query["query"] == "Heat" else []
    )
    await setup_video(hass, **PLEX)
    summary = await import_history(hass, dry_run=False)
    assert (summary["to_add"], summary["unmatched"]) == (1, 1)
    assert trakt.posted("/sync/history")[0]["movies"][0]["ids"]["imdb"] == "tt0113277"


async def test_automatic_sync_continues_where_it_stopped(hass, freezer, trakt, plex):
    seen = datetime(2026, 7, 14, 19, 30, tzinfo=UTC)
    freezer.move_to(seen + timedelta(hours=1))
    plex.rows = [viewed(plex_movie(), seen)]
    entry = await setup_video(
        hass, auto_sync_history=True, auto_sync_interval_hours=2, **PLEX
    )
    # It never ran: it runs at the start, for the last week.
    assert len(trakt.posted("/sync/history")) == 1
    since = plex.history_calls[0][0]
    assert abs(since - (seen + timedelta(days=-7, hours=1))) < timedelta(minutes=1)
    # Frozen time has no local zone: take the date as the code reads it.
    seen = to_utc(plex.rows[0].viewedAt)
    assert entry.runtime_data.last_sync == seen
    assert sensor(hass, "status").attributes["last_history_sync"] == seen.isoformat()

    # Trakt now has it: nothing is sent twice, and the reading starts there.
    trakt.answers["/sync/history"] = [trakt_movie(seen, imdb="tt2222222")]
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.movies_and_shows_sync_plex_history"},
        blocking=True,
    )
    assert plex.history_calls[-1][0] == seen
    assert len(trakt.posted("/sync/history")) == 1
    # Then every two hours.
    assert len(plex.history_calls) == 2
    await wait(hass, freezer, 3600)
    assert len(plex.history_calls) == 2
    await wait(hass, freezer, 3600 + 300)
    assert len(plex.history_calls) == 3

    # The date survives a restart, which does not sync again before its time.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.last_sync == seen
    assert len(plex.history_calls) == 3


async def test_automatic_sync_survives_a_restart_every_night(hass, freezer, trakt, plex):
    entry = await setup_video(
        hass, auto_sync_history=True, auto_sync_interval_hours=24, **PLEX
    )
    assert len(plex.history_calls) == 1
    for _ in range(3):
        for _ in range(23):
            freezer.tick(timedelta(hours=1))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)
        await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert len(plex.history_calls) == 3


async def test_first_import_is_asked_again_until_it_went_through(hass, trakt, plex):
    plex.rows = [viewed(plex_movie(), datetime(2026, 1, 1, tzinfo=UTC))]
    trakt.status = 503
    entry = await setup_video(hass, import_on_setup=True, **PLEX)
    assert entry.data["import_on_setup"] is True
    assert trakt.posted("/sync/history") == []

    trakt.status = None
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "import_on_setup" not in entry.data
    assert len(trakt.posted("/sync/history")) == 1
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(trakt.posted("/sync/history")) == 1


async def test_plex_down_does_not_block(hass, freezer, trakt, plex):
    plex.error = OSError("no route")
    entry = await setup_video(hass, **PLEX)
    assert entry.state is ConfigEntryState.LOADED
    assert sensor(hass, "status").state == "degraded"
    summary = await import_history(hass)
    assert summary["errors"] == 1
    # It comes back: found again by itself, without a reload.
    plex.error = None
    plex.rows = []
    await wait(hass, freezer, 70)
    assert (await import_history(hass))["errors"] == 0
    assert sensor(hass, "status").state == "ok"


# --- Music and video side by side ----------------------------------------


async def test_music_only_sees_nothing_new(hass, freezer, lastfm):
    with patch(
        "homeassistant.requirements.async_process_requirements"
    ) as install:
        entry = await setup_music(hass)
        play(hass)
        await wait_music(hass, freezer, 150)
    assert len(lastfm.scrobbles) == 1
    assert not install.called
    registry = er.async_get(hass)
    assert [
        item.domain for item in er.async_entries_for_config_entry(registry, entry.entry_id)
    ] == ["media_player"]
    assert not hass.services.async_services().get(DOMAIN)
    assert "lovelace" not in hass.config.components
    assert hass.config_entries.flow.async_progress() == []


async def test_video_that_cannot_start_leaves_music_alone(hass, freezer, lastfm):
    video = MockConfigEntry(domain=DOMAIN, title="Films", data=video_data())
    video.add_to_hass(hass)
    with patch(
        "custom_components.lastfm_scrobbler.video.async_setup_entry",
        side_effect=ImportError("a broken library"),
    ):
        music = await setup_music(hass)
        await hass.async_block_till_done()
        assert video.state is ConfigEntryState.SETUP_ERROR
        assert music.state is ConfigEntryState.LOADED
        play(hass)
        await wait_music(hass, freezer, 150)
    assert len(lastfm.scrobbles) == 1


async def test_both_kinds_side_by_side(hass, freezer, lastfm, trakt):
    trakt.status = 503
    music = await setup_music(hass)
    video = await setup_video(hass)
    assert music.state is video.state is ConfigEntryState.LOADED
    play(hass)
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000, position=5000)
    await wait(hass, freezer, 150)
    # Trakt is down: the movie waits, the music is scrobbled.
    assert len(lastfm.scrobbles) == 1
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 1
    assert hass.states.get("media_player.my_scrobbler").attributes[
        "pending_scrobbles"
    ] == 0
    # Removing the video entry leaves the music one as it is.
    await hass.config_entries.async_remove(video.entry_id)
    await hass.async_block_till_done()
    assert music.state is ConfigEntryState.LOADED


async def test_plexapi_is_installed_on_demand_in_the_version_of_core(hass):
    from custom_components.lastfm_scrobbler.video import plex as plex_module  # noqa: PLC0415

    hass.config.skip_pip = False
    with patch.object(plex_module, "async_process_requirements") as install:
        await plex_module.async_ensure_plexapi(hass)
    (requirement,) = install.call_args.args[2]
    # Whatever the core Plex integration pins, so that both can live together.
    assert requirement.startswith("PlexAPI==")
    assert install.call_args.args[1] == DOMAIN


async def test_refused_account_asks_to_sign_in_again_from_the_sensors(hass, trakt):
    trakt.status = 401
    trakt.refresh_status = 401
    entry = await setup_video(hass, enable_stats=True)
    assert entry.state is ConfigEntryState.LOADED
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
