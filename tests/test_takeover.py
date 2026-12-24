"""Taking over an installation of Trakt Scrobbler, and giving it back."""

import asyncio
import time
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import (
    ConfigEntryDisabler,
    ConfigEntryState,
    ConfigFlow,
)
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    mock_config_flow,
    mock_integration,
    mock_platform,
)

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_video import plex, trakt  # noqa: F401
from .video_helpers import PLAYER

OLD = "trakt_scrobbler"
OLD_ID = "01JOLDTRAKTSCROBBLERENTRY00"
SYNC_STORE = "trakt_scrobbler_last_history_sync"
# What Trakt Scrobbler 1.3.5 stores.
OLD_DATA = {
    "client_id": "old-app",
    "client_secret": "old-app-secret",
    "access_token": "access-1",
    "refresh_token": "refresh-1",
    "name": "Trakt Scrobbler",
    "scrobble_percentage": 80,
    "update_watching": True,
    "media_players": [PLAYER],
    "check_entity": [],
    "import_on_setup": True,
    "import_start_date": "2024-01-01T00:00:00",
}
OLD_OPTIONS = {
    "scrobble_percentage": 85,
    "update_watching": True,
    "media_players": [PLAYER, "media_player.bedroom"],
    "check_entity": ["person.me"],
    "enable_upcoming": False,
    "enable_next_to_watch": False,
    "enable_stats": True,
}
# Entity id -> key. One was renamed by the user.
ENTITIES = {
    "media_player.trakt_scrobbler": "scrobbler",
    "sensor.my_trakt_stats": "stats",
    "sensor.trakt_scrobbler_status": "status",
    "sensor.trakt_scrobbler_watchlist": "watchlist",
    "button.trakt_scrobbler_sync_plex_history": "sync_history",
}


def old_unique_id(key):
    return "trakt_scrobbler-Trakt Scrobbler" if key == "scrobbler" else f"{OLD_ID}_{key}"


@pytest.fixture
def old_integration(hass):
    """Stand in for the installed Trakt Scrobbler."""
    module = MockModule(
        OLD,
        async_setup_entry=AsyncMock(return_value=True),
        async_unload_entry=AsyncMock(return_value=True),
    )
    mock_integration(hass, module)
    mock_platform(hass, f"{OLD}.config_flow")
    with mock_config_flow(OLD, type("OldFlow", (ConfigFlow,), {"VERSION": 1})):
        yield module


async def old_installation(hass, hass_storage, loaded=True, **data):
    now = time.time()
    old = MockConfigEntry(
        domain=OLD,
        entry_id=OLD_ID,
        title="Trakt Scrobbler",
        data=OLD_DATA | {"created_at": now, "expires_in": 30 * 86400} | data,
        options=OLD_OPTIONS,
    )
    old.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=OLD_ID,
        identifiers={(OLD, OLD_ID)},
        name="Trakt Scrobbler",
        manufacturer="Trakt",
    )
    dr.async_get(hass).async_update_device(device.id, name_by_user="Télé")
    registry = er.async_get(hass)
    for entity_id, key in ENTITIES.items():
        domain, object_id = entity_id.split(".")
        registry.async_get_or_create(
            domain,
            OLD,
            old_unique_id(key),
            config_entry=old,
            device_id=device.id,
            suggested_object_id=object_id,
        )
    hass_storage[SYNC_STORE] = {
        "version": 1,
        "key": SYNC_STORE,
        "data": {"last_watched_at": "2026-12-20T20:00:00+00:00"},
    }
    if loaded:
        assert await hass.config_entries.async_setup(OLD_ID)
        await hass.async_block_till_done()
    return old


def owners(hass):
    """Return who owns each entity: (platform, entry, unique id)."""
    registry = er.async_get(hass)
    return {
        entity_id: (
            registry.async_get(entity_id).platform,
            registry.async_get(entity_id).config_entry_id,
            registry.async_get(entity_id).unique_id,
        )
        for entity_id in ENTITIES
    }


def assert_still_old(hass):
    assert owners(hass) == {
        entity_id: (OLD, OLD_ID, old_unique_id(key))
        for entity_id, key in ENTITIES.items()
    }
    (device,) = list(dr.async_get(hass).devices)
    assert device.identifiers == {(OLD, OLD_ID)}
    assert device.config_entry_id == OLD_ID


