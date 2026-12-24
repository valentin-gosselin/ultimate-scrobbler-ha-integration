"""Services that listens can be sent to."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp
import pylast

from .const import LISTENBRAINZ_URL
from .tracker import Listen, Track

TIMEOUT = aiohttp.ClientTimeout(total=30)
CLIENT_NAME = "Home Assistant LastFM Scrobbler"
# Path of the ListenBrainz API on Koito and Maloja.
SELF_HOSTED_PATH = "/apis/listenbrainz"

# Libre.fm accepts any key: there is no application to register.
LIBREFM_API_KEY = "lastfm_scrobbler_home_assistant_"

# https://www.last.fm/api/errorcodes
_AUTH_ERRORS = {4, 9, 10, 13, 14, 15, 17, 26}
_REJECTED_ERRORS = {2, 3, 5, 6, 7, 27}

type RunBlocking = Callable[..., Awaitable[Any]]


class DestinationError(Exception):
    """Temporary failure: the listen has to be sent again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep the delay asked by the service, if any."""
        super().__init__(message)
        self.retry_after = retry_after


class DestinationAuthError(DestinationError):
    """The account has to be connected again. Listens are kept meanwhile."""


class DestinationRejected(Exception):
    """The service will never accept this listen."""


class Destination(ABC):
    """A service receiving listens."""

    @abstractmethod
    async def now_playing(self, track: Track) -> None:
        """Tell what is being played."""

    @abstractmethod
    async def submit(self, listen: Listen) -> None:
        """Send one listen.

        Sending the same listen twice must be safe: services recognize it by
        its start time, which never changes between two attempts.
        """


class AudioscrobblerDestination(Destination):
    """Last.fm or Libre.fm, which share the same protocol."""

    def __init__(self, network: pylast._Network, run_blocking: RunBlocking) -> None:
        """Use a pylast network, whose calls are blocking."""
        self._network = network
        self._run = run_blocking

    async def now_playing(self, track: Track) -> None:
        """Tell what is being played."""
        await self._call(self._network.update_now_playing, **_track_fields(track))

    async def submit(self, listen: Listen) -> None:
        """Send one listen."""
        await self._call(
            self._network.scrobble,
            timestamp=listen.listened_at,
            **_track_fields(listen.track),
        )

    async def _call(self, method: Callable[..., None], **fields: Any) -> None:
        try:
            await self._run(lambda: method(**fields))
        except pylast.WSError as err:
            raise _translate(err) from err
        except pylast.PyLastError as err:
            raise DestinationError(str(err) or type(err).__name__) from err


class ListenBrainzDestination(Destination):
    """ListenBrainz, or a server with the same API such as Koito or Maloja."""

    def __init__(self, session: aiohttp.ClientSession, url: str, token: str) -> None:
        """Use the API found at this address."""
        self._session = session
        self._url = url
        self._token = token

    async def now_playing(self, track: Track) -> None:
        """Tell what is being played."""
        await self._post("playing_now", {"track_metadata": _metadata(track)})

    async def submit(self, listen: Listen) -> None:
        """Send one listen."""
        # Always one by one: Maloja drops the rest of a batch when it already
        # knows one of its listens, while answering that all is well.
        await self._post(
            "single",
            {
                "listened_at": listen.listened_at,
                "track_metadata": _metadata(listen.track),
            },
        )

    async def _post(self, listen_type: str, item: dict[str, Any]) -> None:
        try:
            async with self._session.post(
                f"{self._url}/1/submit-listens",
                json={"listen_type": listen_type, "payload": [item]},
                headers={"Authorization": f"Token {self._token}"},
                timeout=TIMEOUT,
            ) as response:
                if response.status < 300:
                    return
                detail = f"HTTP {response.status}: {(await response.text())[:200]}"
                if response.status == 401:
                    raise DestinationAuthError(detail)
                if response.status in (400, 413, 422):
                    raise DestinationRejected(detail)
                raise DestinationError(detail, _retry_after(response.headers))
        except (aiohttp.ClientError, TimeoutError) as err:
            raise DestinationError(str(err) or type(err).__name__) from err


async def async_find_listenbrainz(
    session: aiohttp.ClientSession, url: str, token: str
) -> tuple[str, str | None]:
    """Check a token and return (API address, user name).

    The address may be the one of a Koito or Maloja server: the API is then
    looked for at its usual place.
    """
    base = url.strip().rstrip("/").removesuffix("/submit-listens").removesuffix("/1")
    candidates = [base]
    if base != LISTENBRAINZ_URL and not base.endswith(SELF_HOSTED_PATH):
        candidates.append(base + SELF_HOSTED_PATH)

    for candidate in candidates:
        try:
            async with session.get(
                f"{candidate}/1/validate-token",
                headers={"Authorization": f"Token {token}"},
                timeout=TIMEOUT,
            ) as response:
                status, text = response.status, await response.text()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise DestinationError(str(err) or type(err).__name__) from err
        try:
            answer = json.loads(text)
        except ValueError:
            # A web page: the API is not here.
            continue
        if status in (401, 403):
            raise DestinationAuthError("invalid token")
        if not isinstance(answer, dict) or "valid" not in answer:
            continue
        if not answer["valid"]:
            raise DestinationAuthError("invalid token")
        return candidate, answer.get("user_name")
    raise DestinationError("no ListenBrainz API at this address")


def _track_fields(track: Track) -> dict[str, Any]:
    return {
        "artist": track.artist,
        "title": track.title,
        "album": track.album,
        "album_artist": track.album_artist,
        "duration": track.duration,
    }


def _metadata(track: Track) -> dict[str, Any]:
    info: dict[str, Any] = {
        "media_player": "Home Assistant",
        "submission_client": CLIENT_NAME,
    }
    if track.duration:
        info["duration_ms"] = track.duration * 1000
    if track.album_artist:
        info["release_artist_name"] = track.album_artist
    metadata: dict[str, Any] = {
        "artist_name": track.artist,
        "track_name": track.title,
        "additional_info": info,
    }
    if track.album:
        metadata["release_name"] = track.album
    return metadata


def _retry_after(headers: Any) -> float | None:
    for name in ("Retry-After", "X-RateLimit-Reset-In"):
        try:
            return max(float(headers[name]), 0)
        except (KeyError, ValueError):
            continue
    return None


def _translate(err: pylast.WSError) -> Exception:
    """Sort the errors of the Audioscrobbler API."""
    message = f"{err.details} (error {err.status})"
    try:
        code = int(err.status)
    except (TypeError, ValueError):
        return DestinationError(message)
    if code in _AUTH_ERRORS:
        return DestinationAuthError(message)
    if code in _REJECTED_ERRORS:
        return DestinationRejected(message)
    return DestinationError(message)
