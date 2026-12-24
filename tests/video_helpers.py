"""Fake Trakt, fake Plex and helpers shared by the video tests."""

import re
import time
from datetime import timedelta
from types import SimpleNamespace

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.lastfm_scrobbler.const import DOMAIN

PLAYER = "media_player.plex_tv"
SCROBBLER = "media_player.movies_and_shows"


def video_data(**changes):
    """What a video entry stores."""
    return {
        "kind": "video",
        "client_id": "id",
        "client_secret": "trakt-app-secret",
        "access_token": "access-1",
        "refresh_token": "refresh-1",
        "created_at": time.time(),
        "expires_in": 7 * 86400 * 4,
        "media_players": [PLAYER],
        "scrobble_percentage": 80,
        "update_watching": True,
        # The sensors have their own tests.
        "enable_upcoming": False,
        "enable_next_to_watch": False,
    } | changes


class FakeTrakt:
    """Answer the Trakt API and remember what was asked."""

    def __init__(self, mock):
        self.calls = []
        # Path -> JSON, or a function of the URL returning JSON.
        self.answers = {}
        # Status to answer instead, for everything or by path.
        self.status = None
        self.statuses = {}
        self.item_count = 0
        self.page_size = 1000
        self.tokens = 1
        self.refresh_status = 200
        self.refreshes = []
        # Whether the user typed the device code on the website.
        self.authorized = False
        self.post_answers = {}
        everything = re.compile(r"https://api\.trakt\.tv/.*")
        mock.get(everything, side_effect=self._handle)
        mock.post(everything, side_effect=self._handle)

    def posted(self, path):
        return [
            body
            for method, called, body in self.calls
            if method == "POST" and called == path
        ]

    def paths(self, method="GET"):
        return [called for used, called, _ in self.calls if used == method]

    async def _handle(self, method, url, data):
        path = url.path
        if path == "/oauth/token":
            self.refreshes.append(data)
            if self.refresh_status != 200:
                return self._answer(method, url, self.refresh_status, {})
            self.tokens += 1
            return self._answer(
                method,
                url,
                200,
                {
                    "access_token": f"access-{self.tokens}",
                    "refresh_token": f"refresh-{self.tokens}",
                    "created_at": int(time.time()),
                    "expires_in": 7 * 86400,
                },
            )
        if path == "/oauth/device/code":
            return self._answer(
                method,
                url,
                200,
                {
                    "device_code": f"device-{self.tokens}",
                    "user_code": "ABCD1234",
                    "verification_url": "https://trakt.tv/activate",
                    "expires_in": 600,
                    "interval": 5,
                },
            )
        if path == "/oauth/device/token":
            if not self.authorized:
                return self._answer(method, url, self.status or 400, {})
            return self._answer(
                method,
                url,
                200,
                {
                    "access_token": "access-1",
                    "refresh_token": "refresh-1",
                    "created_at": int(time.time()),
                    "expires_in": 7 * 86400,
                },
            )
        self.calls.append((method.upper(), path, data))
        status = self.statuses.get(path, self.status)
        if status:
            return self._answer(method, url, status, {})
        answers = self.answers if method.upper() == "GET" else self.post_answers
        if path in answers:
            answer = answers[path]
            if callable(answer):
                return self._answer(method, url, 200, answer(url))
            if isinstance(answer, list) and "page" in url.query:
                # Trakt never gives more than this many lines a page.
                size = min(int(url.query.get("limit", 10)), self.page_size)
                page = int(url.query["page"])
                return self._answer(
                    method,
                    url,
                    200,
                    answer[(page - 1) * size : page * size],
                    {"X-Pagination-Page-Count": str(-(-len(answer) // size))},
                )
            return self._answer(method, url, 200, answer)
        if method.upper() == "POST":
            body = data or {}
            added = {
                "movies": len(body.get("movies", [])),
                "episodes": len(body.get("episodes", []))
                + sum(
                    len(season["episodes"])
                    for show in body.get("shows", [])
                    for season in show.get("seasons", [])
                ),
            }
            return self._answer(method, url, 201, {"added": added, "not_found": {}})
        return self._answer(method, url, 200, {} if "stats" in path else [])

    def _answer(self, method, url, status, json, headers=None):
        return AiohttpClientMockResponse(
            method,
            url,
            status=status,
            json=json,
            headers={"X-Pagination-Item-Count": str(self.item_count)} | (headers or {}),
        )


def guid(value):
    return SimpleNamespace(id=value)


def plex_episode(key=75424, **changes):
    """Station Eleven S01E05 as plexapi returns it."""
    return SimpleNamespace(
        **{
            "type": "episode",
            "ratingKey": key,
            "title": "L'aéroport de Severn City",
            "grandparentTitle": "Station Eleven",
            "grandparentRatingKey": 75000,
            "grandparentGuids": [],
            "parentIndex": 1,
            "index": 5,
            "duration": 2_700_000,
            "librarySectionID": 2,
            "guids": [guid("tvdb://8500001"), guid("imdb://tt1111111")],
            "viewedAt": None,
        }
        | changes
    )


def plex_movie(key=93970, **changes):
    """A movie as plexapi returns it."""
    return SimpleNamespace(
        **{
            "type": "movie",
            "ratingKey": key,
            "title": "Le Diable s'habille en Prada 2",
            "year": 2026,
            "duration": 7_200_000,
            "librarySectionID": 1,
            "guids": [guid("imdb://tt2222222"), guid("tmdb://222")],
            "viewedAt": None,
        }
        | changes
    )


SHOW = SimpleNamespace(
    type="show", ratingKey=75000, guids=[guid("tvdb://370001"), guid("tmdb://105001")]
)


class FakePlexServer:
    """Stand in for plexapi.server.PlexServer."""

    items = {}
    rows = []
    error = None
    history_calls = []

    def __init__(self, url, token):
        if FakePlexServer.error:
            raise FakePlexServer.error
        self.url = url
        self.library = SimpleNamespace(
            search=lambda guid: [
                item
                for item in self.items.values()
                if getattr(item, "guid", None) == guid
            ],
            sections=lambda: [
                SimpleNamespace(key=1, title="Films", type="movie"),
                SimpleNamespace(key=2, title="Séries", type="show"),
                SimpleNamespace(key=3, title="Musique", type="artist"),
            ],
        )

    def fetchItem(self, key):  # noqa: N802
        return self.items[key]

    def fetchItems(self, path):  # noqa: N802
        keys = path.removeprefix("/library/metadata/").split(",")
        return [self.items[int(key)] for key in keys if int(key) in self.items]

    def history(self, mindate=None, accountID=None, librarySectionID=None):  # noqa: N803
        self.history_calls.append((mindate, accountID, librarySectionID))
        return [
            row
            for row in self.rows
            if librarySectionID is None
            or str(getattr(row, "librarySectionID", "")) == str(librarySectionID)
        ]

    def systemAccounts(self):  # noqa: N802
        return [
            SimpleNamespace(name="Somebody", accountID=7),
            SimpleNamespace(name="Me", accountID=1),
        ]


class FakeAccount:
    """Stand in for plexapi.myplex.MyPlexAccount."""

    username = "me"

    def __init__(self, token=None):
        self.token = token

    def resources(self):
        return [
            SimpleNamespace(
                name="Home",
                provides="server",
                connections=[
                    SimpleNamespace(uri="https://far.example:32400", local=0),
                    SimpleNamespace(uri="http://192.168.1.2:32400", local=1),
                ],
            ),
            SimpleNamespace(name="Phone", provides="client", connections=[]),
        ]


async def setup_video(hass, title="Movies and shows", entry_id=None, **changes):
    entry = MockConfigEntry(
        domain=DOMAIN, title=title, data=video_data(**changes), entry_id=entry_id
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


def show(hass, state="playing", entity_id=PLAYER, position=0, **attributes):
    """Make a player show something."""
    hass.states.async_set(
        entity_id,
        state,
        {"media_position": position, "media_position_updated_at": dt_util.utcnow()}
        | attributes,
    )


async def wait(hass, freezer, seconds):
    for _ in range(0, seconds, 10):
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done(wait_background_tasks=True)