def assert_moved(hass, new):
    assert owners(hass) == {
        entity_id: (DOMAIN, new.entry_id, f"{new.entry_id}_{key}")
        for entity_id, key in ENTITIES.items()
    }
    (device,) = list(dr.async_get(hass).devices)
    assert device.identifiers == {(DOMAIN, new.entry_id)}
    assert device.config_entry_id == new.entry_id
    assert device.name_by_user == "Télé"
    registry = er.async_get(hass)
    assert all(not registry.async_get(entity_id).disabled for entity_id in ENTITIES)


async def take_over(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["menu_options"] == ["music", "video", "takeover"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "takeover"}
    )
    assert result["step_id"] == "takeover"
    assert result["description_placeholders"] == {"name": "Trakt Scrobbler"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_takeover(hass, hass_storage, trakt, old_integration):
    old = await old_installation(hass, hass_storage)
    result = await take_over(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    new = result["result"]

    assert new.state is ConfigEntryState.LOADED
    assert new.title == "Trakt Scrobbler"
    # Account and settings, the options winning over the first setup.
    assert new.data["kind"] == "video"
    assert new.data["client_id"] == "old-app"
    assert new.data["refresh_token"] == "refresh-1"
    assert new.data["scrobble_percentage"] == 85
    assert new.data["media_players"] == [PLAYER, "media_player.bedroom"]
    assert new.data["check_entity"] == ["person.me"]
    assert new.data["takeover"] == {"entry_id": OLD_ID, "pending": False}
    # Nothing is imported again, and no new behaviour is turned on.
    assert "import_on_setup" not in new.data
    assert "match_by_title" not in new.data
    assert new.runtime_data.last_sync.isoformat() == "2026-12-20T20:00:00+00:00"

    # Same entities, at the same place, now alive here.
    assert_moved(hass, new)
    assert hass.states.get("sensor.my_trakt_stats").state == "0"
    assert hass.states.get("media_player.trakt_scrobbler").state == "idle"
    assert hass.states.get("sensor.trakt_scrobbler_status").state == "ok"
    # The watchlist was turned off: its entity is kept, not recreated.
    assert hass.states.get("sensor.trakt_scrobbler_watchlist") is None
    assert not hass.states.async_entity_ids("sensor").count("sensor.trakt_scrobbler_stats")

    # The old entry is stopped and disabled, not deleted, with its data intact.
    assert old.state is ConfigEntryState.NOT_LOADED
    assert old.disabled_by is ConfigEntryDisabler.USER
    assert old.data["refresh_token"] == "refresh-1"
    assert old.options == OLD_OPTIONS
    # The account was checked once, with the old entry stopped.
    assert trakt.paths("GET").count("/users/settings") == 1
    assert trakt.refreshes == []

    # Automations calling the actions of Trakt Scrobbler keep working.
    await hass.services.async_call(
        OLD, "add_to_watchlist", {"media_type": "movie", "imdb": "tt1"}, blocking=True
    )
    assert trakt.posted("/sync/watchlist") == [{"movies": [{"ids": {"imdb": "tt1"}}]}]
    # Nothing left to take over.
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["menu_options"] == ["music", "video"]


async def test_takeover_is_offered_by_itself(hass, hass_storage, trakt, old_integration):
    await old_installation(hass, hass_storage)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == "integration_discovery"
    assert flow["step_id"] == "takeover"
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert_moved(hass, result["result"])


async def test_menu_while_it_is_also_discovered(
    hass, hass_storage, trakt, old_integration
):
    """The menu works while Home Assistant shows the same offer as discovered."""
    old = await old_installation(hass, hass_storage)
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert len(hass.config_entries.flow.async_progress_by_handler(DOMAIN)) == 1

    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "takeover"}
    )
    flow = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()

    assert flow["type"] is FlowResultType.CREATE_ENTRY
    assert old.disabled_by is ConfigEntryDisabler.USER
    # The discovered offer is gone.
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_nothing_offered_once_done_or_disabled(hass, hass_storage, trakt):
    old = await old_installation(hass, hass_storage, loaded=False)
    await hass.config_entries.async_set_disabled_by(OLD_ID, ConfigEntryDisabler.USER)
    assert old.disabled_by
    assert await async_setup_component(hass, DOMAIN, {})
    await hass.async_block_till_done()
    assert hass.config_entries.flow.async_progress_by_handler(DOMAIN) == []


