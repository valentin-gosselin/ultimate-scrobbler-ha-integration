"""Follow the players of a config entry and scrobble what they play."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

import pylast
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_KEY,
    CONF_ENTITY_ID,
    CONF_TOKEN,
    CONF_URL,
    EVENT_STATE_CHANGED,
    STATE_HOME,
    STATE_ON,
    STATE_PLAYING,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store

from .const import (
    CONF_ALL_PLAYERS,
    CONF_API_SECRET,
    CONF_CHECK_ENTITY,
    CONF_PERSONAL_PLAYERS,
    CONF_PROVIDER_FILTER_LIST,
    CONF_PROVIDER_FILTER_MODE,
    CONF_SCROBBLE_PERCENTAGE,
    CONF_SESSION_KEY,
    CONF_TYPE,
    CONF_UPDATE_NOW_PLAYING,
    DOMAIN,
    MASS_DOMAIN,
    PROVIDER_FILTER_OFF,
    TYPE_LASTFM,
    TYPE_LIBREFM,
    TYPE_LISTENBRAINZ,
)
from .delivery import Delivery
from .destinations import (
    AudioscrobblerDestination,
    Destination,
    ListenBrainzDestination,
)
from .source import ProviderFilter, read_player
from .tracker import Listen, Observation, Track, Tracker

_LOGGER = logging.getLogger(__name__)

TICK = timedelta(seconds=10)
MASS_CHECK_INTERVAL = timedelta(minutes=30)
STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 1

# Key of the account stored in the entry itself, the other ones being subentries.
MAIN_ACCOUNT = "main"

# Music Assistant plugins doing the same job, and the type they duplicate.
MASS_SCROBBLERS = {
    "lastfm_scrobble": TYPE_LASTFM,
    "listenbrainz_scrobble": TYPE_LISTENBRAINZ,
}

type ScrobblerConfigEntry = ConfigEntry[Scrobbler]


class Scrobbler:
    """Link between Home Assistant, the tracker and the destinations."""

    def __init__(self, hass: HomeAssistant, entry: ScrobblerConfigEntry) -> None:
        """Read the configuration of the entry."""
        self.hass = hass
        self.entry = entry
        config = entry.data
        self._players: list[str] = config.get(CONF_ENTITY_ID) or []
        self._all_players: bool = config.get(CONF_ALL_PLAYERS, False)
        self._conditions: list[str] = config.get(CONF_CHECK_ENTITY) or []
        # Players only the user listens to: the conditions do not apply to them.
        self._personal: list[str] = config.get(CONF_PERSONAL_PLAYERS) or []
        self._send_now_playing: bool = config.get(CONF_UPDATE_NOW_PLAYING, False)
        self.tracker = Tracker(
            percentage=config.get(CONF_SCROBBLE_PERCENTAGE, 50),
            sticky=self._all_players,
        )
        self.deliveries: dict[str, Delivery] = {}
        self._types: set[str] = set()
        self._store = storage(hass, entry.entry_id)
        self._listeners: list[Callable[[], None]] = []
        self._shown: tuple[Track | None, int] = (None, 0)

    async def async_start(self) -> None:
        """Restore what was waiting, then start listening."""
        saved = await self._store.async_load() or {}
        self.tracker.history = [_load(item) for item in saved.get("history", [])]
        self._create_deliveries(saved.get("pending", {}))

        # Players restore their state while Home Assistant starts: wait for it.
        self.entry.async_on_unload(async_at_started(self.hass, self._async_listen))

    async def async_stop(self) -> None:
        """Save what is still waiting."""
        await self._store.async_save(self._dump())

    @property
    def pending(self) -> int:
        """Number of listens waiting for a destination."""
        return sum(len(delivery.pending) for delivery in self.deliveries.values())

    @property
    def last_listen(self) -> Listen | None:
        """Last track that counted."""
        return self.tracker.history[-1] if self.tracker.history else None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call the listener whenever something visible changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    def _create_deliveries(self, pending: dict[str, list[dict[str, Any]]]) -> None:
        accounts: dict[str, tuple[str, dict[str, Any]]] = {}
        if self.entry.data.get(CONF_SESSION_KEY):
            accounts[MAIN_ACCOUNT] = (
                "Last.fm",
                {**self.entry.data, CONF_TYPE: TYPE_LASTFM},
            )
        for subentry in self.entry.subentries.values():
            accounts[subentry.subentry_id] = (subentry.title, dict(subentry.data))

        for key, (name, data) in accounts.items():
            self._types.add(data[CONF_TYPE])
            self.deliveries[key] = Delivery(
                name,
                _create_destination(self.hass, data),
                [_load(item) for item in pending.get(key, [])],
                self._async_changed,
                lambda key=key, name=name: self._async_auth_failed(key, name),
                ProviderFilter.create(
                    data.get(CONF_PROVIDER_FILTER_MODE, PROVIDER_FILTER_OFF),
                    data.get(CONF_PROVIDER_FILTER_LIST),
                ),
            )
            ir.async_delete_issue(self.hass, DOMAIN, self._auth_issue(key))

    async def _async_listen(self, hass: HomeAssistant) -> None:
        def is_relevant(data: Any) -> bool:
            entity_id: str = data["entity_id"]
            if entity_id in self._conditions or entity_id in self._personal:
                return True
            if self._all_players:
                return entity_id.startswith("media_player.")
            return entity_id in self._players

        @callback
        def state_changed(event: Event[Any]) -> None:
            self._async_observe()

        @callback
        def tick(now: datetime) -> None:
            self._async_observe()
            self._async_deliver()

        @callback
        def check_mass(now: datetime | None = None) -> None:
            self._async_check_mass()

        unload = self.entry.async_on_unload
        unload(
            hass.bus.async_listen(
                EVENT_STATE_CHANGED, state_changed, event_filter=callback(is_relevant)
            )
        )
        unload(async_track_time_interval(hass, tick, TICK))
        unload(async_track_time_interval(hass, check_mass, MASS_CHECK_INTERVAL))
        self._async_observe()
        self._async_deliver()
        check_mass()

    @callback
    def _async_observe(self) -> None:
        """Look at the players and handle what changed."""
        update = self.tracker.observe(self._read_players(), time.time())
        interested = [
            delivery
            for delivery in self.deliveries.values()
            if delivery.provider_filter.allows(update.providers)
        ]
        if update.now_playing and self._send_now_playing:
            for delivery in interested:
                self._run(delivery.now_playing(update.now_playing))
        if update.listen:
            for delivery in interested:
                delivery.add(update.listen)
            self._async_changed()
            self._async_deliver()
        self._async_notify()

    def _read_players(self) -> list[Observation]:
        """Return what is playing, highest priority first."""
        if not conditions_met(self.hass, self._conditions):
            # Somebody else may be using the other players.
            players = self._personal
        elif self._all_players:
            players = self.hass.states.async_entity_ids("media_player")
        else:
            players = list(dict.fromkeys([*self._players, *self._personal]))
        registry = er.async_get(self.hass)
        now = time.time()
        seen = []
        for entity_id in players:
            state = self.hass.states.get(entity_id)
            if state is None or state.state != STATE_PLAYING:
                continue
            # The entity of a scrobbler repeats what another player is playing.
            known = registry.async_get(entity_id)
            if known and known.platform == DOMAIN:
                continue
            observation = read_player(
                entity_id,
                state.attributes,
                now,
                music_only=self._all_players,
            )
            if observation:
                seen.append(
                    replace(
                        observation,
                        stream_provider=mass_stream_provider(
                            self.hass, state.attributes
                        ),
                    )
                )
        return seen

    @callback
    def _async_deliver(self) -> None:
        now = time.time()
        for delivery in self.deliveries.values():
            if delivery.due(now):
                self._run(delivery.flush(now))

    def _run(self, work: Coroutine[Any, Any, None]) -> None:
        self.entry.async_create_background_task(self.hass, work, f"{DOMAIN} delivery")

    @callback
    def _async_changed(self) -> None:
        """Save the queues and the history."""
        self._store.async_delay_save(self._dump, SAVE_DELAY_SECONDS)
        self._async_notify()

    @callback
    def _async_notify(self) -> None:
        shown = (self.tracker.current, self.pending)
        if shown == self._shown:
            return
        self._shown = shown
        for listener in self._listeners:
            listener()

    def _dump(self) -> dict[str, Any]:
        return {
            "history": [_save(listen) for listen in self.tracker.history],
            "pending": {
                key: [_save(listen) for listen in delivery.pending]
                for key, delivery in self.deliveries.items()
            },
        }

    def _auth_issue(self, key: str) -> str:
        return f"auth_{self.entry.entry_id}_{key}"

    @callback
    def _async_auth_failed(self, key: str, name: str) -> None:
        """Ask the user to connect the account again."""
        if key == MAIN_ACCOUNT:
            self.entry.async_start_reauth(self.hass)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self._auth_issue(key),
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="destination_auth",
            translation_placeholders={"name": name, "entry": self.entry.title},
        )

    @callback
    def _async_check_mass(self) -> None:
        """Warn when Music Assistant sends the same listens to the same service."""
        issue_id = f"mass_duplicates_{self.entry.entry_id}"
        names = sorted(
            {
                provider.name
                for provider in mass_providers(self.hass)
                if MASS_SCROBBLERS.get(provider.domain) in self._types
            }
        )
        if not names:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="mass_duplicates",
            translation_placeholders={"plugins": ", ".join(names)},
        )


def conditions_met(hass: HomeAssistant, entities: list[str]) -> bool:
    """Tell whether all the condition entities agree."""
    for entity_id in entities:
        state = hass.states.get(entity_id)
        expected = STATE_HOME if entity_id.startswith("person.") else STATE_ON
        if state is None or state.state != expected:
            return False
    return True


def storage(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Return where the queues of an entry are saved."""
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


