"""Tokens and writes: what must hold when Trakt and Home Assistant cross."""

import asyncio
from datetime import timedelta
import time

from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_video import PLEX, plex, plex_player, trakt  # noqa: F401
from .test_video_units import PLEX_MOVIE
from .video_helpers import setup_video, show, video_data, wait

WEEK = 7 * 86400


def answer_with(aioclient_mock, handle):
    for mock in aioclient_mock._mocks:
        mock.side_effect = handle


async def test_reload_while_the_token_is_renewed(hass, trakt, aioclient_mock):  # noqa: F811
    """Trakt has replaced the refresh token: its answer must not be lost."""
    valid = {"refresh": "refresh-1"}
    asked = []
    answered = asyncio.Event()
    usual = trakt._handle

    async def handle(method, url, data):
        if url.path != "/oauth/token":
            return await usual(method, url, data)
        asked.append(data["refresh_token"])
        if data["refresh_token"] != valid["refresh"]:
            return trakt._answer(method, url, 400, {})
        valid["refresh"] = f"refresh-{len(asked) + 1}"
        token = {
            "access_token": f"access-{len(asked) + 1}",
            "refresh_token": valid["refresh"],
            "created_at": int(time.time()),
            "expires_in": WEEK,
        }
        await answered.wait()
        return trakt._answer(method, url, 200, token)

    answer_with(aioclient_mock, handle)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Movies and shows",
        data=video_data(
            enable_stats=True, created_at=time.time() - 6.5 * 86400, expires_in=WEEK
        ),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await asyncio.sleep(0.05)
    assert asked == ["refresh-1"]

    # The user changes an option while Trakt has not answered yet.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "scrobble_percentage": 70}
    )
    await asyncio.sleep(0.05)
    answered.set()
    await hass.async_block_till_done(wait_background_tasks=True)

    assert asked == ["refresh-1"]
    assert entry.data["refresh_token"] == valid["refresh"] == "refresh-2"
    assert entry.data["scrobble_percentage"] == 70
    assert entry.runtime_data.tracker.percentage == 70
    assert hass.config_entries.flow.async_progress() == []
    # And the reloaded entry works with the new token.
    await entry.runtime_data.client.get("/users/settings")
    assert asked == ["refresh-1"]


async def test_tokens_of_one_day_are_renewed_at_half_their_life(hass, freezer, trakt):  # noqa: F811
    entry = await setup_video(hass, expires_in=86400)
    client = entry.runtime_data.client
    for _ in range(5):
        await client.get("/users/settings")
    assert trakt.refreshes == []
    freezer.tick(timedelta(hours=13))
    for _ in range(5):
        await client.get("/users/settings")
    assert len(trakt.refreshes) == 1


async def test_watch_trakt_took_without_answering_is_not_sent_again(
    hass, freezer, trakt, plex, aioclient_mock  # noqa: F811
):
    plex_player(hass)
    taken = []
    usual = trakt._handle

    async def handle(method, url, data):
        response = await usual(method, url, data)
        if url.path == "/sync/history" and method.upper() == "POST":
            taken.append(data["movies"][0])
            if len(taken) == 1:
                raise TimeoutError
        if url.path == "/sync/history" and "end_at" in url.query:
            rows = [{"type": "movie", "watched_at": movie["watched_at"], "movie": movie} for movie in taken]
            return trakt._answer(method, url, 200, rows)
        return response

    answer_with(aioclient_mock, handle)
    entry = await setup_video(hass, **PLEX)
    show(hass, media_duration=7200, position=5700, **PLEX_MOVIE)
    await hass.async_block_till_done(wait_background_tasks=True)
    await wait(hass, freezer, 300)
    assert len(taken) == 1
    assert entry.runtime_data.pending == 0


async def test_watch_trakt_did_not_take_is_sent_again(hass, freezer, trakt, plex):  # noqa: F811
    plex_player(hass)
    entry = await setup_video(hass, **PLEX)
    show(hass, media_duration=7200, position=5700, **PLEX_MOVIE)
    await hass.async_block_till_done(wait_background_tasks=True)
    trakt.statuses["/sync/history"] = 503
    await wait(hass, freezer, 100)
    assert entry.runtime_data.pending == 1
    del trakt.statuses["/sync/history"]
    trakt.calls.clear()
    await wait(hass, freezer, 300)
    assert entry.runtime_data.pending == 0
    assert trakt.paths().count("/sync/history") == 1
    assert len(trakt.posted("/sync/history")) == 1
