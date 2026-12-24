"""Take over an installation of Trakt Scrobbler, and give it back.

Trakt replaces the refresh token each time it is used: two integrations using
the same one lock each other out. So at any time one entry owns the tokens and
the other one is not loaded. The old entry is disabled, never deleted, and only
once everything has moved.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from ..const import CONF_KIND, DOMAIN, KIND_VIDEO
from .const import (
    CONF_IMPORT_ON_SETUP,
    CONF_IMPORT_START_DATE,
    CONF_TAKEOVER,
    OLD_DOMAIN,
    TAKEOVER_ENTRY_ID,
    TAKEOVER_PENDING,
    TOKEN_KEYS,
)
from .trakt import TraktClient, async_refresh_done

_LOGGER = logging.getLogger(__name__)

OLD_SYNC_STORE = "trakt_scrobbler_last_history_sync"
PLAYER_KEY = "scrobbler"


class TakeoverError(HomeAssistantError):
    """The takeover could not be done. Nothing is left half moved."""


@callback
def taken_over(hass: HomeAssistant, old_entry_id: str) -> ConfigEntry | None:
    """Return the video entry that took an old entry over, if any."""
    for entry in hass.config_entries.async_entries(DOMAIN):
        if (entry.data.get(CONF_TAKEOVER) or {}).get(TAKEOVER_ENTRY_ID) == old_entry_id:
            return entry
    return None


@callback
def candidates(hass: HomeAssistant) -> list[ConfigEntry]:
    """Return the entries of Trakt Scrobbler that can be taken over."""
    return [
        entry
        for entry in hass.config_entries.async_entries(OLD_DOMAIN)
        if not entry.disabled_by and not taken_over(hass, entry.entry_id)
    ]


async def _async_stop(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Unload an entry so that it no longer uses its tokens."""
    if entry.state is ConfigEntryState.NOT_LOADED:
        await async_refresh_done(hass, entry.entry_id)
        return
    try:
        unloaded = await hass.config_entries.async_unload(entry.entry_id)
    except HomeAssistantError as err:
        raise TakeoverError(str(err)) from err
    if not unloaded:
        raise TakeoverError(f"{entry.title} could not be stopped")
    # Its tokens are about to be copied: not while they are being renewed.
    await async_refresh_done(hass, entry.entry_id)


async def async_prepare(hass: HomeAssistant, old: ConfigEntry) -> dict[str, Any]:
    """Stop the old entry, check its account and return the data of the new one.

    The account is checked with the old entry still the owner of the tokens:
    if they are renewed on the way, that is where they are saved.
    """
    await _async_stop(hass, old)
    try:
        await TraktClient(hass, old).get("/users/settings")
    except Exception:
        await hass.config_entries.async_setup(old.entry_id)
        raise
    data = {**old.data, **old.options}
    for key in (CONF_IMPORT_ON_SETUP, CONF_IMPORT_START_DATE):
        data.pop(key, None)
    return {
        **data,
        CONF_KIND: KIND_VIDEO,
        CONF_TAKEOVER: {TAKEOVER_ENTRY_ID: old.entry_id, TAKEOVER_PENDING: True},
    }


def _old_unique_id(old: ConfigEntry, key: str) -> str:
    if key == PLAYER_KEY:
        return f"{OLD_DOMAIN}-{old.data.get('name', 'Trakt Scrobbler')}"
    return f"{old.entry_id}_{key}"


@callback
def _move(
    hass: HomeAssistant,
    source: ConfigEntry,
    target: ConfigEntry,
    old: ConfigEntry,
) -> None:
    """Move the device and the entities of an entry to another one.

    Entity ids do not change, so history, dashboards and automations follow.
    """
    to_new = target.domain == DOMAIN
    new = target if to_new else source
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    # Entities first: those still linked to the entry a device leaves are deleted.
    for entity in er.async_entries_for_config_entry(entities, source.entry_id):
        if to_new:
            if entity.unique_id == _old_unique_id(old, PLAYER_KEY):
                key = PLAYER_KEY
            else:
                key = entity.unique_id.removeprefix(f"{old.entry_id}_")
            unique_id = f"{new.entry_id}_{key}"
        else:
            unique_id = _old_unique_id(
                old, entity.unique_id.removeprefix(f"{new.entry_id}_")
            )
        # A stopped entity still shows as unavailable, and older versions of
        # Home Assistant then refuse to move it. It comes back once loaded.
        state = hass.states.get(entity.entity_id)
        if state is not None and state.state == STATE_UNAVAILABLE:
            hass.states.async_remove(entity.entity_id)
        entities.async_update_entity_platform(
            entity.entity_id,
            target.domain,
            new_config_entry_id=target.entry_id,
            new_unique_id=unique_id,
        )
    identifiers = {(target.domain, target.entry_id)}
    for device in dr.async_entries_for_config_entry(devices, source.entry_id):
        try:
            devices.async_update_device(
                device.id,
                new_config_entry_id=target.entry_id,
                new_identifiers=identifiers,
            )
        except TypeError:
            # Home Assistant from before a device had a single config entry.
            devices.async_update_device(
                device.id,
                add_config_entry_id=target.entry_id,
                new_identifiers=identifiers,
            )
            devices.async_update_device(
                device.id, remove_config_entry_id=source.entry_id
            )


