"""Tests of the video logic that needs no Home Assistant."""

from custom_components.lastfm_scrobbler.video.media import (
    EPISODE,
    MOVIE,
    Media,
    Watch,
    load_watch,
    normalize,
    save_watch,
)
from custom_components.lastfm_scrobbler.video.source import (
    looks_like_video,
    read_player,
)
from custom_components.lastfm_scrobbler.video.tracker import Playback, Tracker

FILM = Media(MOVIE, "Heat", 1995, (("imdb", "tt0113277"),))
EPISODE_5 = Media(EPISODE, "Station Eleven", season=1, number=5)
EPISODE_6 = Media(EPISODE, "Station Eleven", season=1, number=6)


def watch(tracker, media, start, end, position, duration=6000, player="tv", step=10):
    """Play from a position for a while, and return what counted."""
    counted = []
    for now in range(start, end + 1, step):
        update = tracker.observe(
            [Playback(player, media, True, position + now - start, duration)], now
        )
        counted += update.watched
    return counted


def test_titles_compare_without_case_accents_and_punctuation():
    assert normalize("Amélie") == normalize("amelie")
    assert normalize("Law & Order") == normalize("Law and Order")
    assert normalize("Bref.") == "bref"
    assert normalize("Alien") != normalize("Aliens")


def test_counts_once_past_the_percentage():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 4700, 0) == []
    counted = watch(tracker, FILM, 4710, 5500, 4710)
    assert [item.media for item in counted] == [FILM]
    assert counted[0].watched_at == 4800


def test_seeking_to_the_end_is_not_watching():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 20, 5900) == []
    # Staying there is.
    assert len(watch(tracker, FILM, 30, 100, 5930)) == 1


def test_watched_in_two_sittings():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 3000, 0) == []
    tracker.observe([], 3010)
    # The next evening, resumed where it stopped.
    assert len(watch(tracker, FILM, 90_000, 92_000, 3000)) == 1


def test_trailers_and_extras_do_not_count():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 280, 0, duration=280) == []
    short = Media(EPISODE, "Bref.", season=1, number=1)
    assert len(watch(tracker, short, 300, 400, 0, duration=100)) == 1
    assert watch(tracker, FILM, 500, 900, 0, duration=None) == []


def test_two_players_at_once_both_count():
    tracker = Tracker(80)
    counted = []
    for now in range(0, 3000, 10):
        update = tracker.observe(
            [
                Playback("living_room", EPISODE_5, True, now, 2700),
                Playback("bedroom", FILM, True, now + 4000, 6000),
            ],
            now,
        )
        counted += update.watched
        if now == 0:
            # Trakt shows one item: the one of the first player.
            assert update.start == (EPISODE_5, 0.0)
    assert {item.media for item in counted} == {EPISODE_5, FILM}


def test_same_item_on_two_players_counts_once():
    tracker = Tracker(80)
    counted = []
    for now in range(0, 3000, 10):
        update = tracker.observe(
            [
                Playback("cast", EPISODE_5, True, now, 2700),
                Playback("plex", EPISODE_5, True, now, 2700),
            ],
            now,
        )
        counted += update.watched
    assert len(counted) == 1


def test_episode_watched_again_counts_again():
    tracker = Tracker(80)
    assert len(watch(tracker, EPISODE_5, 0, 2700, 0, duration=2700)) == 1
    # Another one in between, then the first again, days later.
    assert len(watch(tracker, EPISODE_6, 2710, 5400, 0, duration=2700)) == 1
    assert len(watch(tracker, EPISODE_5, 400_000, 402_700, 0, duration=2700)) == 1
    # And again at once, from the start.
    assert len(watch(tracker, EPISODE_5, 402_710, 405_400, 0, duration=2700)) == 1


def test_end_credits_after_a_restart_do_not_count_again():
    tracker = Tracker(80)
    assert len(watch(tracker, EPISODE_5, 0, 2400, 0, duration=2700)) == 1
    restarted = Tracker(80, history=tracker.history)
    assert watch(restarted, EPISODE_5, 2500, 2700, 2500, duration=2700) == []


def test_player_vanishing_at_the_end_still_counts():
    tracker = Tracker(80)
    assert watch(tracker, EPISODE_5, 0, 2150, 0, duration=2700) == []
    # Unavailable 15 seconds later, without a last update: 2165 > 2160.
    update = tracker.observe([], 2165)
    assert [item.media for item in update.watched] == [EPISODE_5]
    assert update.pause is None


def test_watching_status_follows_play_and_pause():
    tracker = Tracker(80)
    assert tracker.observe([Playback("tv", FILM, True, 0, 6000)], 0).start
    update = tracker.observe([Playback("tv", FILM, False, 600, 6000)], 10)
    assert update.pause == (FILM, 10.0)
    assert tracker.current.playing is False
    assert tracker.observe([Playback("tv", FILM, True, 600, 6000)], 20).start
    tracker.observe([], 30)
    assert tracker.current is None


def test_watch_survives_storage():
    item = Watch(Media(EPISODE, "Dark", 2017, (("tvdb", "1"),), 1, 2, "Lies"), 1234)
    assert load_watch(save_watch(item)) == item
    assert item.watched_at_iso == "1970-01-01T00:20:34.000Z"


