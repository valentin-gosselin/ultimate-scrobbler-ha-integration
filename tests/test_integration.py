"""Tests in a running Home Assistant."""

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pylast
import pytest
from homeassistant.config_entries import ConfigEntryState, ConfigSubentryData
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.lastfm_scrobbler.const import DOMAIN

PLAYER = "media_player.hifi"
SCROBBLER = "media_player.my_scrobbler"
SERVER = "http://koito.test:4110/apis/listenbrainz"

# Exactly what version 1.6.0 stores.
V1_DATA = {
    "name": "My Scrobbler",
    "api_key": "key",
    "api_secret": "secret",
    "session_key": "session",
    "scrobble_percentage": 50,
    "update_now_playing": True,
    "all_players": True,
    "entity_id": [],
    "check_entity": [],
    "provider_filter_mode": "off",
    "provider_filter_list": [],
}


def koito():
    return ConfigSubentryData(
        data={"type": "listenbrainz", "url": SERVER, "token": "t"},
        subentry_type="destination",
        title="Koito",
        unique_id="koito",
    )


@pytest.fixture
def lastfm():
    """Replace the calls to Last.fm."""
    calls = SimpleNamespace(scrobbles=[], playing=[], error=None)

    def scrobble(self, **fields):
        if calls.error:
            raise calls.error
        calls.scrobbles.append(fields)

    def playing(self, **fields):
        calls.playing.append(fields["title"])

    with (
        patch.object(pylast.LastFMNetwork, "scrobble", scrobble),
        patch.object(pylast.LastFMNetwork, "update_now_playing", playing),
    ):
        yield calls


async def setup(hass, subentries=(), **data):
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="My Scrobbler",
        data=V1_DATA | data,
        subentries_data=subentries,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def play(hass, title="Creep", state="playing", entity_id=PLAYER, **attributes):
    hass.states.async_set(
        entity_id,
        state,
        {
            "media_content_type": "music",
            "media_artist": "Radiohead",
            "media_title": title,
            "media_duration": 200,
        }
        | attributes,
    )


async def wait(hass, freezer, seconds):
    for _ in range(0, seconds, 10):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)


async def test_entry_of_version_1_works_unchanged(hass, freezer, lastfm):
    entry = await setup(hass)
    registry = er.async_get(hass)
    assert registry.async_get(SCROBBLER).unique_id == f"{DOMAIN}-My Scrobbler"

    started = int(dt_util.utcnow().timestamp())
    play(hass)
    await wait(hass, freezer, 60)
    assert hass.states.get(SCROBBLER).state == "playing"
    assert hass.states.get(SCROBBLER).attributes["media_title"] == "Creep"
    assert lastfm.playing == ["Creep"]
    assert lastfm.scrobbles == []

    await wait(hass, freezer, 140)
    assert [item["title"] for item in lastfm.scrobbles] == ["Creep"]
    assert abs(lastfm.scrobbles[0]["timestamp"] - started) <= 1

    play(hass, state="idle")
    await hass.async_block_till_done()
    assert hass.states.get(SCROBBLER).state == "idle"
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_nobody_home(hass, freezer, lastfm):
    await setup(hass, check_entity=["binary_sensor.home"])
    play(hass)
    await wait(hass, freezer, 150)
    assert lastfm.scrobbles == lastfm.playing == []

    hass.states.async_set("binary_sensor.home", "on")
    play(hass, "Karma Police")
    await wait(hass, freezer, 150)
    assert [item["title"] for item in lastfm.scrobbles] == ["Karma Police"]


@pytest.mark.parametrize("all_players", [True, False])
async def test_phone_counts_away_from_home(hass, freezer, lastfm, all_players):
    """Somebody else plays music at home while the user listens outside."""
    phone = "media_player.phone"
    await setup(
        hass,
        all_players=all_players,
        entity_id=[PLAYER],
        check_entity=["person.me"],
        personal_players=[phone],
    )
    hass.states.async_set("person.me", "not_home")
    play(hass, "Speaker")
    play(hass, "Phone", entity_id=phone)
    await wait(hass, freezer, 120)
    assert [item["title"] for item in lastfm.scrobbles] == ["Phone"]

    hass.states.async_set("person.me", "home")
    play(hass, state="idle", entity_id=phone)
    await wait(hass, freezer, 120)
    assert [item["title"] for item in lastfm.scrobbles] == ["Phone", "Speaker"]


async def test_other_scrobblers_are_not_players(hass, freezer, lastfm):
    """Two entries watching everything must not feed each other."""
    await setup(hass)
    er.async_get(hass).async_get_or_create(
        "media_player", DOMAIN, "other", suggested_object_id="other"
    )
    play(hass, "Echo", entity_id="media_player.other")
    await wait(hass, freezer, 150)
    assert lastfm.scrobbles == []


async def test_all_destinations_receive_the_listen(
    hass, freezer, lastfm, aioclient_mock
):
    aioclient_mock.post(f"{SERVER}/1/submit-listens", json={"status": "ok"})
    await setup(hass, [koito()])
    play(hass)
    await wait(hass, freezer, 120)
    types = [call[2]["listen_type"] for call in aioclient_mock.mock_calls]
    assert types == ["playing_now", "single"]
    assert len(lastfm.scrobbles) == 1


