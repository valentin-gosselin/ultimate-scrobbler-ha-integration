"""Decide what was watched, independently of Home Assistant.

Unlike music, a film is often watched in several sittings, so what counts is
the position reached, wherever the viewing started: the beginning may have
been seen another day, or before Home Assistant knew about it. Measured time
is the guard: at least half of what lies between the position the viewing
started at and the position reached must have been spent watching, so that
skipping to the end does not make a film watched. A jump during the first
minute is taken for the search of where one had stopped.

The same playback may show up on several players (a Cast device and the Plex
client on it): it is followed once. Two different items on two players are both
followed, but Trakt only shows one "watching" status, the one of the player
placed first.

This module has no Home Assistant import on purpose.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from .media import EPISODE, Media, Watch

# Shorter items are trailers, extras or previews. Episodes can be very short
# (Bref, Kaamelott), movies cannot.
MIN_EPISODE_SECONDS = 60
MIN_MOVIE_SECONDS = 300
# A gap between two observations longer than this is not watching time.
MAX_STEP_SECONDS = 60
# Time really spent watching before the position is trusted, at most. Until
# then, the viewing is considered to start wherever the player is taken.
MIN_WATCHED_SECONDS = 60
# Share of the distance covered since the viewing started that must have been
# watched: room for skipped credits and recaps, not for skipping the film.
MIN_WATCHED_SHARE = 0.5
# A paused item is forgotten after this long without being seen.
RESUME_SECONDS = 4 * 3600
# Position under which an item that already counted is being watched again.
RESTART_SECONDS = 120
HISTORY_SIZE = 50


@dataclass(frozen=True)
class Playback:
    """An identified item on a playing or paused player."""

    player: str
    media: Media
    playing: bool = True
    position: float | None = None
    duration: int | None = None


@dataclass
class Session:
    """One item being followed."""

    media: Media
    last_seen: float
    playing: bool = False
    watched: float = 0.0
    position: float | None = None
    first_position: float | None = None
    duration: int | None = None
    counted: bool = False

    @property
    def progress(self) -> float:
        """Percentage reached."""
        if not self.duration or self.position is None:
            return 0.0
        return round(min(max(self.position / self.duration, 0), 1) * 100, 1)


@dataclass
class Update:
    """What changed after an observation."""

    # Trakt should show this item as being watched, at this percentage.
    start: tuple[Media, float] | None = None
    # The item shown as being watched was paused or stopped.
    pause: tuple[Media, float] | None = None
    watched: list[Watch] = field(default_factory=list)
    # A viewing that already counted is still going on: the history changed.
    extended: bool = False


@dataclass
class Tracker:
    """Turn player observations into watches."""

    percentage: int = 80
    history: list[Watch] = field(default_factory=list)
    _sessions: dict[tuple, Session] = field(default_factory=dict)
    _watching: tuple | None = None
    _now: float = 0.0

    @property
    def current(self) -> Session | None:
        """The item to show: the one playing, else one that is paused."""
        if self._watching in self._sessions:
            return self._sessions[self._watching]
        return next(
            (item for item in self._sessions.values() if item.last_seen == self._now),
            None,
        )

    def threshold(self, media: Media, duration: int | None) -> float | None:
        """Position in seconds where an item counts, None if it never does."""
        shortest = MIN_EPISODE_SECONDS if media.kind == EPISODE else MIN_MOVIE_SECONDS
        if not duration or duration < shortest:
            return None
        return duration * self.percentage / 100

    def observe(self, playbacks: Iterable[Playback], now: float) -> Update:
        """Process the playing and paused players, highest priority first."""
        update = Update()
        self._now = now
        seen: dict[tuple, Playback] = {}
        for item in playbacks:
            # A playing view of an item wins over a paused one.
            known = seen.get(item.media.key)
            if known is None or (item.playing and not known.playing):
                seen[item.media.key] = item

        for key, item in seen.items():
            session = self._session_for(key, item, now)
            step = now - session.last_seen
            moved = session.playing and item.playing and 0 < step <= MAX_STEP_SECONDS
            if moved:
                session.watched += step
            if item.position is not None:
                session.position = item.position
            elif moved and session.position is not None:
                session.position += step
            if session.position is not None and (
                session.first_position is None
                or session.watched < MIN_WATCHED_SECONDS
            ):
                session.first_position = max(session.position - session.watched, 0)
            session.duration = item.duration or session.duration or item.media.runtime
            session.playing = item.playing
            session.last_seen = now
            self._count(session, now, update)
            if session.counted and moved:
                update.extended = self._extend(key, now) or update.extended

        for key, session in list(self._sessions.items()):
            if key in seen:
                continue
            step = now - session.last_seen
            if session.playing:
                # Players often vanish right at the end, without a last update:
                # the item played until now at most.
                if 0 < step <= MAX_STEP_SECONDS and session.position is not None:
                    session.watched += step
                    session.position += step
                    self._count(session, now, update)
                session.playing = False
            if step > RESUME_SECONDS:
                del self._sessions[key]

        leader = next((item for item in seen.values() if item.playing), None)
        target = leader.media.key if leader else None
        if target != self._watching:
            previous = self._sessions.get(self._watching)
            if leader:
                session = self._sessions[target]
                update.start = (session.media, session.progress)
            elif previous and not previous.counted:
                update.pause = (previous.media, previous.progress)
            self._watching = target
        return update

    def _session_for(self, key: tuple, item: Playback, now: float) -> Session:
        session = self._sessions.get(key)
        if (
            session
            and now - session.last_seen <= RESUME_SECONDS
            and not _restarted(session, item)
        ):
            return session
        session = self._sessions[key] = Session(item.media, now)
        return session

    def _extend(self, key: tuple, now: float) -> bool:
        """Note that the viewing of the last watch of an item still goes on."""
        for index in range(len(self.history) - 1, -1, -1):
            if self.history[index].media.key == key:
                history = list(self.history)
                history[index] = replace(history[index], seen_until=int(now))
                self.history = history
                return True
        return False

    def _count(self, session: Session, now: float, update: Update) -> None:
        needed = self.threshold(session.media, session.duration)
        if session.counted or needed is None or session.position is None:
            return
        if session.position < needed:
            return
        if session.watched < min(MIN_WATCHED_SECONDS, needed / 2):
            return
        covered = session.position - (session.first_position or 0)
        if session.watched < covered * MIN_WATCHED_SHARE:
            return
        session.counted = True
        resumed_after = (session.first_position or 0) >= needed
        if resumed_after and any(
            past.media.key == session.media.key for past in self.history
        ):
            # The end of something that counted before Home Assistant restarted,
            # or before a long pause.
            return
        watch = Watch(session.media, int(now))
        self.history = [*self.history[-(HISTORY_SIZE - 1) :], watch]
        update.watched.append(watch)


def _restarted(session: Session, item: Playback) -> bool:
    """Whether an item that already counted is being watched again."""
    return bool(
        session.counted
        and item.position is not None
        and session.position is not None
        and item.position <= RESTART_SECONDS
        and item.position < session.position
    )
