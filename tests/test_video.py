"""Movies and shows in a running Home Assistant."""

from unittest.mock import MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_video_units import PLEX_EPISODE, PLEX_MOVIE
from .video_helpers import (
    PLAYER,
    SCROBBLER,
    SHOW,
    FakeAccount,
    FakePlexServer,
    FakeTrakt,
    plex_episode,
    plex_movie,
    setup_video,
    show,
    wait,
)

PLEX = {"plex_server_url": "http://192.168.1.2:32400", "plex_token": "plex-token"}
SEARCH_MOVIE = [
    {
        "movie": {
            "title": "The Devil Wears Prada 2",
            "year": 2026,
            "ids": {"trakt": 9001, "imdb": "tt2222222"},
            "runtime": 120,
        }
    },
    {"movie": {"title": "The Devil Wears Prada", "year": 2006, "ids": {"trakt": 9000}}},
]
SEARCH_SHOW = [
    {"show": {"title": "Station Eleven", "year": 2021, "ids": {"trakt": 500}}}
]


@pytest.fixture
def trakt(aioclient_mock):
    return FakeTrakt(aioclient_mock)


@pytest.fixture
def plex():
    FakePlexServer.items = {75424: plex_episode(), 93970: plex_movie(), 75000: SHOW}
    FakePlexServer.rows = []
    FakePlexServer.error = None
    FakePlexServer.history_calls = []
    def reachable(address, timeout=None):
        if address[0] != "192.168.1.2":
            raise OSError("unreachable")
        return MagicMock()

    with (
        patch("plexapi.server.PlexServer", FakePlexServer),
        patch("plexapi.myplex.MyPlexAccount", FakeAccount),
        patch("socket.create_connection", reachable),
    ):
        yield FakePlexServer


def plex_player(hass, entity_id=PLAYER):
    """Register a player as the Plex integration does."""
    er.async_get(hass).async_get_or_create(
        "media_player",
        "plex",
        entity_id,
        suggested_object_id=entity_id.removeprefix("media_player."),
    )


async def test_plex_episode_resolved_on_the_server(hass, freezer, trakt, plex):
    plex_player(hass)
    await setup_video(hass, **PLEX)
    show(hass, media_duration=2700, **PLEX_EPISODE)
    # The server is asked in a thread: let it answer before time moves.
    await hass.async_block_till_done(wait_background_tasks=True)
    await wait(hass, freezer, 60)

    state = hass.states.get(SCROBBLER)
    assert state.state == "playing"
    assert state.attributes["media_series_title"] == "Station Eleven"
    assert state.attributes["media_title"] == "L'aéroport de Severn City"
    assert (state.attributes["media_season"], state.attributes["media_episode"]) == (
        "1",
        "5",
    )
    # The ids of the show come from the show itself, not from the episode.
    assert trakt.posted("/scrobble/start") == [
        {
            "show": {
                "title": "Station Eleven",
                "ids": {"tmdb": 105001, "tvdb": 370001},
            },
            "episode": {"season": 1, "number": 5},
            "progress": 0.0,
        }
    ]
    assert trakt.posted("/sync/history") == []

    await wait(hass, freezer, 2140)
    show(hass, position=2200, media_duration=2700, **PLEX_EPISODE)
    await wait(hass, freezer, 10)
    sent = trakt.posted("/sync/history")
    assert len(sent) == 1
    assert sent[0]["episodes"][0]["ids"] == {"imdb": "tt1111111", "tvdb": 8500001}

    # Plex players become unavailable as soon as playback ends.
    hass.states.async_set(PLAYER, "unavailable")
    await wait(hass, freezer, 10)
    assert hass.states.get(SCROBBLER).state == "idle"
    assert hass.states.get(SCROBBLER).attributes["last_scrobble"] == (
        "Station Eleven S01E05"
    )
    assert len(trakt.posted("/sync/history")) == 1
    # Nothing to pause on Trakt once the episode counted.
    assert trakt.posted("/scrobble/pause") == []


async def test_plex_movie_without_a_server_is_found_by_title_and_year(
    hass, freezer, trakt
):
    plex_player(hass)
    trakt.answers["/search/movie"] = SEARCH_MOVIE
    trakt.answers["/movies/9000/translations/fr"] = []
    await setup_video(hass)
    show(hass, media_duration=7200, **PLEX_MOVIE)
    await wait(hass, freezer, 20)
    # "Le Diable s'habille en Prada 2" is no English title: nothing is guessed.
    assert hass.states.get(SCROBBLER).state == "idle"
    assert trakt.posted("/scrobble/start") == []

    hass.config.language = "fr"
    trakt.answers["/movies/9001/translations/fr"] = [
        {"title": "Le Diable s'habille en Prada 2", "language": "fr"}
    ]
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    await hass.config_entries.async_reload(entry.entry_id)
    await wait(hass, freezer, 70)
    assert hass.states.get(SCROBBLER).attributes["media_title"] == (
        "The Devil Wears Prada 2"
    )
    await wait(hass, freezer, 5940)
    show(hass, position=6000, media_duration=7200, **PLEX_MOVIE)
    await wait(hass, freezer, 10)
    assert trakt.posted("/sync/history")[0]["movies"][0]["ids"] == {
        "trakt": 9001,
        "imdb": "tt2222222",
    }


