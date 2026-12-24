"""Entity showing what the scrobbler is following."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerState,
    MediaType,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_KIND, DOMAIN, KIND_VIDEO
from .scrobbler import Scrobbler, ScrobblerConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ScrobblerConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add the entity of a scrobbler."""
    if entry.data.get(CONF_KIND) == KIND_VIDEO:
        from .video.entities import VideoMediaPlayer  # noqa: PLC0415

        async_add_entities([VideoMediaPlayer(entry)])
        return
    async_add_entities(
        [ScrobblerMediaPlayer(entry.data[CONF_NAME], entry.runtime_data)]
    )


class ScrobblerMediaPlayer(MediaPlayerEntity):
    """The track being listened to, as seen by the scrobbler."""

    _attr_should_poll = False
    _attr_media_content_type = MediaType.MUSIC

    def __init__(self, name: str, scrobbler: Scrobbler) -> None:
        """Keep the identity used since the first version."""
        self._attr_name = name
        self._attr_unique_id = f"{DOMAIN}-{name}"
        self._scrobbler = scrobbler

    async def async_added_to_hass(self) -> None:
        """Follow the scrobbler."""
        self.async_on_remove(
            self._scrobbler.async_add_listener(self.async_write_ha_state)
        )

    @property
    def state(self) -> MediaPlayerState:
        """Return whether a track is being followed."""
        if self._scrobbler.tracker.current:
            return MediaPlayerState.PLAYING
        return MediaPlayerState.IDLE

    @property
    def media_title(self) -> str | None:
        """Return the title of the current track."""
        track = self._scrobbler.tracker.current
        return track.title if track else None

    @property
    def media_artist(self) -> str | None:
        """Return the artist of the current track."""
        track = self._scrobbler.tracker.current
        return track.artist if track else None

    @property
    def media_album_name(self) -> str | None:
        """Return the album of the current track."""
        track = self._scrobbler.tracker.current
        return track.album if track else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the last scrobble and what is still waiting."""
        last = self._scrobbler.last_listen
        return {
            "last_scrobble": f"{last.track.artist} - {last.track.title}"
            if last
            else None,
            "pending_scrobbles": self._scrobbler.pending,
        }