async def test_tidal_skipped_for_lastfm_only(hass, freezer, lastfm, aioclient_mock):
    """Tidal scrobbles to Last.fm by itself, but not to the other services."""
    aioclient_mock.post(f"{SERVER}/1/submit-listens", json={"status": "ok"})
    await setup(
        hass,
        [koito()],
        provider_filter_mode="blocklist",
        provider_filter_list=["tidal--DLk"],
    )
    # The same playback is also shown by a player that hides the provider.
    play(hass, entity_id="media_player.a_mirror")
    play(hass, media_content_id="tidal--DLk://track/1")
    await wait(hass, freezer, 120)
    assert lastfm.scrobbles == []
    assert aioclient_mock.mock_calls[-1][2]["listen_type"] == "single"

    play(hass, "Local", entity_id="media_player.a_mirror")
    play(hass, "Local", media_content_id="plex://track/2")
    await wait(hass, freezer, 120)
    assert [item["title"] for item in lastfm.scrobbles] == ["Local"]


@pytest.mark.parametrize(
    ("mode", "listed", "streamed", "scrobbled"),
    [
        ("blocklist", "spotify", "spotify--AbC", False),
        ("blocklist", "spotify--AbC", "spotify--AbC", False),
        ("blocklist", "spotify", "filesystem_local--X", True),
        ("blocklist", "library", "spotify--AbC", False),
        ("allowlist", "spotify", "spotify--AbC", True),
        ("allowlist", "spotify", "filesystem_local--X", False),
        ("blocklist", "spotify", None, True),
    ],
)
async def test_filter_on_a_track_of_the_library(
    hass, freezer, lastfm, mode, listed, streamed, scrobbled
):
    """The player says "library", the queue knows the real provider (#26)."""
    uri = "library://track/300"
    details = SimpleNamespace(provider=streamed) if streamed else None
    queue = SimpleNamespace(
        current_item=SimpleNamespace(uri=uri, streamdetails=details)
    )
    mass = MockConfigEntry(domain="music_assistant")
    mass.runtime_data = SimpleNamespace(
        mass=SimpleNamespace(providers=[], player_queues={"q": queue})
    )
    mass.add_to_hass(hass)
    await setup(hass, provider_filter_mode=mode, provider_filter_list=[listed])
    play(hass, media_content_id=uri, active_queue="q", mass_player_type="player")
    await wait(hass, freezer, 120)
    assert bool(lastfm.scrobbles) is scrobbled
    assert bool(lastfm.playing) is scrobbled


async def test_outage_survives_a_reload(
    hass, freezer, lastfm, aioclient_mock, hass_storage
):
    aioclient_mock.post(f"{SERVER}/1/submit-listens", json={"status": "ok"})
    entry = await setup(hass, [koito()], update_now_playing=False)
    lastfm.error = pylast.NetworkError(None, OSError("down"))
    play(hass)
    await wait(hass, freezer, 110)
    # One service being down does not delay the other.
    assert len(aioclient_mock.mock_calls) == 1
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 1

    await hass.config_entries.async_unload(entry.entry_id)
    saved = hass_storage[f"{DOMAIN}.{entry.entry_id}"]["data"]
    assert len(saved["pending"]["main"]) == 1

    lastfm.error = None
    await hass.config_entries.async_setup(entry.entry_id)
    await wait(hass, freezer, 150)
    # Sent once, and the track still playing is not counted again.
    assert len(lastfm.scrobbles) == 1
    assert len(aioclient_mock.mock_calls) == 1
    assert hass.states.get(SCROBBLER).attributes["pending_scrobbles"] == 0


async def test_revoked_session_asks_to_connect_again(hass, freezer, lastfm):
    lastfm.error = pylast.WSError(None, "9", "Invalid session key")
    entry = await setup(hass)
    play(hass)
    await wait(hass, freezer, 120)
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == "reauth"
    assert flow["context"]["entry_id"] == entry.entry_id


async def test_revoked_token_of_a_destination(hass, freezer, lastfm, aioclient_mock):
    aioclient_mock.post(f"{SERVER}/1/submit-listens", status=401)
    entry = await setup(hass, [koito()])
    play(hass)
    await wait(hass, freezer, 120)
    (subentry_id,) = entry.subentries
    issue = f"auth_{entry.entry_id}_{subentry_id}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue)


@pytest.mark.parametrize(
    ("domain", "warned"), [("lastfm_scrobble", True), ("listenbrainz_scrobble", False)]
)
async def test_music_assistant_scrobbling_too(hass, lastfm, domain, warned):
    plugin = SimpleNamespace(domain=domain, name="Scrobbler", type="plugin")
    mass = MockConfigEntry(domain="music_assistant")
    mass.runtime_data = SimpleNamespace(mass=SimpleNamespace(providers=[plugin]))
    mass.add_to_hass(hass)
    entry = await setup(hass)
    issue = f"mass_duplicates_{entry.entry_id}"
    assert bool(ir.async_get(hass).async_get_issue(DOMAIN, issue)) is warned


async def test_removing_the_entry_deletes_its_file(hass, lastfm, hass_storage):
    entry = await setup(hass)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{entry.entry_id}" not in hass_storage