def test_bodies_sent_to_trakt():
    assert FILM.scrobble_body() == {
        "movie": {"title": "Heat", "year": 1995, "ids": {"imdb": "tt0113277"}}
    }
    episode = Media(EPISODE, "Dark", ids=(("tvdb", "9"),), season=1, number=2)
    assert episode.history_body("T") == {
        "shows": [
            {
                "title": "Dark",
                "ids": {"tvdb": 9},
                "seasons": [
                    {"number": 1, "episodes": [{"number": 2, "watched_at": "T"}]}
                ],
            }
        ]
    }
    own = Media(EPISODE, "Dark", season=1, number=2, episode_ids=(("imdb", "tt9"),))
    assert own.history_body("T") == {
        "episodes": [{"ids": {"imdb": "tt9"}, "watched_at": "T"}]
    }
    assert own.scrobble_body() == {"episode": {"ids": {"imdb": "tt9"}}}


# Exactly what the Plex integration of Home Assistant shows while playing.
PLEX_EPISODE = {
    "media_title": "L'aéroport de Severn City",
    "media_series_title": "Station Eleven",
    "media_season": 1,
    "media_episode": 5,
    "media_content_type": "tvshow",
    "media_content_id": 75424,
}
PLEX_MOVIE = {
    "media_title": "Le Diable s'habille en Prada 2 (2026)",
    "media_content_type": "movie",
    "media_content_id": 93970,
}


def test_plex_player_episode():
    raw = read_player("media_player.plex", "playing", PLEX_EPISODE, 0, "plex")
    assert (raw.kind, raw.series, raw.season, raw.episode) == (
        EPISODE,
        "Station Eleven",
        1,
        5,
    )
    assert raw.server == "plex"
    assert raw.plex_key == "75424"


def test_plex_player_movie_has_the_year_in_its_title():
    raw = read_player("media_player.plex", "playing", PLEX_MOVIE, 0, "plex")
    assert (raw.kind, raw.title, raw.year) == (
        MOVIE,
        "Le Diable s'habille en Prada 2",
        2026,
    )
    assert raw.plex_key == "93970"
    # A number alone is not a Plex key on another kind of player.
    assert read_player("media_player.tv", "playing", PLEX_MOVIE, 0).plex_key is None


def test_attributes_of_any_type_are_survived():
    for value in (None, 12, 1.5, [], {}, True, "None", ""):
        attributes = {
            name: value
            for name in (
                "media_title",
                "media_series_title",
                "media_season",
                "media_episode",
                "media_content_type",
                "media_content_id",
                "media_duration",
                "media_position",
                "media_position_updated_at",
                "app_name",
                "year",
                "imdb_id",
            )
        }
        read_player("media_player.any", "playing", attributes, 0)
        read_player("media_player.any", "paused", attributes, 0, "plex")
        looks_like_video("playing", attributes)


def test_apple_tv_gives_numbers_as_text():
    attributes = {
        "media_title": "Pilot",
        "media_series_title": "Severance",
        "media_season": "1",
        "media_episode": "None",
        "media_content_type": "tvshow",
    }
    raw = read_player("media_player.apple_tv", "playing", attributes, 0, "apple_tv")
    assert (raw.season, raw.episode, raw.server) == (1, None, None)


def test_kodi_gives_ids_as_content_id():
    attributes = {
        "media_title": "Heat",
        "media_content_type": "movie",
        "media_content_id": {"imdb": "tt0113277", "tmdb": 949},
    }
    raw = read_player("media_player.kodi", "playing", attributes, 0, "kodi")
    assert raw.ids == (("imdb", "tt0113277"), ("tmdb", "949"))
    episode = attributes | {"media_content_type": "tvshow", "media_season": 1}
    raw = read_player("media_player.kodi", "playing", episode, 0, "kodi")
    assert raw.episode_ids and not raw.ids


def test_music_and_youtube_are_ignored():
    assert read_player("media_player.a", "playing", {"media_title": "x"}, 0)
    for attributes in (
        {"media_title": "x", "media_content_type": "music"},
        {"media_title": "x", "app_name": "YouTube"},
        {"media_title": "x", "media_content_id": "https://youtu.be/abc"},
        {},
    ):
        assert read_player("media_player.a", "playing", attributes, 0) is None
    assert read_player("media_player.a", "idle", {"media_title": "x"}, 0) is None


def test_skipping_to_the_end_after_a_minute_is_not_watching():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 70, 0) == []
    # From the first minute straight to the last ten.
    assert watch(tracker, FILM, 80, 600, 5400) == []


def test_skipping_credits_and_a_recap_still_counts():
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 2000, 0) == []
    assert len(watch(tracker, FILM, 2010, 4300, 2600)) == 1


def test_player_starting_at_zero_before_resuming_where_one_stopped():
    """The first part was seen another day, or before Home Assistant knew."""
    tracker = Tracker(80)
    assert watch(tracker, FILM, 0, 10, 0) == []
    assert len(watch(tracker, FILM, 20, 1500, 3600)) == 1
