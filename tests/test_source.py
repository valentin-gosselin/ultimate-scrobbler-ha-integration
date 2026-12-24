"""Tests for the reading of media_player attributes."""

from datetime import UTC, datetime

import pytest

from custom_components.lastfm_scrobbler.source import ProviderFilter, read_player, read_position

NOW = 1_800_000_000


def read(music_only=False, **attributes):
    base = {"media_artist": "Radiohead", "media_title": "Creep", "media_duration": 240}
    return read_player(
        "media_player.x",
        base | attributes,
        NOW,
        music_only=music_only,
    )


def test_complete_metadata():
    seen = read(
        media_album_name="Pablo Honey",
        media_album_artist="Various Artists",
        media_position=30,
        media_position_updated_at=datetime.fromtimestamp(NOW - 5, UTC),
    )
    assert seen.track.album_artist == "Various Artists"
    assert (seen.track.duration, seen.position, seen.stale) == (240, 35, False)


@pytest.mark.parametrize("missing", ["media_artist", "media_title"])
@pytest.mark.parametrize("value", [None, "", " ", []])
def test_incomplete_metadata_is_ignored(missing, value):
    assert read(**{missing: value}) is None


@pytest.mark.parametrize(
    ("artist", "mass", "expected"),
    [
        (["Guns N' Roses", "Slash"], None, "Guns N' Roses"),
        ("Guns N' Roses", "player", "Guns N' Roses"),
        ("Daft Punk/Pharrell", "player", "Daft Punk"),
        ("Daft Punk/Pharrell", None, "Daft Punk/Pharrell"),
        ("AC/DC", "player", "AC/DC"),
    ],
)
def test_artist(artist, mass, expected):
    assert read(media_artist=artist, mass_player_type=mass).track.artist == expected


def test_radio_album_and_duration_are_dropped():
    track = read(
        mass_player_type="player",
        media_content_id="library://radio/4",
        media_album_name="FIP",
        media_duration=99999,
    ).track
    assert (track.album, track.duration) == (None, None)


def test_station_jingle_is_not_scrobbled():
    seen = read(media_artist="FIP Info", media_album_name="FIP", media_duration=None)
    assert not seen.allowed


def test_self_titled_album_is_scrobbled():
    assert read(media_artist="Metallica", media_album_name="Metallica").allowed


def test_video_is_ignored_only_when_watching_every_player():
    assert read(media_content_type="video", music_only=True) is None
    assert read(media_content_type="video")


def test_player_stuck_past_the_end_is_stale():
    assert read(media_position=10, media_position_updated_at=NOW - 3600).stale


@pytest.mark.parametrize(
    ("mode", "providers", "content", "allowed"),
    [
        ("off", ["tidal"], "tidal--A://track/1", True),
        ("blocklist", ["Tidal "], "tidal--A://track/1", False),
        ("blocklist", ["tidal--A"], "tidal--A://track/1", False),
        ("blocklist", ["tidal--B"], "tidal--A://track/1", True),
        ("blocklist", ["tidal"], None, True),
        ("allowlist", ["tidal"], "tidal--A://track/1", True),
        ("allowlist", ["tidal"], "plex://track/1", False),
        ("allowlist", ["tidal"], "/library/metadata/1", True),
    ],
)
def test_provider_filter(mode, providers, content, allowed):
    chosen = ProviderFilter.create(mode, providers)
    provider = read(media_content_id=content).provider
    assert chosen.allows({provider} if provider else ()) is allowed


def test_position_time_given_as_text():
    then = datetime.fromtimestamp(NOW - 5, UTC)
    for text, expected in (
        (then.isoformat(), 15),
        (then.isoformat().replace("+00:00", "Z"), 15),
        (then.replace(tzinfo=None).isoformat(), None),
        ("yesterday", None),
    ):
        attributes = {"media_position": 10, "media_position_updated_at": text}
        assert read_position(attributes, NOW) == expected


def test_jingle_verdict_is_a_guess_except_for_a_radio_of_music_assistant():
    guess = read(media_artist="Metallica", media_album_name="Metallica", media_duration=None)
    assert (guess.allowed, guess.guessed) == (False, True)
    radio = read(
        media_artist="FIP Info",
        media_album_name="FIP",
        media_duration=300,
        mass_player_type="player",
        media_content_id="library://radio/1",
    )
    assert (radio.allowed, radio.guessed) == (False, False)
