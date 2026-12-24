"""Talk to Trakt: device authorization, tokens, requests."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from ..destinations import (
    Destination,
    DestinationAuthError,
    DestinationError,
    DestinationRejected,
)
from .const import (
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_CREATED_AT,
    CONF_EXPIRES_AT,
    CONF_EXPIRES_IN,
    CONF_REFRESH_TOKEN,
)
from .media import Watch

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.trakt.tv"
TIMEOUT = aiohttp.ClientTimeout(total=30)
# The value the tokens of the built-in application have always been refreshed
# with. Trakt wants one, even for tokens obtained with a device code.
REFRESH_REDIRECT_URI = "https://my.home-assistant.io/redirect/oauth"
# Tokens live about a week: renew a day early, so that nothing fails at the
# very moment they expire.
EXPIRY_MARGIN_SECONDS = 24 * 3600
# Trakt allows one write a second.
WRITE_INTERVAL_SECONDS = 1.5


class TraktError(Exception):
    """Trakt could not answer: worth trying again later."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        """Keep the delay asked by Trakt, if any."""
        super().__init__(message)
        self.retry_after = retry_after


class TraktAuthError(TraktError):
    """The account has to be connected again."""


class TraktNotFound(Exception):
    """Trakt does not know this item, or refuses the request for good."""


def expires_at(data: Mapping[str, Any]) -> float | None:
    """Return when the stored token expires, if known."""
    stored = data.get(CONF_EXPIRES_AT)
    if isinstance(stored, (int, float)) and stored > 0:
        return float(stored)
    created, lifetime = data.get(CONF_CREATED_AT), data.get(CONF_EXPIRES_IN)
    if isinstance(created, (int, float)) and isinstance(lifetime, (int, float)):
        return float(created) + float(lifetime)
    return None


def token_fields(token: Mapping[str, Any], previous: Mapping[str, Any]) -> dict:
    """Return what to store from a token answer of Trakt."""
    created = token.get("created_at") or time.time()
    lifetime = token.get("expires_in") or 0
    return {
        CONF_ACCESS_TOKEN: token["access_token"],
        # Trakt gives a new refresh token each time, the old one is then dead.
        CONF_REFRESH_TOKEN: token.get("refresh_token")
        or previous.get(CONF_REFRESH_TOKEN),
        CONF_CREATED_AT: created,
        CONF_EXPIRES_IN: lifetime,
        CONF_EXPIRES_AT: float(created) + float(lifetime),
    }


async def async_device_code(
    session: aiohttp.ClientSession, client_id: str
) -> dict[str, Any]:
    """Ask Trakt for a code the user types on its website."""
    return await _post(session, "/oauth/device/code", {"client_id": client_id})


async def async_device_token(
    session: aiohttp.ClientSession, client_id: str, client_secret: str, code: str
) -> dict[str, Any] | None:
    """Return the tokens once the user typed the code, None until then."""
    try:
        return await _post(
            session,
            "/oauth/device/token",
            {"client_id": client_id, "client_secret": client_secret, "code": code},
        )
    except TraktNotFound:
        # Not authorized yet. Any other answer means the code is dead.
        return None


async def _post(
    session: aiohttp.ClientSession, path: str, body: dict[str, Any]
) -> dict[str, Any]:
    try:
        async with session.post(
            f"{API_URL}{path}", json=body, timeout=TIMEOUT
        ) as response:
            if response.status == 200:
                return await response.json()
            if response.status == 400:
                raise TraktNotFound("pending")
            raise TraktError(f"HTTP {response.status}")
    except (aiohttp.ClientError, TimeoutError, ValueError) as err:
        raise TraktError(str(err) or type(err).__name__) from err


class TraktClient:
    """Authenticated requests for one config entry, the owner of its tokens."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Use the tokens stored in the entry."""
        self.hass = hass
        self.entry = entry
        self._session = async_get_clientsession(hass)
        self._refreshing = asyncio.Lock()
        self._writing = asyncio.Lock()
        self._last_write = 0.0

    @property
    def token_valid(self) -> bool:
        """Whether the stored token has not expired, as far as we know."""
        end = expires_at(self.entry.data)
        return end is None or time.time() < end

    async def get(self, path: str) -> Any:
        """Read from Trakt."""
        return (await self.request("GET", path))[0]

    async def count(self, path: str) -> int | None:
        """Return how many items a paginated list holds."""
        headers = (await self.request("GET", f"{path}?limit=1"))[1]
        try:
            return int(headers["X-Pagination-Item-Count"])
        except (KeyError, ValueError):
            return None

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        """Write to Trakt, never faster than it allows."""
        async with self._writing:
            wait = self._last_write + WRITE_INTERVAL_SECONDS - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                return (await self.request("POST", path, body))[0]
            finally:
                self._last_write = time.monotonic()

    async def request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[Any, Mapping[str, str]]:
        """Call Trakt, renewing the token when needed."""
        end = expires_at(self.entry.data)
        if end is not None and time.time() >= end - EXPIRY_MARGIN_SECONDS:
            try:
                await self._refresh(self.entry.data.get(CONF_ACCESS_TOKEN))
            except TraktAuthError:
                raise
            except TraktError as err:
                # The token may still be good for a day.
                _LOGGER.debug("Trakt token not renewed yet: %s", err)
        for attempt in range(2):
            token = self.entry.data.get(CONF_ACCESS_TOKEN)
            try:
                async with self._session.request(
                    method,
                    f"{API_URL}{path}",
                    json=body,
                    headers={
                        "Content-Type": "application/json",
                        "trakt-api-version": "2",
                        "trakt-api-key": self.entry.data.get(CONF_CLIENT_ID, ""),
                        "Authorization": f"Bearer {token}",
                    },
                    timeout=TIMEOUT,
                ) as response:
                    status = response.status
                    if status in (200, 201):
                        return await response.json(), response.headers
                    if status == 204:
                        return None, response.headers
                    detail = f"HTTP {status}: {(await response.text())[:200]}"
                    if status == 429:
                        raise TraktError(detail, _retry_after(response.headers))
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise TraktError(str(err) or type(err).__name__) from err
            if status == 401 and attempt == 0:
                await self._refresh(token)
                continue
            if status in (401, 403):
                raise TraktAuthError(detail)
            if status >= 500 or status == 423:
                raise TraktError(detail)
            raise TraktNotFound(detail)
        raise TraktAuthError("token refused")

    async def _refresh(self, used: str | None) -> None:
        """Get new tokens, once even when several requests ask together."""
        async with self._refreshing:
            data = self.entry.data
            if data.get(CONF_ACCESS_TOKEN) != used:
                return
            if not data.get(CONF_REFRESH_TOKEN):
                raise TraktAuthError("no refresh token")
            try:
                async with self._session.post(
                    f"{API_URL}/oauth/token",
                    json={
                        "refresh_token": data[CONF_REFRESH_TOKEN],
                        "client_id": data.get(CONF_CLIENT_ID, ""),
                        "client_secret": data.get(CONF_CLIENT_SECRET, ""),
                        "redirect_uri": REFRESH_REDIRECT_URI,
                        "grant_type": "refresh_token",
                    },
                    timeout=TIMEOUT,
                ) as response:
                    if response.status in (400, 401, 403):
                        raise TraktAuthError(f"refresh refused ({response.status})")
                    if response.status != 200:
                        raise TraktError(f"refresh failed ({response.status})")
                    token = await response.json()
            except (aiohttp.ClientError, TimeoutError, ValueError) as err:
                raise TraktError(str(err) or type(err).__name__) from err
            # Saved at once: the previous refresh token no longer works.
            self.hass.config_entries.async_update_entry(
                self.entry, data={**data, **token_fields(token, data)}
            )
            _LOGGER.debug("Trakt token renewed")


class TraktDestination(Destination):
    """Trakt as the destination of a queue of watches."""

    def __init__(self, client: TraktClient) -> None:
        """Send with this client."""
        self._client = client

    async def now_playing(self, track: Any) -> None:
        """Not used: the watching status has its own calls."""

    async def submit(self, listen: Watch) -> None:
        """Add one watch to the history, with the time it happened."""
        try:
            answer = await self._client.post(
                "/sync/history", listen.media.history_body(listen.watched_at_iso)
            )
        except TraktAuthError as err:
            raise DestinationAuthError(str(err)) from err
        except TraktError as err:
            raise DestinationError(str(err), err.retry_after) from err
        except TraktNotFound as err:
            raise DestinationRejected(str(err)) from err
        missing = (answer or {}).get("not_found") or {}
        if any(missing.get(section) for section in ("movies", "shows", "episodes")):
            raise DestinationRejected("unknown to Trakt")


def _retry_after(headers: Mapping[str, str]) -> float | None:
    try:
        return max(float(headers["Retry-After"]), 0)
    except (KeyError, ValueError):
        return None
