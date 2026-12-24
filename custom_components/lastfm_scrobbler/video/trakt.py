"""Talk to Trakt: device authorization, tokens, requests."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from collections.abc import Mapping
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util.hass_dict import HassKey

from ..const import DOMAIN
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
from .media import Watch, iso

_LOGGER = logging.getLogger(__name__)

API_URL = "https://api.trakt.tv"
TIMEOUT = aiohttp.ClientTimeout(total=30)
# The value the tokens of the built-in application have always been refreshed
# with. Trakt wants one, even for tokens obtained with a device code.
REFRESH_REDIRECT_URI = "https://my.home-assistant.io/redirect/oauth"
# Tokens live from a day to months: renew a day early, or at half their life
# when they are shorter, so that nothing fails at the very moment they expire.
EXPIRY_MARGIN_SECONDS = 24 * 3600
# The renewal going on for each config entry. Trakt replaces the refresh token
# as soon as it is used: the answer must be saved whatever happens to who asked
# for it, and nobody may ask a second time meanwhile.
DATA_REFRESH: HassKey[dict[str, asyncio.Task[None]]] = HassKey(f"{DOMAIN}_trakt_refresh")
# How far around its date a watch is looked for on Trakt.
SAME_WATCH_SECONDS = 60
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


def renew_at(data: Mapping[str, Any]) -> float | None:
    """Return when the stored token should be renewed, if known."""
    end = expires_at(data)
    if end is None:
        return None
    margin: float = EXPIRY_MARGIN_SECONDS
    lifetime = data.get(CONF_EXPIRES_IN)
    if isinstance(lifetime, (int, float)) and lifetime > 0:
        margin = min(margin, lifetime / 2)
    return end - margin


async def async_refresh_done(hass: HomeAssistant, entry_id: str) -> None:
    """Wait until the tokens of an entry are not being renewed."""
    task = hass.data.get(DATA_REFRESH, {}).get(entry_id)
    if task and not task.done():
        await asyncio.wait([task])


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
        due = renew_at(self.entry.data)
        if due is not None and time.time() >= due:
            try:
                await self._refresh(self.entry.data.get(CONF_ACCESS_TOKEN))
            except TraktAuthError:
                raise
            except TraktError as err:
                # The token may still be good for a while.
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
        """Get new tokens, once even when several requests ask together.

        The renewal runs in a task of its own: reloading the entry cancels
        the request that asked for it, not the renewal, and the client of the
        reloaded entry waits for the same task.
        """
        tasks = self.hass.data.setdefault(DATA_REFRESH, {})
        task = tasks.get(self.entry.entry_id)
        if task is None or task.done():
            if self.entry.data.get(CONF_ACCESS_TOKEN) != used:
                return
            task = tasks[self.entry.entry_id] = self.hass.async_create_task(
                self._renew(), f"{DOMAIN} Trakt token"
            )
            # Whoever waited may be gone: the error is not left unread.
            task.add_done_callback(lambda done: done.cancelled() or done.exception())
        await asyncio.shield(task)

    async def _renew(self) -> None:
        data = self.entry.data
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
        # Saved at once: the previous refresh token no longer works. The entry
        # is read again, its settings may have changed while Trakt answered.
        data = self.entry.data
        self.hass.config_entries.async_update_entry(
            self.entry, data={**data, **token_fields(token, data)}
        )
        _LOGGER.debug("Trakt token renewed")


class TraktDestination(Destination):
    """Trakt as the destination of a queue of watches."""

    def __init__(self, client: TraktClient) -> None:
        """Send with this client."""
        self._client = client
        # Watches Trakt may have received although no answer came back.
        self._unsure: set[Watch] = set()

    async def now_playing(self, track: Any) -> None:
        """Not used: the watching status has its own calls."""

    async def submit(self, listen: Watch) -> None:
        """Add one watch to the history, with the time it happened."""
        try:
            if listen in self._unsure and await self._async_received(listen):
                self._unsure.discard(listen)
                return
            answer = await self._client.post(
                "/sync/history", listen.media.history_body(listen.watched_at_iso)
            )
        except TraktAuthError as err:
            raise DestinationAuthError(str(err)) from err
        except TraktError as err:
            # A time-out or a lost answer does not tell whether Trakt took it,
            # and Trakt takes the same line twice: look before sending again.
            self._unsure.add(listen)
            raise DestinationError(str(err), err.retry_after) from err
        except TraktNotFound as err:
            raise DestinationRejected(str(err)) from err
        self._unsure.discard(listen)
        missing = (answer or {}).get("not_found") or {}
        if any(missing.get(section) for section in ("movies", "shows", "episodes")):
            raise DestinationRejected("unknown to Trakt")


    async def _async_received(self, watch: Watch) -> bool:
        """Whether the history of Trakt holds this watch, at its date."""
        from .history import from_trakt, keys  # noqa: PLC0415

        at = datetime.fromtimestamp(watch.watched_at, UTC)
        around = timedelta(seconds=SAME_WATCH_SECONDS)
        rows = await self._client.get(
            f"/sync/history?start_at={iso(at - around)}&end_at={iso(at + around)}&limit=100"
        )
        wanted = keys(watch.media)
        return any(
            media and wanted & keys(media) for media in map(from_trakt, rows or [])
        )


def _retry_after(headers: Mapping[str, str]) -> float | None:
    try:
        return max(float(headers["Retry-After"]), 0)
    except (KeyError, ValueError):
        return None