async def test_tokens_renewed_on_the_way_are_not_lost(
    hass, hass_storage, trakt, old_integration
):
    old = await old_installation(hass, hass_storage, created_at=1, expires_in=10)
    result = await take_over(hass)
    new = result["result"]
    # Renewed once, by the old entry while it was still the owner, then handed on.
    assert len(trakt.refreshes) == 1
    assert old.data["refresh_token"] == "refresh-2"
    assert new.data["refresh_token"] == "refresh-2"
    assert new.data["access_token"] == "access-2"
    assert new.state is ConfigEntryState.LOADED


async def test_refused_account_changes_nothing(
    hass, hass_storage, trakt, old_integration
):
    old = await old_installation(hass, hass_storage)
    trakt.status = 401
    trakt.refresh_status = 401
    result = await take_over(hass)
    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "takeover_auth")
    assert old.state is ConfigEntryState.LOADED
    assert not old.disabled_by
    assert_still_old(hass)
    assert hass.config_entries.async_entries(DOMAIN) == []

    trakt.status = 503
    result = await take_over(hass)
    assert result["reason"] == "cannot_connect"
    assert old.state is ConfigEntryState.LOADED


async def test_failure_half_way_puts_everything_back(
    hass, hass_storage, trakt, old_integration
):
    old = await old_installation(hass, hass_storage)
    move = er.EntityRegistry.async_update_entity_platform
    calls = []

    def fail_at_the_third(self, entity_id, *args, **kwargs):
        calls.append(entity_id)
        if len(calls) == 3:
            raise ValueError("registry refused")
        return move(self, entity_id, *args, **kwargs)

    with patch.object(
        er.EntityRegistry, "async_update_entity_platform", fail_at_the_third
    ):
        result = await take_over(hass)
    new = result["result"]
    assert new.state is ConfigEntryState.SETUP_ERROR
    assert new.data["takeover"]["pending"] is True
    # As before, and running.
    assert_still_old(hass)
    assert old.state is ConfigEntryState.LOADED
    assert not old.disabled_by
    (issue,) = ir.async_get(hass).issues.values()
    assert issue.translation_key == "takeover_failed"
    assert "registry refused" in issue.translation_placeholders["error"]

    # Trying again works, and deleting instead would have left the old one.
    await hass.config_entries.async_reload(new.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert new.state is ConfigEntryState.LOADED
    assert_moved(hass, new)
    assert old.disabled_by is ConfigEntryDisabler.USER
    assert not ir.async_get(hass).issues


async def test_restart_before_the_move(hass, hass_storage, trakt, old_integration):
    """Home Assistant stopped right after the entry was created."""
    old = await old_installation(
        hass, hass_storage, access_token="access-9", refresh_token="refresh-9"
    )
    assert old.state is ConfigEntryState.LOADED
    new = MockConfigEntry(
        domain=DOMAIN,
        title="Trakt Scrobbler",
        data={
            **OLD_DATA,
            "kind": "video",
            "enable_upcoming": False,
            "enable_next_to_watch": False,
            "takeover": {"entry_id": OLD_ID, "pending": True},
        },
    )
    new.add_to_hass(hass)
    assert await hass.config_entries.async_setup(new.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # The old entry ran meanwhile and renewed the tokens: those are used.
    assert new.data["refresh_token"] == "refresh-9"
    assert old.state is ConfigEntryState.NOT_LOADED
    assert old.disabled_by is ConfigEntryDisabler.USER
    assert_moved(hass, new)


async def give_back(hass, new):
    result = await hass.config_entries.options.async_init(new.entry_id)
    assert "give_back" in result["menu_options"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "give_back"}
    )
    assert result["step_id"] == "give_back"
    result = await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done(wait_background_tasks=True)
    return result


async def test_give_back(hass, hass_storage, trakt, old_integration):
    old = await old_installation(hass, hass_storage)
    new = (await take_over(hass))["result"]
    # Time passes: the tokens are renewed here, the history goes on.
    hass.config_entries.async_update_entry(
        new, data={**new.data, "access_token": "access-5", "refresh_token": "refresh-5"}
    )
    new.runtime_data.last_sync = new.runtime_data.last_sync.replace(day=24)

    result = await give_back(hass, new)
    assert result["reason"] == "given_back"
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert old.state is ConfigEntryState.LOADED
    assert not old.disabled_by
    assert old.data["refresh_token"] == "refresh-5"
    assert old.data["access_token"] == "access-5"
    assert old.options == OLD_OPTIONS
    assert_still_old(hass)
    assert hass_storage[SYNC_STORE]["data"] == {
        "last_watched_at": "2026-12-24T20:00:00+00:00"
    }
    # The actions under its name are its own business again.
    assert not hass.services.async_services().get(OLD)


async def test_give_back_that_fails_changes_nothing(
    hass, hass_storage, trakt, old_integration
):
    old = await old_installation(hass, hass_storage)
    new = (await take_over(hass))["result"]
    old_integration.async_setup_entry.return_value = False

    result = await give_back(hass, new)
    assert result["reason"] == "give_back_failed"
    assert new.state is ConfigEntryState.LOADED
    assert old.disabled_by is ConfigEntryDisabler.USER
    assert_moved(hass, new)
    assert hass.services.has_service(OLD, "mark_watched")


async def test_deleting_the_new_entry_leaves_working_tokens(
    hass, hass_storage, trakt, old_integration
):
    old = await old_installation(hass, hass_storage)
    new = (await take_over(hass))["result"]
    hass.config_entries.async_update_entry(
        new, data={**new.data, "refresh_token": "refresh-5"}
    )
    await hass.config_entries.async_remove(new.entry_id)
    await hass.async_block_till_done()
    assert old.data["refresh_token"] == "refresh-5"
    assert old.disabled_by is ConfigEntryDisabler.USER


async def test_takeover_on_an_older_home_assistant(
    hass, hass_storage, trakt, old_integration
):
    """Older versions move devices in two calls, and refuse unavailable entities."""
    await old_installation(hass, hass_storage)
    update = dr.DeviceRegistry.async_update_device
    move = er.EntityRegistry.async_update_entity_platform
    for entity_id in ENTITIES:
        hass.states.async_set(entity_id, "unavailable", {"restored": True})

    def strict(self, entity_id, *args, **changes):
        state = hass.states.get(entity_id)
        if state is not None and state.state != "unknown":
            raise ValueError("Only entities that haven't been loaded can be migrated")
        return move(self, entity_id, *args, **changes)

    def older(self, device_id, **changes):
        if "new_config_entry_id" in changes:
            raise TypeError("unexpected keyword argument 'new_config_entry_id'")
        return update(self, device_id, **changes)

    with (
        patch.object(dr.DeviceRegistry, "async_update_device", older),
        patch.object(er.EntityRegistry, "async_update_entity_platform", strict),
    ):
        new = (await take_over(hass))["result"]
    assert new.state is ConfigEntryState.LOADED
    assert_moved(hass, new)


async def test_give_back_waits_for_a_token_being_renewed(
    hass, hass_storage, trakt, old_integration, aioclient_mock
):
    """The old entry must get the tokens Trakt is handing out, not the dead ones."""
    old = await old_installation(hass, hass_storage)
    new = (await take_over(hass))["result"]
    answered = asyncio.Event()
    usual = trakt._handle

    async def handle(method, url, data):
        if url.path == "/oauth/token":
            await answered.wait()
        return await usual(method, url, data)

    for mock in aioclient_mock._mocks:
        mock.side_effect = handle
    hass.config_entries.async_update_entry(
        new, data={**new.data, "created_at": time.time() - 40 * 86400}
    )
    asking = hass.async_create_task(new.runtime_data.client.get("/users/settings"))
    await asyncio.sleep(0.01)
    assert len(trakt.refreshes) == 0

    giving = hass.async_create_task(give_back(hass, new))
    await asyncio.sleep(0.05)
    assert old.disabled_by
    answered.set()
    assert (await giving)["reason"] == "given_back"
    await asking
    assert len(trakt.refreshes) == 1
    assert old.data["refresh_token"] == "refresh-2"
    assert old.state is ConfigEntryState.LOADED
