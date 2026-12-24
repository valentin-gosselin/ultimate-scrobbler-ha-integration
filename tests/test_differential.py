"""The same sequences of player states, given to 1.6.0 and to this version.

The code of 1.6.0 is read from the history of the repository, polled every
10 seconds as Home Assistant did. Skipped where that history is not there.
"""

from datetime import timedelta
import importlib.util
from pathlib import Path
import subprocess
import sys
import types
from unittest.mock import MagicMock

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_integration import V1_DATA, lastfm  # noqa: F401

RELEASE_1_6_0 = "dd0d139"
HIFI = "media_player.hifi"
MIRROR = "media_player.mirror"


@pytest.fixture(scope="module")
def old(tmp_path_factory):
    """The media_player module of 1.6.0."""
    root = tmp_path_factory.mktemp("v160")
    package = types.ModuleType("v160")
    package.__path__ = [str(root)]
    sys.modules["v160"] = package
    for name in ("const", "media_player"):
        path = f"custom_components/lastfm_scrobbler/{name}.py"
        try:
            code = subprocess.run(
                ["git", "show", f"{RELEASE_1_6_0}:{path}"],
                cwd=Path(__file__).parent,
                capture_output=True,
                check=True,
            ).stdout
        except (OSError, subprocess.CalledProcessError):
            pytest.skip("the history of the repository is not available")
        (root / f"{name}.py").write_bytes(code)
        spec = importlib.util.spec_from_file_location(f"v160.{name}", root / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
    yield sys.modules["v160.media_player"]
    for name in [name for name in sys.modules if name.split(".")[0] == "v160"]:
        del sys.modules[name]


def playing(title, duration, position=0, artist="Radiohead", album="Pablo Honey", **more):
    attributes = {
        "media_artist": artist,
        "media_title": title,
        "media_album_name": album,
        "position": position,
        **more,
    }
    if duration:
        attributes["media_duration"] = duration
    return ("playing", attributes)


async def both(hass, freezer, lastfm, old, timeline, **data):  # noqa: F811
    """Return what 1.6.0 and this version scrobble for (seconds, states) steps."""
    config = V1_DATA | {"all_players": False, "entity_id": [HIFI]} | data
    entry = MockConfigEntry(domain=DOMAIN, title="My Scrobbler", data=config)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    network = MagicMock()
    before = old.LastFMScrobblerMediaPlayer(
        "x",
        network,
        config["entity_id"],
        config["check_entity"],
        config["scrobble_percentage"],
        False,
        all_players=config["all_players"],
    )
    before.hass = hass
    before.entity_id = "media_player.my_scrobbler"
    for seconds, states in timeline:
        for entity_id, (state, attributes) in states.items():
            attributes = dict(attributes)
            if "position" in attributes:
                attributes["media_position"] = attributes.pop("position")
                attributes["media_position_updated_at"] = dt_util.utcnow()
            hass.states.async_set(entity_id, state, attributes)
        await hass.async_block_till_done()
        for _ in range(0, seconds, 10):
            before.update()
            freezer.tick(timedelta(seconds=10))
            async_fire_time_changed(hass, dt_util.utcnow())
            await hass.async_block_till_done(wait_background_tasks=True)
    then = [
        (call.kwargs["title"], call.kwargs["album"])
        for call in network.scrobble.call_args_list
    ]
    now = [(item["title"], item.get("album")) for item in lastfm.scrobbles]
    return then, now


async def test_three_tracks_in_a_row(hass, freezer, lastfm, old):  # noqa: F811
    then, now = await both(
        hass,
        freezer,
        lastfm,
        old,
        [(240, {HIFI: playing(title, 240)}) for title in ("One", "Two", "Three")],
    )
    assert now == then == [(title, "Pablo Honey") for title in ("One", "Two", "Three")]


async def test_title_published_before_album_and_duration(hass, freezer, lastfm, old):  # noqa: F811
    then, now = await both(
        hass,
        freezer,
        lastfm,
        old,
        [
            (300, {HIFI: playing("Long", 600, album="Long album")}),
            (0, {HIFI: playing("Short", 600, album="Long album")}),
            (200, {HIFI: playing("Short", 200, album="Short album")}),
            (0, {HIFI: playing("Third", 200, album="Short album")}),
            (200, {HIFI: playing("Third", 210, album="Third album")}),
        ],
    )
    assert now == then
    assert now == [("Long", "Long album"), ("Short", "Short album"), ("Third", "Third album")]


async def test_self_titled_album_with_a_mirror_without_duration(hass, freezer, lastfm, old):  # noqa: F811
    mirror = (
        "playing",
        {
            "media_artist": "Metallica",
            "media_title": "Sad But True",
            "media_album_name": "Metallica",
        },
    )
    song = playing("Sad But True", 324, artist="Metallica", album="Metallica")
    for players in ([HIFI, MIRROR], [MIRROR, HIFI]):
        lastfm.scrobbles.clear()
        then, now = await both(
            hass, freezer, lastfm, old, [(300, {HIFI: song, MIRROR: mirror})], entity_id=players
        )
        assert now == [("Sad But True", "Metallica")]
        if players[0] == HIFI:
            assert now == then
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(entry.entry_id)
        hass.states.async_remove(HIFI)
        hass.states.async_remove(MIRROR)
        await hass.async_block_till_done()


async def test_two_hours_of_pause(hass, freezer, lastfm, old):  # noqa: F811
    then, now = await both(
        hass,
        freezer,
        lastfm,
        old,
        [
            (300, {HIFI: playing("Mix", 3600)}),
            (7200, {HIFI: ("paused", {})}),
            (300, {HIFI: playing("Mix", 3600, 300)}),
        ],
    )
    assert now == then == [("Mix", "Pablo Honey")]


async def test_every_player_with_lists_and_a_video(hass, freezer, lastfm, old):  # noqa: F811
    emby = (
        "playing",
        {
            "media_artist": ["Emby A", "B"],
            "media_title": ["T"],
            "media_content_type": "music",
            "media_duration": 200,
            "position": 0,
        },
    )
    television = (
        "playing",
        {
            "media_artist": "Z",
            "media_title": "V",
            "media_content_type": "video",
            "media_duration": 200,
            "position": 0,
        },
    )
    then, now = await both(
        hass,
        freezer,
        lastfm,
        old,
        [(200, {"media_player.a_tv": television, "media_player.emby": emby})],
        entity_id=[],
        all_players=True,
    )
    assert now == then == [("T", None)]
