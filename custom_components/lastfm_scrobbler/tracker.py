"""Decide what was listened to, independently of Home Assistant.

One playback often shows up on several media_player entities at once (a Music
Assistant player, a universal player wrapping it, a Plex client...). Instead of
following entities, the tracker follows the *track*: at any time there is one
current session, and it carries on when another entity reports the same track.

Listening time is accumulated from the clock while something is playing, so
seeking forward does not count, and neither does time spent while the user's
conditions (being home, a switch...) are not met.

This module has no Home Assistant import on purpose: it is plain logic, tested
on its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

# Last.fm rules: tracks must be longer than 30 seconds, and are scrobbled at
# half their length or after 4 minutes, whichever comes first.
MIN_TRACK_SECONDS = 30
MAX_THRESHOLD_SECONDS = 240
# Without a duration (radio, streams) we wait this long before counting.
UNKNOWN_DURATION_THRESHOLD = 30
# A gap between two observations longer than this is not listening time (the
# system was suspended or stalled).
MAX_STEP_SECONDS = 60
# A paused or briefly replaced track can be resumed within this delay.
RESUME_SECONDS = 30 * 60
# A track that already counted and comes back where it stopped is the same
# play for this long, so that a long pause does not count it twice.
LONG_PAUSE_SECONDS = 24 * 3600
POSITION_TOLERANCE_SECONDS = 60
# Position under which a track that already counted is considered restarted.
RESTART_POSITION_SECONDS = 15


@dataclass(frozen=True)
class Track:
    """What is being played."""

    artist: str
    title: str
    album: str | None = None
    album_artist: str | None = None
    duration: int | None = None

    @property
    def key(self) -> tuple[str, str]:
        """Identity of the track, ignoring case, spacing and album."""
        return (
            " ".join(self.artist.casefold().split()),
            " ".join(self.title.casefold().split()),
        )


@dataclass(frozen=True)
class Listen:
    """A track that was listened to long enough, with its start time."""

    track: Track
    listened_at: int

    @property
    def label(self) -> str:
        """Name used in the logs."""
        return f"{self.track.title} by {self.track.artist}"


@dataclass(frozen=True)
class Observation:
    """State of one playing media_player. Only playing players are observed."""

    player: str
    track: Track
    position: float | None = None
    # False for what is not a song (a jingle). It still counts as the active
    # player, so that a mirror of the same playback is not scrobbled instead.
    allowed: bool = True
    # Music Assistant provider the track comes from, when known.
    provider: str | None = None
    # Provider really streaming it: a track saved in the Music Assistant library
    # only says "library" above, wherever it is played from.
    stream_provider: str | None = None
    # True when the player looks stuck: any other player is preferred.
    stale: bool = False
    # True when "not allowed" is only a guess made without a duration: a view
    # of the same track that has one knows better.
    guessed: bool = False


@dataclass
class _Session:
    track: Track
    started_at: float
    last_seen: float
    heard: float = 0.0
    position: float | None = None
    counted: bool = False
    # Player the track is followed on.
    player: str | None = None
    providers: frozenset[str] = frozenset()


@dataclass
class Update:
    """What changed after an observation."""

    now_playing: Track | None = None
    listen: Listen | None = None
    # Providers of the track, gathered from every player showing it: each
    # destination decides whether it wants them.
    providers: frozenset[str] = frozenset()


@dataclass
class Tracker:
    """Turn player observations into listens."""

    percentage: int = 50
    # Keep following the current track while it plays, even when a player placed
    # higher in the list starts another one. Used when the order means nothing.
    sticky: bool = False
    history: list[Listen] = field(default_factory=list)
    _current: _Session | None = None
    _previous: _Session | None = None
    _was_playing: bool = False
    _first: bool = True

    @property
    def current(self) -> Track | None:
        """Track being listened to, if any."""
        return self._current.track if self._current and self._was_playing else None

    def threshold(self, duration: int | None) -> float | None:
        """Seconds to listen before a track counts, None if it never does."""
        if not duration or duration <= 0:
            return UNKNOWN_DURATION_THRESHOLD
        if duration <= MIN_TRACK_SECONDS:
            return None
        return min(duration * self.percentage / 100, MAX_THRESHOLD_SECONDS)

    def observe(self, observations: Iterable[Observation], now: float) -> Update:
        """Process the playing players, highest priority first."""
        startup, self._first = self._first, False
        seen = list(observations)
        leader = self._leader(seen)
        if leader is None or not leader.allowed:
            self._was_playing = False
            return Update()

        update = Update()
        session = self._session_for(leader, now, startup)
        if self._was_playing and session is self._current:
            step = now - session.last_seen
            if 0 < step <= MAX_STEP_SECONDS:
                session.heard += step
        if session is not self._current or not self._was_playing:
            update.now_playing = leader.track
        if session is not self._current:
            self._previous, self._current = self._current, session

        session.last_seen = now
        session.position = leader.position
        session.player = leader.player
        session.providers |= {
            provider
            for item in seen
            if item.track.key == leader.track.key
            for provider in (item.provider, item.stream_provider)
            if provider
        }
        update.providers = session.providers
        # Metadata can be completed after the track started.
        session.track = _merge(session.track, leader.track)
        self._was_playing = True

        needed = self.threshold(session.track.duration)
        if not session.counted and needed is not None and session.heard >= needed:
            session.counted = True
            listen = Listen(session.track, int(session.started_at))
            if not self._already_counted(listen, now):
                self.history = [*self.history[-49:], listen]
                update.listen = listen
        return update

    def _leader(self, seen: list[Observation]) -> Observation | None:
        """Choose the player to follow."""
        seen = [item for item in seen if not item.stale] or seen
        if not seen:
            return None
        leader = seen[0]
        if self.sticky and self.current and self._current:
            leader = self._sticky_leader(self._current, seen) or leader
        # Another view of the same playback can reveal that it is excluded.
        same = [item for item in seen if item.track.key == leader.track.key]
        sure = any(item.allowed and item.track.duration for item in same)
        for item in same:
            if not item.allowed and not (item.guessed and sure):
                return item
        if not leader.allowed:
            # A guess that a fuller view of the same track contradicts.
            return next(item for item in same if item.allowed and item.track.duration)
        return leader

    @staticmethod
    def _sticky_leader(session: _Session, seen: list[Observation]) -> Observation | None:
        """Stay on the current track, on the player it is followed on."""
        key = session.track.key
        followed = next((item for item in seen if item.player == session.player), None)
        if followed and followed.track.key != key:
            # That player moved on: whoever still shows the track lags or is stuck.
            return followed
        same = [item for item in seen if item.track.key == key]
        if followed and followed.position is not None:
            return followed
        # A player giving its position is a better guide than one that does not.
        moving = next((item for item in same if item.position is not None), None)
        return moving or followed or (same[0] if same else None)

    def _session_for(self, seen: Observation, now: float, startup: bool) -> _Session:
        for session in (self._current, self._previous):
            if (
                session
                and session.track.key == seen.track.key
                and not _restarted(session, seen)
                and (
                    now - session.last_seen <= RESUME_SECONDS
                    or _continued(session, seen, now)
                )
            ):
                return session
        # Home Assistant may start while a track is playing: trust its position
        # then. Otherwise listening starts now, whatever the position is.
        credit = max(seen.position or 0.0, 0.0) if startup else 0.0
        if seen.track.duration:
            credit = min(credit, seen.track.duration)
        return _Session(seen.track, now - credit, now, heard=credit)

    def _already_counted(self, listen: Listen, now: float) -> bool:
        """Whether this play was counted before a restart of Home Assistant."""
        length = listen.track.duration or MAX_THRESHOLD_SECONDS
        return any(
            past.track.key == listen.track.key
            and abs(listen.listened_at - past.listened_at) < length * 0.9
            for past in self.history
        )


def _restarted(session: _Session, seen: Observation) -> bool:
    """Whether a track that already counted is being played again."""
    return bool(
        session.counted
        and seen.position is not None
        and session.position is not None
        and seen.position <= RESTART_POSITION_SECONDS
        and seen.position < session.position
    )


def _continued(session: _Session, seen: Observation, now: float) -> bool:
    """Whether a counted track resumes where it was left, after a long pause."""
    return bool(
        session.counted
        and now - session.last_seen <= LONG_PAUSE_SECONDS
        and seen.position is not None
        and session.position is not None
        and seen.position > RESTART_POSITION_SECONDS
        and abs(seen.position - session.position) <= POSITION_TOLERANCE_SECONDS
    )


def _merge(old: Track, new: Track) -> Track:
    """Complete the metadata of a track with its latest view.

    The latest value wins: players often publish the new title first, next to
    the album and the duration of the previous track, and correct them after.
    """
    return Track(
        artist=old.artist,
        title=old.title,
        album=new.album or old.album,
        album_artist=new.album_artist or old.album_artist,
        duration=new.duration or old.duration,
    )