def mass_providers(hass: HomeAssistant) -> list[Any]:
    """Return the providers of the running Music Assistant servers."""
    providers: list[Any] = []
    for entry in hass.config_entries.async_entries(MASS_DOMAIN):
        try:
            providers.extend(entry.runtime_data.mass.providers)
        except AttributeError:
            # Not loaded, or a version of the integration built differently.
            continue
    return providers


def mass_stream_provider(
    hass: HomeAssistant, attributes: Mapping[str, Any]
) -> str | None:
    """Return the provider a Music Assistant player is streaming from.

    The state of the player does not tell it for a track of the library.
    """
    queue_id = attributes.get("active_queue")
    content_id = attributes.get("media_content_id")
    if not queue_id or not content_id:
        return None
    for entry in hass.config_entries.async_entries(MASS_DOMAIN):
        try:
            item = entry.runtime_data.mass.player_queues.get(queue_id).current_item
            # The queue may already be on the next track.
            if item.uri == content_id:
                return item.streamdetails.provider.strip().lower() or None
        except AttributeError:
            # Another server, nothing streamed yet, or a different version.
            continue
    return None


def _create_destination(hass: HomeAssistant, data: dict[str, Any]) -> Destination:
    if data[CONF_TYPE] == TYPE_LISTENBRAINZ:
        return ListenBrainzDestination(
            async_get_clientsession(hass), data[CONF_URL], data[CONF_TOKEN]
        )
    network = {
        TYPE_LASTFM: pylast.LastFMNetwork,
        TYPE_LIBREFM: pylast.LibreFMNetwork,
    }[data[CONF_TYPE]]
    return AudioscrobblerDestination(
        network(
            api_key=data[CONF_API_KEY],
            api_secret=data[CONF_API_SECRET],
            session_key=data[CONF_SESSION_KEY],
        ),
        hass.async_add_executor_job,
    )


def _save(listen: Listen) -> dict[str, Any]:
    track = listen.track
    return {
        "listened_at": listen.listened_at,
        "artist": track.artist,
        "title": track.title,
        "album": track.album,
        "album_artist": track.album_artist,
        "duration": track.duration,
    }


def _load(item: dict[str, Any]) -> Listen:
    fields = dict(item)
    listened_at = fields.pop("listened_at")
    return Listen(Track(**fields), listened_at)