def _copy_tokens(hass: HomeAssistant, source: ConfigEntry, target: ConfigEntry) -> None:
    tokens = {key: source.data[key] for key in TOKEN_KEYS if key in source.data}
    hass.config_entries.async_update_entry(target, data={**target.data, **tokens})


async def async_complete(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """Finish a takeover when the new entry is set up for the first time.

    Returns the last history sync of the old integration, if it had one.
    """
    takeover = entry.data[CONF_TAKEOVER]
    old = hass.config_entries.async_get_entry(takeover[TAKEOVER_ENTRY_ID])
    if old is None:
        raise TakeoverError("the Trakt Scrobbler entry no longer exists")
    # After a restart in between, the old entry ran again and may have renewed
    # the tokens: it is still their owner.
    await _async_stop(hass, old)
    _copy_tokens(hass, old, entry)
    try:
        _move(hass, old, entry, old)
        if not old.disabled_by:
            await hass.config_entries.async_set_disabled_by(
                old.entry_id, ConfigEntryDisabler.USER
            )
    except Exception as err:
        _LOGGER.exception("Takeover of Trakt Scrobbler failed, moving back")
        _move(hass, entry, old, old)
        if old.disabled_by:
            await hass.config_entries.async_set_disabled_by(old.entry_id, None)
        else:
            await hass.config_entries.async_setup(old.entry_id)
        raise TakeoverError(str(err) or type(err).__name__) from err
    hass.config_entries.async_update_entry(
        entry,
        data={**entry.data, CONF_TAKEOVER: {**takeover, TAKEOVER_PENDING: False}},
    )
    saved = await Store[dict[str, Any]](hass, 1, OLD_SYNC_STORE).async_load()
    return (saved or {}).get("last_watched_at")


@callback
def can_undo(hass: HomeAssistant, entry: ConfigEntry) -> ConfigEntry | None:
    """Return the old entry a video entry can be given back to."""
    takeover = entry.data.get(CONF_TAKEOVER)
    if not takeover or takeover.get(TAKEOVER_PENDING):
        return None
    old = hass.config_entries.async_get_entry(takeover[TAKEOVER_ENTRY_ID])
    return old if old and old.disabled_by else None


async def async_undo(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give everything back to Trakt Scrobbler and remove the video entry."""
    old = can_undo(hass, entry)
    if old is None:
        raise TakeoverError("the Trakt Scrobbler entry no longer exists")
    loaded = entry.state is ConfigEntryState.LOADED
    last_sync = entry.runtime_data.last_sync if loaded else None
    await _async_stop(hass, entry)
    _copy_tokens(hass, entry, old)
    try:
        _move(hass, entry, old, old)
        if last_sync:
            await Store[dict[str, Any]](hass, 1, OLD_SYNC_STORE).async_save(
                {"last_watched_at": last_sync.isoformat()}
            )
        if not await hass.config_entries.async_set_disabled_by(old.entry_id, None):
            raise TakeoverError("Trakt Scrobbler did not start")
    except Exception as err:
        _LOGGER.exception("Giving back to Trakt Scrobbler failed, moving forward")
        if not old.disabled_by:
            await hass.config_entries.async_set_disabled_by(
                old.entry_id, ConfigEntryDisabler.USER
            )
        # The old entry may have renewed the tokens while it ran.
        _copy_tokens(hass, old, entry)
        _move(hass, old, entry, old)
        await hass.config_entries.async_setup(entry.entry_id)
        raise TakeoverError(str(err) or type(err).__name__) from err
    # Kept for the removal of the entry: nothing of it is left to clean.
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, CONF_TAKEOVER: None}
    )
    await hass.config_entries.async_remove(entry.entry_id)


@callback
def async_release(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Leave working tokens to the old entry when the new one is deleted."""
    takeover = entry.data.get(CONF_TAKEOVER) or {}
    old = hass.config_entries.async_get_entry(takeover.get(TAKEOVER_ENTRY_ID, ""))
    if old and old.disabled_by and not takeover.get(TAKEOVER_PENDING):
        _copy_tokens(hass, entry, old)
