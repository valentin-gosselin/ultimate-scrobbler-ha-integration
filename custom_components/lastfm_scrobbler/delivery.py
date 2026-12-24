"""Deliver listens to one destination, however long it is unavailable."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable

from .destinations import (
    Destination,
    DestinationAuthError,
    DestinationError,
    DestinationRejected,
)
from .source import ProviderFilter
from .tracker import Listen, Track

_LOGGER = logging.getLogger(__name__)

FIRST_RETRY_SECONDS = 60
MAX_RETRY_SECONDS = 3600
# Several months of music: a safeguard for a destination that never comes back.
MAX_PENDING = 10_000


class Delivery:
    """Queue of the listens a destination has not received yet."""

    def __init__(
        self,
        name: str,
        destination: Destination,
        pending: Iterable[Listen] = (),
        on_change: Callable[[], None] = lambda: None,
        on_auth_error: Callable[[], None] = lambda: None,
        provider_filter: ProviderFilter = ProviderFilter(),
    ) -> None:
        """Start with the listens left from the previous run."""
        self.name = name
        self.pending = list(pending)
        self.provider_filter = provider_filter
        self._destination = destination
        self._on_change = on_change
        self._on_auth_error = on_auth_error
        self._lock = asyncio.Lock()
        self._failures = 0
        self._retry_at = 0.0

    def add(self, listen: Listen) -> None:
        """Queue a listen."""
        self.pending.append(listen)
        if len(self.pending) > MAX_PENDING:
            _LOGGER.warning("%s: too many listens waiting, oldest dropped", self.name)
            del self.pending[:-MAX_PENDING]
        self._on_change()

    def due(self, now: float) -> bool:
        """Tell whether it is time to send something."""
        return bool(self.pending) and not self._lock.locked() and now >= self._retry_at

    async def flush(self, now: float) -> None:
        """Send everything that is waiting, oldest first."""
        async with self._lock:
            while self.pending:
                listen = self.pending[0]
                track = listen.track
                try:
                    await self._destination.submit(listen)
                except DestinationRejected as err:
                    _LOGGER.warning(
                        "%s refused %s by %s: %s",
                        self.name,
                        track.title,
                        track.artist,
                        err,
                    )
                except DestinationError as err:
                    self._postpone(now, err)
                    return
                else:
                    _LOGGER.info(
                        "Scrobbled %s by %s to %s", track.title, track.artist, self.name
                    )
                    if self._failures:
                        _LOGGER.info("%s is available again", self.name)
                    self._failures = 0
                    self._retry_at = 0.0
                # Looked up again: the queue may have been trimmed meanwhile.
                if self.pending and self.pending[0] is listen:
                    del self.pending[0]
                self._on_change()

    async def now_playing(self, track: Track) -> None:
        """Tell what is being played. Not worth a retry."""
        try:
            await self._destination.now_playing(track)
        except (DestinationError, DestinationRejected) as err:
            _LOGGER.debug("%s: now playing not updated: %s", self.name, err)

    def _postpone(self, now: float, err: DestinationError) -> None:
        delay = min(FIRST_RETRY_SECONDS * 2**self._failures, MAX_RETRY_SECONDS)
        if isinstance(err, DestinationAuthError):
            delay = MAX_RETRY_SECONDS
        if err.retry_after is not None:
            delay = min(max(err.retry_after, 1), MAX_RETRY_SECONDS)
        self._retry_at = now + delay
        # One line per outage, not one per attempt.
        _LOGGER.log(
            logging.DEBUG if self._failures else logging.WARNING,
            "%s is unavailable, %d listen(s) kept for later: %s",
            self.name,
            len(self.pending),
            err,
        )
        self._failures = min(self._failures + 1, 10)
        if isinstance(err, DestinationAuthError):
            self._on_auth_error()
        elif len(self.pending) > 1:
            # Should this listen be the problem, let the others through. The
            # order does not matter, each one has its own time.
            self.pending.append(self.pending.pop(0))
