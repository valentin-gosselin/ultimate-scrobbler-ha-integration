"""Follow the players of a video entry and scrobble what they show."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.util import dt as dt_util

from ..const import DOMAIN
from ..delivery import Delivery
from ..scrobbler import conditions_met, storage
from . import history
from .const import (
    CONF_ALL_PLAYERS,
    CONF_AUTO_SYNC_HISTORY,
    CONF_AUTO_SYNC_INTERVAL_HOURS,
    CONF_CHECK_ENTITY,
    CONF_EXCLUDED_PLAYERS,
    CONF_IMPORT_ON_SETUP,
    CONF_IMPORT_START_DATE,
    CONF_MATCH_BY_TITLE,
    CONF_MEDIA_PLAYERS,
    CONF_PLEX_LIBRARIES,
    CONF_PLEX_SERVER_URL,
    CONF_PLEX_TOKEN,
    CONF_SCROBBLE_PERCENTAGE,
    CONF_UPDATE_WATCHING,
    DEFAULT_PERCENTAGE,
    DEFAULT_SYNC_HOURS,
)
from .identify import Identifier
from .media import Media, Watch, load_watch, save_watch
from .plex import Plex
from .source import Raw, looks_like_video, read_player
from .tracker import Playback, Tracker
from .trakt import TraktClient, TraktDestination, TraktError, TraktNotFound

_LOGGER = logging.getLogger(__name__)

TICK = timedelta(seconds=10)
SAVE_DELAY_SECONDS = 1
# How long a viewing that goes on is noted since, at the latest when it stops.
EXTENDED_SAVE_DELAY_SECONDS = 60
QUEUE = "trakt"
# An identification that failed is tried again after this long.
RETRY_IDENTIFY_SECONDS = 300
# A playback reported by an action is forgotten after this long without news.
REPORT_SECONDS = 6 * 3600
# Followed players silent for this long, while video played elsewhere on this
# many different days, means the wrong players are followed.
SILENT_SECONDS = 14 * 86400
SILENT_DAYS = 3
SILENCE_CHECK_SECONDS = 60
SYNC_CHECK = timedelta(minutes=5)


class VideoScrobbler:
    """Link between Home Assistant, the tracker and Trakt."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Read the configuration of the entry."""
        self.hass = hass
        self.entry = entry
        config = entry.data
        self._players: list[str] = config.get(CONF_MEDIA_PLAYERS) or []
        self._all_players: bool = config.get(CONF_ALL_PLAYERS, False)
        self._excluded: list[str] = config.get(CONF_EXCLUDED_PLAYERS) or []
        self._conditions: list[str] = config.get(CONF_CHECK_ENTITY) or []
        self._send_watching: bool = config.get(CONF_UPDATE_WATCHING, True)
        self.tracker = Tracker(config.get(CONF_SCROBBLE_PERCENTAGE, DEFAULT_PERCENTAGE))
        self.client = TraktClient(hass, entry)
        self.plex: Plex | None = None
        if config.get(CONF_PLEX_SERVER_URL) and config.get(CONF_PLEX_TOKEN):
            self.plex = Plex(
                hass,
                config[CONF_PLEX_SERVER_URL],
                config[CONF_PLEX_TOKEN],
                config.get(CONF_PLEX_LIBRARIES) or [],
            )
        self.identifier = Identifier(
            self.client,
            self.plex,
            hass.config.language,
            config.get(CONF_MATCH_BY_TITLE, False),
        )
        self.delivery: Delivery = Delivery(QUEUE, TraktDestination(self.client))
        # Set by the setup of the entry.
        self.coordinator: Any = None
        self.settings: dict[str, Any] = {}
        self.last_sync: datetime | None = None
        # Why each player is scrobbled or not, for the diagnostics.
        self.decisions: dict[str, str] = {}
        self._store = storage(hass, entry.entry_id)
        self._listeners: list[Callable[[], None]] = []
        self._identified: dict[tuple, tuple[Media | None, float]] = {}
        self._identifying: set[tuple] = set()
        self._reported: dict[str, tuple[str, dict[str, Any], float]] = {}
        self._silence: dict[str, Any] = {}
        self._silence_checked = 0.0
        self._reading = False
        self._shown: tuple = ()
        # Button, timer, action and setup never import at the same time: each
        # one would send what the other is sending.
        self._importing = asyncio.Lock()
        # Seconds between two automatic syncs, 0 when off, and the last run.
        self._sync_every = 0
        self._synced_at = 0.0

    async def async_start(self, last_sync: str | None = None) -> None:
        """Restore what was waiting, then start following.

        The date of the last history sync is given by a takeover.
        """
        saved = await self._store.async_load() or {}
        self.tracker.history = [load_watch(item) for item in saved.get("history", [])]
        self.delivery = Delivery(
            "Trakt",
            TraktDestination(self.client),
            [load_watch(item) for item in saved.get("pending", {}).get(QUEUE, [])],
            self._async_changed,
            lambda: self.entry.async_start_reauth(self.hass),
        )
        if stored := saved.get("last_sync") or last_sync:
            self.last_sync = dt_util.parse_datetime(stored)
        if last_sync:
            self._async_changed()
        self._silence = saved.get("silence") or {}
        self._synced_at = saved.get("synced_at") or 0.0
        self.entry.async_on_unload(async_at_started(self.hass, self._async_follow))

    async def async_stop(self) -> None:
        """Save what is still waiting."""
        await self._store.async_save(self._dump())

    @property
    def pending(self) -> int:
        """Number of watches waiting for Trakt."""
        return len(self.delivery.pending)

    @property
    def last_watch(self) -> Watch | None:
        """Last item that counted."""
        return self.tracker.history[-1] if self.tracker.history else None

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Call the listener whenever something visible changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_report(self, name: str, state: str, attributes: dict[str, Any]) -> None:
        """Take a playback described by an action as if a player showed it."""
        self._reported[f"reported.{name}"] = (state, attributes, time.time())
        self._async_observe()

    async def _async_follow(self, hass: HomeAssistant) -> None:
        @callback
        def is_followed(data: Any) -> bool:
            entity_id: str = data["entity_id"]
            if entity_id in self._conditions:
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

        unload = self.entry.async_on_unload
        unload(
            hass.bus.async_listen(
                EVENT_STATE_CHANGED, state_changed, event_filter=is_followed
            )
        )
        unload(async_track_time_interval(hass, tick, TICK))
        config = self.entry.data
        if self.plex and config.get(CONF_AUTO_SYNC_HISTORY):
            try:
                hours = max(1, int(config.get(CONF_AUTO_SYNC_INTERVAL_HOURS) or 0))
            except (TypeError, ValueError):
                hours = DEFAULT_SYNC_HOURS

            self._sync_every = hours * 3600

            @callback
            def sync(now: datetime) -> None:
                if self._sync_due():
                    self._run(self.async_sync_history())

            # Checked often rather than timed from the start: a restart every
            # night must not push the next sync back for ever.
            unload(async_track_time_interval(hass, sync, SYNC_CHECK))
        if self.plex:
            self._run(self._async_first_plex())
        self._async_observe()
        self._async_deliver()

    async def _async_first_plex(self) -> None:
        """Connect to Plex, then run the import asked during the setup, once."""
        if not self.plex or not await self.plex.async_connect():
            return
        self._async_notify(force=True)
        data = self.entry.data
        if data.get(CONF_IMPORT_ON_SETUP):
            start = dt_util.parse_datetime(data.get(CONF_IMPORT_START_DATE) or "")
            summary = await self.async_import_history(
                dt_util.as_utc(start) if start else datetime(1970, 1, 2, tzinfo=UTC),
                False,
            )
            if summary.get("errors"):
                # Asked again at the next start: what went through is skipped.
                return
            done = {
                key: value
                for key, value in self.entry.data.items()
                if key not in (CONF_IMPORT_ON_SETUP, CONF_IMPORT_START_DATE)
            }
            self.hass.config_entries.async_update_entry(self.entry, data=done)
        elif self._sync_due():
            await self.async_sync_history()

    def _sync_due(self) -> bool:
        """Whether the automatic sync last ran longer ago than its interval."""
        return bool(
            self._sync_every
            and not self._importing.locked()
            and time.time() - self._synced_at >= self._sync_every
        )

    async def async_import_history(self, since: datetime, dry_run: bool) -> dict:
        """Send the Plex history since a date to Trakt."""
        if not self.plex:
            return {"errors": 1, "dry_run": dry_run, "reason": "Plex is not connected"}
        async with self._importing:
            summary = await history.async_import(
                self.client,
                self.plex,
                self.identifier,
                since,
                dry_run,
                [*self.tracker.history, *self.delivery.pending],
            )
        newest = summary.pop("newest")
        if not dry_run:
            self._synced_at = time.time()
        # Plex may have just been found again.
        self._async_notify(force=True)
        if newest and not dry_run and not summary["errors"]:
            if not self.last_sync or newest > self.last_sync:
                self.last_sync = newest
        if not dry_run:
            self._async_changed(force=True)
        return summary

    async def async_sync_history(self) -> dict:
        """Send what was watched on Plex since the last time."""
        since = self.last_sync or dt_util.utcnow() - history.FIRST_SYNC
        return await self.async_import_history(since, False)

    @callback
    def _async_observe(self) -> None:
        """Look at the players and handle what changed."""
        now = time.time()
        update = self.tracker.observe(self._read_players(now), now)
        if self._send_watching:
            for action, change in (("start", update.start), ("pause", update.pause)):
                if change:
                    self._run(self._async_watching(action, *change))
        for watch in update.watched:
            _LOGGER.debug("%s counts as watched", watch.label)
            self.delivery.add(watch)
        if update.watched:
            self._async_changed()
            self._async_deliver()
        elif update.extended:
            self._store.async_delay_save(self._dump, EXTENDED_SAVE_DELAY_SECONDS)
        self._async_notify()

    def _read_players(self, now: float) -> list[Playback]:
        """Return the identified playbacks, highest priority first."""
        self._reading = True
        try:
            return self._identified_playbacks(now)
        finally:
            self._reading = False

    def _identified_playbacks(self, now: float) -> list[Playback]:
        registry = er.async_get(self.hass)
        followed = self._players
        if self._all_players:
            followed = [
                entity_id
                for entity_id in self.hass.states.async_entity_ids("media_player")
                if entity_id not in self._excluded
            ]
        raws: list[Raw] = []
        allowed = conditions_met(self.hass, self._conditions)
        if allowed:
            for entity_id in followed:
                state = self.hass.states.get(entity_id)
                known = registry.async_get(entity_id)
                if state is None or (known and known.platform == DOMAIN):
                    continue
                raw = read_player(
                    entity_id,
                    state.state,
                    state.attributes,
                    now,
                    known.platform if known else None,
                )
                if raw:
                    raws.append(raw)
        for name, (state, attributes, at) in list(self._reported.items()):
            if now - at > REPORT_SECONDS or state not in ("playing", "paused"):
                del self._reported[name]
            elif raw := read_player(name, state, attributes, now):
                raws.append(raw)

        playbacks = []
        for raw in raws:
            media = self._media_of(raw, now)
            if media:
                playbacks.append(
                    Playback(raw.player, media, raw.playing, raw.position, raw.duration)
                )
        if playbacks or self._all_players or not self._players:
            self._silence = {"since": now}
            ir.async_delete_issue(self.hass, DOMAIN, self._silence_issue)
        elif allowed and now - self._silence_checked >= SILENCE_CHECK_SECONDS:
            self._silence_checked = now
            self._check_silence(now, set(followed))
        return playbacks

    def _media_of(self, raw: Raw, now: float) -> Media | None:
        """Return what a player shows, asking for it when not known yet."""
        key = raw.fingerprint
        known = self._identified.get(key)
        if known and (known[0] or now - known[1] < RETRY_IDENTIFY_SECONDS):
            return known[0]
        if key not in self._identifying:
            self._identifying.add(key)
            self._run(self._async_identify(raw))
        # Tasks start at once: one that had nothing to wait for is done.
        return self._identified.get(key, (None,))[0]

    async def _async_identify(self, raw: Raw) -> None:
        key = raw.fingerprint
        try:
            media, reason = await self.identifier.identify(raw)
        except TraktNotFound as err:
            media, reason = None, f"Trakt refused the search: {err}"
        finally:
            self._identifying.discard(key)
        decision = f"{media.label}: {reason}" if media else f"not scrobbled: {reason}"
        if self.decisions.get(raw.player) != decision:
            _LOGGER.debug("%s: %s", raw.player, decision)
        self.decisions[raw.player] = decision
        if len(self._identified) > 200:
            self._identified.clear()
        self._identified[key] = (media, time.time())
        if media and not self._reading:
            self._async_observe()

    async def _async_watching(self, action: str, media: Media, progress: float) -> None:
        """Update the "watching" status. Not worth a retry."""
        try:
            await self.client.post(
                f"/scrobble/{action}", {**media.scrobble_body(), "progress": progress}
            )
        except (TraktError, TraktNotFound) as err:
            _LOGGER.debug("Watching status not updated for %s: %s", media.label, err)

    def _check_silence(self, now: float, followed: set[str]) -> None:
        """Warn when only players that are not followed show movies and shows.

        A followed player that is unavailable is normal: Plex players only
        exist while they play. What is not normal is weeks without anything
        from the followed players while video plays elsewhere.
        """
        silence = self._silence
        silence.setdefault("since", now)
        registry = er.async_get(self.hass)
        today = dt_util.utcnow().date().isoformat()
        for state in self.hass.states.async_all("media_player"):
            known = registry.async_get(state.entity_id)
            if (
                state.entity_id in followed
                or (known and known.platform == DOMAIN)
                or not looks_like_video(state.state, state.attributes)
            ):
                continue
            if today not in silence.setdefault("days", []):
                silence["days"] = [*silence["days"][-30:], today]
                self._async_changed()
            if state.entity_id not in silence.setdefault("players", []):
                silence["players"] = [*silence["players"][-9:], state.entity_id]
        if (
            now - silence["since"] >= SILENT_SECONDS
            and len(silence.get("days", [])) >= SILENT_DAYS
        ):
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self._silence_issue,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="followed_players_silent",
                translation_placeholders={
                    "entry": self.entry.title,
                    "days": str(int((now - silence["since"]) // 86400)),
                    "players": ", ".join(silence.get("players", [])),
                },
            )

    @property
    def _silence_issue(self) -> str:
        return f"followed_players_silent_{self.entry.entry_id}"

    @callback
    def _async_deliver(self) -> None:
        now = time.time()
        if self.delivery.due(now):
            self._run(self.delivery.flush(now))

    def _run(self, work: Coroutine[Any, Any, Any]) -> None:
        self.entry.async_create_background_task(self.hass, work, f"{DOMAIN} video")

    @callback
    def _async_changed(self, force: bool = False) -> None:
        """Save the queue and the history."""
        self._store.async_delay_save(self._dump, SAVE_DELAY_SECONDS)
        self._async_notify(force)

    @callback
    def _async_notify(self, force: bool = False) -> None:
        current = self.tracker.current
        shown = (
            current and (current.media, current.playing, round(current.progress)),
            self.pending,
        )
        if shown == self._shown and not force:
            return
        self._shown = shown
        for listener in self._listeners:
            listener()

    def _dump(self) -> dict[str, Any]:
        return {
            "history": [save_watch(watch) for watch in self.tracker.history],
            "pending": {QUEUE: [save_watch(watch) for watch in self.delivery.pending]},
            "last_sync": self.last_sync.isoformat() if self.last_sync else None,
            "silence": self._silence,
            "synced_at": self._synced_at,
        }
