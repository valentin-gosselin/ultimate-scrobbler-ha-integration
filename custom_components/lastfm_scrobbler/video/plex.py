"""Plex: sign in, libraries, what is playing, watch history.

plexapi is installed on demand and only imported here, inside executor jobs:
its objects fetch what they miss over the network when an attribute is read.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.loader import IntegrationNotFound, async_get_integration
from homeassistant.requirements import (
    RequirementsNotFound,
    async_process_requirements,
)

from ..const import DOMAIN
from .media import EPISODE, MOVIE, Ids, Media, make_ids

_LOGGER = logging.getLogger(__name__)

PRODUCT = "Ultimate Scrobbler"
PINS_URL = "https://plex.tv/api/v2/pins"
AUTH_URL = "https://app.plex.tv/auth"
TIMEOUT = aiohttp.ClientTimeout(total=30)
# Used when the core Plex integration cannot tell which version it wants.
FALLBACK_REQUIREMENT = "PlexAPI>=4.15.0"
RECONNECT_SECONDS = 60
# Items resolved in one request when reading the history.
FETCH_BATCH = 50
# Returned for an item of a library the user did not select.
EXCLUDED = object()


class PlexUnavailable(Exception):
    """plexapi is missing, or the server cannot be reached."""


async def async_ensure_plexapi(hass: HomeAssistant) -> None:
    """Install plexapi if needed, in the version the core Plex integration uses."""
    requirement = FALLBACK_REQUIREMENT
    try:
        core = await async_get_integration(hass, "plex")
        requirement = next(
            item for item in core.requirements if item.lower().startswith("plexapi")
        )
    except (IntegrationNotFound, StopIteration):
        pass
    if hass.config.skip_pip:
        return
    try:
        await async_process_requirements(hass, DOMAIN, [requirement], False)
    except RequirementsNotFound as err:
        raise PlexUnavailable(f"plexapi could not be installed: {err}") from err


async def async_create_pin(
    session: aiohttp.ClientSession, client_id: str
) -> tuple[int, str] | None:
    """Create a PIN and return (its id, the address where the user accepts it)."""
    try:
        async with session.post(
            PINS_URL,
            headers={"accept": "application/json"},
            data={
                "strong": "true",
                "X-Plex-Product": PRODUCT,
                "X-Plex-Client-Identifier": client_id,
            },
            timeout=TIMEOUT,
        ) as response:
            if response.status not in (200, 201):
                return None
            body = await response.json()
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None
    if not body.get("id") or not body.get("code"):
        return None
    # The parameters live in the fragment, with spaces as %20.
    params = urlencode(
        {
            "clientID": client_id,
            "code": body["code"],
            "context[device][product]": PRODUCT,
        },
        quote_via=quote,
    )
    return body["id"], f"{AUTH_URL}#?{params}"


async def async_check_pin(
    session: aiohttp.ClientSession, pin_id: int, client_id: str
) -> str | None:
    """Return the token of the account once the PIN was accepted."""
    try:
        async with session.get(
            f"{PINS_URL}/{pin_id}",
            headers={"accept": "application/json"},
            data={"X-Plex-Client-Identifier": client_id},
            timeout=TIMEOUT,
        ) as response:
            if response.status != 200:
                return None
            return (await response.json()).get("authToken")
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return None


def discover_servers(token: str) -> list[dict[str, Any]]:
    """Return the servers of the account, those that answer first. Blocking."""
    from plexapi.myplex import MyPlexAccount  # noqa: PLC0415

    def answers(uri: str) -> bool:
        parsed = urlparse(uri)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((parsed.hostname or "", port), timeout=2):
                return True
        except OSError:
            return False

    servers = []
    for resource in MyPlexAccount(token=token).resources():
        connections = getattr(resource, "connections", None) or []
        if "server" not in (resource.provides or "") or not connections:
            continue
        # Local addresses first.
        ordered = sorted(connections, key=lambda item: not getattr(item, "local", 0))
        reachable = next((item.uri for item in ordered if answers(item.uri)), None)
        servers.append(
            {
                "name": resource.name,
                "url": reachable or ordered[0].uri,
                "reachable": reachable is not None,
            }
        )
    return sorted(servers, key=lambda server: not server["reachable"])


def list_libraries(url: str, token: str) -> dict[str, str]:
    """Return the movie and show libraries of a server by key. Blocking."""
    from plexapi.server import PlexServer  # noqa: PLC0415

    return {
        str(section.key): f"{section.title} ({section.type})"
        for section in PlexServer(clean_url(url), token).library.sections()
        if section.type in ("movie", "show")
    }


def clean_url(url: str) -> str:
    """Return an address plexapi can use.

    A bare address gets http://, and https on a private IP address becomes
    http: the certificate of a Plex server is never valid for its IP.
    """
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"http://{url}"
    if url.startswith("https://"):
        try:
            private = ipaddress.ip_address(urlparse(url).hostname or "").is_private
        except ValueError:
            private = False
        if private:
            url = "http://" + url.removeprefix("https://")
    return url


def guid_ids(guids: Any) -> Ids:
    """Read the ids Trakt knows from Plex guids such as "imdb://tt123"."""
    found = {}
    for guid in guids or []:
        kind, _, value = (getattr(guid, "id", "") or "").partition("://")
        if value:
            found[kind] = value
    return make_ids(found)


def to_utc(moment: Any) -> datetime | None:
    """Convert a time read by plexapi.

    plexapi builds it with datetime.fromtimestamp(): naive, in the local time
    of the process. astimezone() is the exact inverse.
    """
    if not isinstance(moment, datetime):
        return None
    return moment.astimezone(UTC)


@dataclass(frozen=True)
class Viewed:
    """One line of the Plex watch history."""

    media: Media
    at: datetime


class Plex:
    """The Plex server of a video entry."""

    def __init__(
        self, hass: HomeAssistant, url: str, token: str, libraries: list[str]
    ) -> None:
        """Remember how to connect. Nothing happens before it is needed."""
        self.hass = hass
        self._url = url
        self._token = token
        self._libraries = {str(key) for key in libraries or []}
        self._server: Any = None
        self._account_id: Any = None
        self._tried_at = 0.0

    @property
    def connected(self) -> bool:
        """Whether the server answered."""
        return self._server is not None

    async def async_connect(self, force: bool = False) -> bool:
        """Connect if needed. The name of the server may not resolve yet when
        Home Assistant starts, so this is tried again later, not too often.
        """
        if self._server is not None:
            return True
        if not force and time.monotonic() - self._tried_at < RECONNECT_SECONDS:
            return False
        self._tried_at = time.monotonic()
        try:
            await async_ensure_plexapi(self.hass)
            self._server = await self.hass.async_add_executor_job(self._connect)
        except Exception as err:  # noqa: BLE001 - plexapi raises many kinds
            _LOGGER.warning("Plex server not reachable: %s", err)
            return False
        return True

    def _connect(self) -> Any:
        from plexapi.server import PlexServer  # noqa: PLC0415

        return PlexServer(clean_url(self._url), self._token)

    async def async_lookup(self, key: str) -> Media | object | None:
        """Identify a rating key or a plex:// GUID.

        Returns None when unknown, EXCLUDED for a library that is not selected.
        """
        if not await self.async_connect():
            return None
        try:
            return await self.hass.async_add_executor_job(self._lookup, key)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("Plex lookup of %s failed: %s", key, err)
            return None

    def _lookup(self, key: str) -> Media | object | None:
        if key.startswith("plex://"):
            found = self._server.library.search(guid=key)
            item = found[0] if found else None
        else:
            item = self._server.fetchItem(int(key))
        if item is None:
            return None
        section = str(getattr(item, "librarySectionID", "") or "")
        if self._libraries and section and section not in self._libraries:
            return EXCLUDED
        show_ids = guid_ids(getattr(item, "grandparentGuids", None))
        if item.type == EPISODE and not show_ids:
            # The guids of an episode are its own. Those of the show tell two
            # shows of the same name apart, and not every server sends them.
            parent = getattr(item, "grandparentRatingKey", None)
            if parent:
                show_ids = guid_ids(self._server.fetchItem(int(parent)).guids)
        return _media(item, show_ids)

    async def async_history(self, since: datetime) -> list[Viewed]:
        """Return what the owner of the token watched since a date."""
        if not await self.async_connect(force=True):
            raise PlexUnavailable("Plex server not connected")
        try:
            return await self.hass.async_add_executor_job(self._history, since)
        except PlexUnavailable:
            raise
        except Exception as err:  # noqa: BLE001
            raise PlexUnavailable(str(err) or type(err).__name__) from err

    def _history(self, since: datetime) -> list[Viewed]:
        account = self._own_account()
        sections: list[str | None] = sorted(self._libraries) or [None]
        rows: list[Any] = []
        for section in sections:
            rows += self._server.history(
                mindate=since, accountID=account, librarySectionID=section
            )
        rows = [row for row in rows if getattr(row, "type", None) in (MOVIE, EPISODE)]

        # History rows carry no ids: fetch the full items, many at a time.
        full: dict[str, Any] = {}
        keys = list(dict.fromkeys(str(row.ratingKey) for row in rows if row.ratingKey))
        for start in range(0, len(keys), FETCH_BATCH):
            path = "/library/metadata/" + ",".join(keys[start : start + FETCH_BATCH])
            for attempt in range(3):
                try:
                    for item in self._server.fetchItems(path):
                        full[str(item.ratingKey)] = item
                    break
                except Exception as err:  # noqa: BLE001
                    if attempt == 2:
                        _LOGGER.warning("Plex items without ids, fetch failed: %s", err)
                    else:
                        time.sleep(1)

        viewed = []
        for row in rows:
            at = to_utc(getattr(row, "viewedAt", None))
            media = _media(full.get(str(row.ratingKey)) or row, ())
            if at and media:
                viewed.append(Viewed(media, at))
        return viewed

    def _own_account(self) -> Any:
        """Return the id the owner of the token has on this server.

        The history holds every user of the server. Without knowing which one
        we are, nothing is imported rather than the watches of somebody else.
        """
        if self._account_id is None:
            from plexapi.myplex import MyPlexAccount  # noqa: PLC0415

            name = (MyPlexAccount(token=self._token).username or "").lower()
            for account in self._server.systemAccounts():
                if name and (account.name or "").lower() == name:
                    self._account_id = account.accountID
                    break
            else:
                raise PlexUnavailable("the Plex account was not found on the server")
        return self._account_id


def _media(item: Any, show_ids: Ids) -> Media | None:
    """Describe a plexapi movie or episode. Blocking: attributes may be fetched."""
    duration = getattr(item, "duration", None)
    runtime = int(duration / 1000) if duration else None
    own_ids = guid_ids(getattr(item, "guids", None))
    if item.type == MOVIE:
        if not item.title:
            return None
        return Media(
            MOVIE, item.title, getattr(item, "year", None), own_ids, runtime=runtime
        )
    season = getattr(item, "parentIndex", None)
    number = getattr(item, "index", None)
    show = getattr(item, "grandparentTitle", None)
    if item.type != EPISODE or not show or season is None or number is None:
        return None
    return Media(
        EPISODE,
        show,
        ids=show_ids,
        season=int(season),
        number=int(number),
        episode_title=getattr(item, "title", None),
        episode_ids=own_ids,
        runtime=runtime,
    )
