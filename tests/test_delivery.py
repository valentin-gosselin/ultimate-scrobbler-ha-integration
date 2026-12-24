"""Tests for the queues and the errors of the services."""

import aiohttp
import pylast
import pytest
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.lastfm_scrobbler.delivery import Delivery
from custom_components.lastfm_scrobbler.destinations import (
    AudioscrobblerDestination,
    DestinationAuthError,
    DestinationError,
    DestinationRejected,
    ListenBrainzDestination,
    async_find_listenbrainz,
)
from custom_components.lastfm_scrobbler.tracker import Listen, Track

URL = "http://koito.test:4110"
API = f"{URL}/apis/listenbrainz"


def listen(number):
    return Listen(Track("Artist", f"Track {number}", "Album", "VA", 200), 1000 + number)


class FakeDestination:
    def __init__(self, *errors):
        self.errors = list(errors)
        self.received = []

    async def submit(self, item):
        if self.errors and (error := self.errors.pop(0)):
            raise error
        self.received.append(item.listened_at)


async def test_outage_keeps_everything_and_waits_longer_each_time():
    service = FakeDestination(DestinationError("down"), DestinationError("down"))
    queue = Delivery("X", service, [listen(1), listen(2)])
    await queue.flush(0)
    assert len(queue.pending) == 2
    assert not queue.due(59) and queue.due(60)
    await queue.flush(60)
    assert not queue.due(179) and queue.due(180)
    await queue.flush(180)
    assert sorted(service.received) == [1001, 1002]
    assert queue.pending == []


async def test_refused_listen_does_not_block_the_next_ones():
    service = FakeDestination(DestinationRejected("no"))
    queue = Delivery("X", service, [listen(1), listen(2)])
    await queue.flush(0)
    assert service.received == [1002]
    assert queue.pending == []


async def test_listen_that_always_fails_lets_the_others_through():
    class Poisoned(FakeDestination):
        async def submit(self, item):
            if item.listened_at == 1001:
                raise DestinationError("HTTP 500")
            await super().submit(item)

    service = Poisoned()
    queue = Delivery("X", service, [listen(1), listen(2), listen(3)])
    await queue.flush(0)
    await queue.flush(60)
    assert service.received == [1002, 1003]
    assert queue.pending == [listen(1)]


async def test_revoked_account_is_reported_and_listens_are_kept():
    reported = []
    service = FakeDestination(DestinationAuthError("revoked"))
    queue = Delivery(
        "X", service, [listen(1)], on_auth_error=lambda: reported.append(1)
    )
    await queue.flush(0)
    assert reported == [1]
    assert queue.pending == [listen(1)]
    assert not queue.due(3599) and queue.due(3600)


async def test_delay_asked_by_the_service_is_respected():
    queue = Delivery("X", FakeDestination(DestinationError("slow", 7)), [listen(1)])
    await queue.flush(0)
    assert not queue.due(6) and queue.due(7)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (pylast.WSError(None, "9", "Invalid session key"), DestinationAuthError),
        (pylast.WSError(None, "6", "Invalid parameters"), DestinationRejected),
        (pylast.WSError(None, "29", "Rate limit"), DestinationError),
        (pylast.WSError(None, 503, "HTTP 503"), DestinationError),
        (pylast.NetworkError(None, OSError("timeout")), DestinationError),
        (
            pylast.MalformedResponseError(pylast.LastFMNetwork(), ValueError("html")),
            DestinationError,
        ),
    ],
)
async def test_audioscrobbler_errors(error, expected):
    class Network:
        def scrobble(self, **fields):
            raise error

    async def run(call):
        return call()

    with pytest.raises((DestinationError, DestinationRejected)) as caught:
        await AudioscrobblerDestination(Network(), run).submit(listen(1))
    assert type(caught.value) is expected


async def test_audioscrobbler_fields():
    sent = {}

    class Network:
        def scrobble(self, **fields):
            sent.update(fields)

    async def run(call):
        return call()

    await AudioscrobblerDestination(Network(), run).submit(listen(1))
    assert sent["album_artist"] == "VA"
    assert sent["timestamp"] == 1001


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, DestinationAuthError),
        (400, DestinationRejected),
        (429, DestinationError),
        (502, DestinationError),
    ],
)
async def test_listenbrainz_errors(hass, aioclient_mock, status, expected):
    aioclient_mock.post(
        f"{API}/1/submit-listens", status=status, headers={"X-RateLimit-Reset-In": "9"}
    )
    service = ListenBrainzDestination(async_get_clientsession(hass), API, "secret")
    with pytest.raises((DestinationError, DestinationRejected)) as caught:
        await service.submit(listen(1))
    assert type(caught.value) is expected
    if status == 429:
        assert caught.value.retry_after == 9


async def test_listenbrainz_payload(hass, aioclient_mock):
    aioclient_mock.post(f"{API}/1/submit-listens", json={"status": "ok"})
    service = ListenBrainzDestination(async_get_clientsession(hass), API, "secret")
    await service.submit(listen(1))
    await service.now_playing(listen(1).track)
    single, playing = (call[2] for call in aioclient_mock.mock_calls)
    assert single["listen_type"] == "single"
    assert single["payload"][0]["listened_at"] == 1001
    assert playing["listen_type"] == "playing_now"
    assert "listened_at" not in playing["payload"][0]


async def test_api_is_found_from_the_address_of_the_server(hass, aioclient_mock):
    aioclient_mock.get(
        f"{URL}/1/validate-token",
        text="<html>",
        headers={"Content-Type": "text/html"},
    )
    aioclient_mock.get(
        f"{API}/1/validate-token", json={"valid": True, "user_name": "bob"}
    )
    session = async_get_clientsession(hass)
    for address in (URL, f"{URL}/", API, f"{API}/1/submit-listens"):
        assert await async_find_listenbrainz(session, address, "t") == (API, "bob")


async def test_unreachable_server(hass, aioclient_mock):
    aioclient_mock.get(f"{URL}/1/validate-token", exc=aiohttp.ClientError("refused"))
    with pytest.raises(DestinationError):
        await async_find_listenbrainz(async_get_clientsession(hass), URL, "t")