async def test_plex_episode_without_a_server_is_found_by_show_season_episode(
    hass, freezer, trakt
):
    plex_player(hass)
    trakt.answers["/search/show"] = SEARCH_SHOW
    trakt.answers["/shows/500/seasons/1/episodes/5"] = {"title": "x", "runtime": 45}
    await setup_video(hass)
    show(hass, media_duration=2700, **PLEX_EPISODE)
    await wait(hass, freezer, 70)
    await wait(hass, freezer, 2140)
    show(hass, position=2200, media_duration=2700, **PLEX_EPISODE)
    await wait(hass, freezer, 10)
    assert trakt.posted("/sync/history") == [
        {
            "shows": [
                {
                    "title": "Station Eleven",
                    "year": 2021,
                    "ids": {"trakt": 500},
                    "seasons": [
                        {
                            "number": 1,
                            "episodes": [
                                {
                                    "number": 5,
                                    "watched_at": trakt.posted("/sync/history")[0][
                                        "shows"
                                    ][0]["seasons"][0]["episodes"][0]["watched_at"],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    ]


async def test_two_shows_of_the_same_name_are_not_guessed(hass, freezer, trakt):
    plex_player(hass)
    trakt.answers["/search/show"] = [
        {"show": {"title": "Station Eleven", "year": 2021, "ids": {"trakt": 500}}},
        {"show": {"title": "Station Eleven", "year": 1999, "ids": {"trakt": 501}}},
    ]
    entry = await setup_video(hass)
    show(hass, **PLEX_EPISODE)
    await wait(hass, freezer, 100)
    assert trakt.paths("POST") == []
    assert "not sure which one" in entry.runtime_data.decisions[PLAYER]


async def test_players_without_ids_need_the_option(hass, freezer, trakt):
    trakt.answers["/search/show"] = SEARCH_SHOW
    attributes = {
        "media_title": "Whatever",
        "media_series_title": "Station Eleven",
        "media_season": 1,
        "media_episode": 5,
        "media_duration": 2700,
        "app_name": "Some TV app",
    }
    # An entry taken over from Trakt Scrobbler has no such option: off.
    entry = await setup_video(hass)
    show(hass, **attributes)
    await wait(hass, freezer, 30)
    assert trakt.calls == []
    assert "matching by title is off" in entry.runtime_data.decisions[PLAYER]

    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "match_by_title": True}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    await wait(hass, freezer, 30)
    assert len(trakt.posted("/scrobble/start")) == 1
    # A title alone, with neither year nor length, is never enough.
    show(hass, media_title="Heat", media_content_type="movie")
    await wait(hass, freezer, 30)
    assert "needs a year or a length" in entry.runtime_data.decisions[PLAYER]


async def test_ids_given_by_the_player_need_no_lookup(hass, freezer, trakt):
    await setup_video(hass)
    show(
        hass,
        media_title="Heat",
        media_content_type="movie",
        media_duration=6000,
        imdb_id="tt0113277",
        position=5000,
    )
    await wait(hass, freezer, 70)
    assert trakt.paths("GET") == []
    assert trakt.posted("/sync/history")[0]["movies"][0]["ids"] == {"imdb": "tt0113277"}


async def test_outage_survives_a_reload(hass, freezer, trakt, hass_storage):
    entry = await setup_video(hass)
    trakt.status = 503
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000, position=5000)
    await wait(hass, freezer, 70)
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 1

    hass.states.async_set(PLAYER, "idle")
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 1
    watched_at = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]["pending"][
        "trakt"
    ][0]["watched_at"]

    trakt.status = None
    await wait(hass, freezer, 3600)
    sent = [body for body in trakt.posted("/sync/history") if body]
    assert len(sent[-1]["movies"]) == 1
    # Sent with the time it was watched, not the time Trakt came back.
    assert sent[-1]["movies"][0]["watched_at"].startswith(
        __import__("datetime")
        .datetime.fromtimestamp(watched_at, __import__("datetime").UTC)
        .strftime("%Y-%m-%dT%H:%M:%S")
    )
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 0


async def test_token_is_renewed_and_saved(hass, freezer, trakt):
    entry = await setup_video(hass, created_at=1, expires_in=10, enable_stats=True)
    # Expired: renewed before the first request, the new pair saved at once.
    assert len(trakt.refreshes) == 1
    assert trakt.refreshes[0]["refresh_token"] == "refresh-1"
    assert entry.data["access_token"] == "access-2"
    assert entry.data["refresh_token"] == "refresh-2"
    # Saving tokens does not reload the entry.
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.movies_and_shows_status").state == "ok"

    # Refused although not expired: renewed once, then tried again.
    trakt.statuses["/sync/watchlist"] = 401
    with pytest.raises(Exception, match="401"):
        await hass.services.async_call(
            DOMAIN,
            "add_to_watchlist",
            {"media_type": "movie", "imdb": "tt1"},
            blocking=True,
        )
    assert entry.data["refresh_token"] == "refresh-3"
    assert len(trakt.posted("/sync/watchlist")) == 2


async def test_refused_token_asks_to_sign_in_again(hass, freezer, trakt):
    trakt.refresh_status = 401
    trakt.status = 401
    entry = await setup_video(hass)
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000, position=5000)
    await wait(hass, freezer, 70)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 1
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_followed_players_only_unless_all_are_asked(hass, freezer, trakt):
    heat = {"media_title": "Heat", "imdb_id": "tt0113277", "media_duration": 6000}
    await setup_video(hass)
    show(hass, entity_id="media_player.other", position=5000, **heat)
    await wait(hass, freezer, 70)
    assert trakt.calls == []


async def test_all_players_with_exclusions(hass, freezer, trakt):
    heat = {"media_title": "Heat", "imdb_id": "tt0113277", "media_duration": 6000}
    alien = {"media_title": "Alien", "imdb_id": "tt0078748", "media_duration": 6000}
    await setup_video(
        hass,
        media_players=[],
        all_players=True,
        excluded_players=["media_player.kids"],
    )
    show(hass, entity_id="media_player.kids", position=5000, **heat)
    show(hass, entity_id="media_player.other", position=5000, **alien)
    await wait(hass, freezer, 70)
    assert [body["movies"][0]["title"] for body in trakt.posted("/sync/history")] == [
        "Alien"
    ]
    # Its own entity shows a movie too, and is not a player to follow.
    assert hass.states.get(SCROBBLER).attributes["media_title"] == "Alien"


async def test_conditions(hass, freezer, trakt):
    await setup_video(hass, check_entity=["binary_sensor.home"])
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000, position=5000)
    await wait(hass, freezer, 70)
    assert trakt.calls == []
    hass.states.async_set("binary_sensor.home", "on")
    await wait(hass, freezer, 70)
    assert len(trakt.posted("/sync/history")) == 1


async def test_watching_status_can_be_turned_off(hass, freezer, trakt):
    await setup_video(hass, update_watching=False)
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000, position=5000)
    await wait(hass, freezer, 70)
    assert trakt.paths("POST") == ["/sync/history"]


async def test_pause_is_told_to_trakt(hass, freezer, trakt):
    heat = {"media_title": "Heat", "imdb_id": "tt0113277", "media_duration": 6000}
    await setup_video(hass)
    show(hass, position=600, **heat)
    await wait(hass, freezer, 20)
    show(hass, "paused", position=620, **heat)
    await wait(hass, freezer, 10)
    assert hass.states.get(SCROBBLER).state == "paused"
    assert trakt.paths("POST") == ["/scrobble/start", "/scrobble/pause"]
    assert trakt.posted("/scrobble/pause")[0]["progress"] == 10.3


async def test_followed_players_silent_for_weeks_raise_a_repair(hass, freezer, trakt):
    await setup_video(hass)
    issues = ir.async_get(hass)
    episode = {"media_series_title": "Dark", "media_content_type": "tvshow"}
    # The followed player is unavailable, as Plex players are when idle.
    hass.states.async_set(PLAYER, "unavailable")
    for _ in range(20):
        show(hass, entity_id="media_player.new_tv", **episode)
        await wait(hass, freezer, 70)
        hass.states.async_set("media_player.new_tv", "idle")
        freezer.tick(86400)
        await wait(hass, freezer, 10)
    issue = next(iter(issues.issues.values()))
    assert issue.translation_key == "followed_players_silent"
    assert issue.translation_placeholders["players"] == "media_player.new_tv"

    # The followed player gives something usable: all is well.
    show(hass, media_title="Heat", imdb_id="tt0113277", media_duration=6000)
    await wait(hass, freezer, 20)
    assert not issues.issues


async def test_nothing_watched_elsewhere_raises_nothing(hass, freezer, trakt):
    await setup_video(hass)
    hass.states.async_set(PLAYER, "unavailable")
    # Music elsewhere, for a month.
    hass.states.async_set(
        "media_player.hifi", "playing", {"media_content_type": "music"}
    )
    for _ in range(30):
        freezer.tick(86400)
        await wait(hass, freezer, 70)
    assert not ir.async_get(hass).issues


async def test_title_lookup_during_an_outage_is_the_one_thing_lost(hass, freezer, trakt):
    """Stated in the readme: what needs Trakt to be recognised cannot wait for it."""
    trakt.status = 503
    entry = await setup_video(hass, match_by_title=True)
    show(hass, media_title="Heat", year=1995, media_content_type="movie", media_duration=6000)
    await wait(hass, freezer, 5990)
    assert entry.runtime_data.pending == 0
    assert "Trakt could not be asked" in entry.runtime_data.decisions[PLAYER]
