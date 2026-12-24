"""Entries written by older versions must load with nothing changed."""

from copy import deepcopy

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_integration import V1_DATA, lastfm, play, wait  # noqa: F401

ENTRY_ID = "01JZ1E6Y3M5T8W0N4R2K7Q9XAB"
SUBENTRY_ID = "01K2B7D9F1H3J5M7P9R1T3V5XY"


def stored_entry(data, subentries=()):
    """Return an entry as Home Assistant writes it in core.config_entries."""
    return {
        "created_at": "2026-08-08T10:00:00+00:00",
        "data": deepcopy(data),
        "disabled_by": None,
        "discovery_keys": {},
        "domain": DOMAIN,
        "entry_id": ENTRY_ID,
        "minor_version": 1,
        "modified_at": "2026-08-08T10:00:00+00:00",
        "options": {},
        "pref_disable_new_entities": False,
        "pref_disable_polling": False,
        "source": "user",
        "subentries": list(subentries),
        "title": "My Scrobbler",
        "unique_id": None,
        "version": 1,
    }


async def start(hass, hass_storage, stored):
    """Start Home Assistant on the files of an existing installation."""
    hass_storage["core.config_entries"] = {
        "version": 1,
        "minor_version": 5,
        "key": "core.config_entries",
        "data": {"entries": [stored]},
    }
    await hass.config_entries.async_initialize()
    entry = hass.config_entries.async_get_entry(ENTRY_ID)
    # The user renamed the entity: it must stay where the dashboards expect it.
    er.async_get(hass).async_get_or_create(
        "media_player",
        DOMAIN,
        f"{DOMAIN}-My Scrobbler",
        config_entry=entry,
        suggested_object_id="living_room_scrobbles",
    )
    assert await hass.config_entries.async_setup(ENTRY_ID)
    await hass.async_block_till_done()
    return entry


def assert_untouched(hass, entry, stored):
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version) == (1, 1)
    assert dict(entry.data) == stored["data"]
    assert dict(entry.options) == {}
    assert entry.title == "My Scrobbler"
    registry = er.async_get(hass)
    entities = er.async_entries_for_config_entry(registry, ENTRY_ID)
    assert [(item.entity_id, item.unique_id) for item in entities] == [
        ("media_player.living_room_scrobbles", f"{DOMAIN}-My Scrobbler")
    ]


async def test_entry_of_1_6_0(hass, hass_storage, freezer, lastfm):  # noqa: F811
    stored = stored_entry(V1_DATA | {"entity_id": ["media_player.hifi"]})
    entry = await start(hass, hass_storage, stored)
    assert_untouched(hass, entry, stored)

    play(hass)
    await wait(hass, freezer, 120)
    assert [item["title"] for item in lastfm.scrobbles] == ["Creep"]
    assert hass.states.get("media_player.living_room_scrobbles").state == "playing"
    assert_untouched(hass, entry, stored)


async def test_entry_of_2_0_0_with_its_queue(
    hass, hass_storage, freezer, lastfm, aioclient_mock  # noqa: F811
):
    """A second destination and listens saved during an outage."""
    server = "http://koito.test:4110/apis/listenbrainz"
    aioclient_mock.post(f"{server}/1/submit-listens", json={"status": "ok"})
    waiting = {
        "listened_at": 1780000000,
        "artist": "Portishead",
        "title": "Roads",
        "album": "Dummy",
        "album_artist": None,
        "duration": 305,
    }
    hass_storage[f"{DOMAIN}.{ENTRY_ID}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{ENTRY_ID}",
        "data": {
            "history": [waiting],
            "pending": {"main": [waiting], SUBENTRY_ID: [waiting]},
        },
    }
    subentry = {
        "data": {
            "type": "listenbrainz",
            "url": server,
            "token": "t",
            "provider_filter_mode": "off",
            "provider_filter_list": [],
        },
        "subentry_id": SUBENTRY_ID,
        "subentry_type": "destination",
        "title": "Koito",
        "unique_id": "koito",
    }
    stored = stored_entry(V1_DATA | {"personal_players": []}, [subentry])
    entry = await start(hass, hass_storage, stored)
    await wait(hass, freezer, 10)

    assert_untouched(hass, entry, stored)
    assert list(entry.subentries) == [SUBENTRY_ID]
    assert dict(entry.subentries[SUBENTRY_ID].data) == subentry["data"]
    assert [(item["title"], item["timestamp"]) for item in lastfm.scrobbles] == [
        ("Roads", 1780000000)
    ]
    (sent,) = aioclient_mock.mock_calls
    assert sent[2]["payload"][0]["listened_at"] == 1780000000
    assert hass.states.get("media_player.living_room_scrobbles").attributes[
        "pending_scrobbles"
    ] == 0


async def test_entry_of_1_6_0_then_movies_and_shows_are_added(
    hass, hass_storage, freezer, lastfm, aioclient_mock  # noqa: F811
):
    from .test_video_flow import connect_trakt  # noqa: PLC0415
    from .video_helpers import FakeTrakt, show  # noqa: PLC0415

    trakt = FakeTrakt(aioclient_mock)
    stored = stored_entry(V1_DATA | {"entity_id": ["media_player.hifi"]})
    entry = await start(hass, hass_storage, stored)

    result = await connect_trakt(hass, trakt)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "plex_skip"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    video = result["result"]
    assert video.state is ConfigEntryState.LOADED
    assert_untouched(hass, entry, stored)

    # Both work at the same time, each with its own players.
    play(hass)
    show(
        hass,
        media_title="Heat",
        imdb_id="tt0113277",
        media_duration=6000,
        position=5000,
    )
    await wait(hass, freezer, 120)
    assert [item["title"] for item in lastfm.scrobbles] == ["Creep"]
    assert len(trakt.posted("/sync/history")) == 1
    assert hass.states.get("media_player.living_room_scrobbles").state == "playing"
    assert hass.states.get("media_player.films").attributes["media_title"] == "Heat"

    # Reloading or removing the new entry changes nothing for the old one.
    await hass.config_entries.async_remove(video.entry_id)
    await hass.async_block_till_done()
    assert_untouched(hass, entry, stored)
