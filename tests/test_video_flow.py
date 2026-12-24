"""Setting up and changing a scrobbler for movies and shows."""

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_video import PLEX, plex, trakt  # noqa: F401
from .video_helpers import PLAYER, setup_video

PINS = "https://plex.tv/api/v2/pins"


async def reach_trakt_step(hass, choice="trakt"):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["menu_options"] == ["music", "video"]
    configure = hass.config_entries.flow.async_configure
    result = await configure(result["flow_id"], {"next_step_id": "video"})
    assert result["menu_options"] == ["trakt", "trakt_own"]
    return await configure(result["flow_id"], {"next_step_id": choice})


async def connect_trakt(hass, trakt):
    result = await reach_trakt_step(hass)
    assert result["description_placeholders"] == {
        "url": "https://trakt.tv/activate",
        "code": "ABCD1234",
    }
    configure = hass.config_entries.flow.async_configure
    # Submitted too early.
    result = await configure(result["flow_id"], {})
    assert result["errors"] == {"base": "not_authorized_yet"}
    trakt.authorized = True
    result = await configure(result["flow_id"], {})
    assert result["step_id"] == "video_behaviour"
    return await configure(
        result["flow_id"], {"name": "Films", "media_players": [PLAYER]}
    )


async def test_setup_without_plex(hass, trakt):
    result = await connect_trakt(hass, trakt)
    assert result["menu_options"] == ["plex_sign_in", "plex_manual", "plex_skip"]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "plex_skip"}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.title == "Films"
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["kind"] == "video"
    assert entry.data["access_token"] == "access-1"
    assert entry.data["refresh_token"] == "refresh-1"
    assert entry.data["expires_at"] > entry.data["created_at"]
    assert entry.data["media_players"] == [PLAYER]
    assert entry.data["excluded_players"] == entry.data["check_entity"] == []
    # New setups look titles up, upgraded ones do not until asked.
    assert entry.data["match_by_title"] is True
    assert entry.data["all_players"] is False
    assert entry.data["scrobble_percentage"] == 80
    assert hass.states.get("media_player.films").state == "idle"
    # No destinations to add: that is for music.
    assert not entry.supported_subentry_types


async def test_own_app_and_expired_code(hass, trakt):
    result = await reach_trakt_step(hass, "trakt_own")
    configure = hass.config_entries.flow.async_configure
    result = await configure(
        result["flow_id"], {"client_id": " mine ", "client_secret": "secret"}
    )
    assert result["step_id"] == "trakt"
    trakt.status = 410
    result = await configure(result["flow_id"], {})
    assert result["errors"] == {"base": "code_expired"}
    trakt.status, trakt.authorized = None, True
    result = await configure(result["flow_id"], {})
    result = await configure(result["flow_id"], {"name": "Films"})
    result = await configure(result["flow_id"], {"next_step_id": "plex_skip"})
    assert result["result"].data["client_id"] == "mine"


async def test_setup_with_plex_sign_in(hass, trakt, plex, aioclient_mock):
    aioclient_mock.post(PINS, json={"id": 7, "code": "pin-code"}, status=201)
    aioclient_mock.get(f"{PINS}/7", json={"authToken": None})
    result = await connect_trakt(hass, trakt)
    configure = hass.config_entries.flow.async_configure
    result = await configure(result["flow_id"], {"next_step_id": "plex_sign_in"})
    assert "code=pin-code" in result["description_placeholders"]["url"]
    result = await configure(result["flow_id"], {})
    assert result["errors"] == {"base": "plex_not_authorized_yet"}

    # The same link stays valid: the user may just have been slow.
    assert "code=pin-code" in result["description_placeholders"]["url"]
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{PINS}/7", json={"authToken": "plex-token"})
    result = await configure(result["flow_id"], {})
    assert result["step_id"] == "plex_server"
    options = result["data_schema"].schema["plex_server_url"].config["options"]
    # The address that answers comes first.
    assert [option["value"] for option in options] == ["http://192.168.1.2:32400"]

    result = await configure(
        result["flow_id"], {"plex_server_url": "http://192.168.1.2:32400"}
    )
    assert result["step_id"] == "plex_libraries"
    libraries = result["data_schema"].schema["plex_libraries"].config["options"]
    assert [item["label"] for item in libraries] == ["Films (movie)", "Séries (show)"]
    with patch(
        "custom_components.lastfm_scrobbler.video.scrobbler.history.async_import",
        return_value={"errors": 0, "newest": None},
    ) as imported:
        result = await configure(
            result["flow_id"],
            {
                "plex_libraries": ["2"],
                "auto_sync_history": True,
                "auto_sync_interval_hours": 6,
                "import_on_setup": True,
                "import_start_date": "2026-01-01 00:00:00",
            },
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    entry = result["result"]
    assert entry.data["plex_token"] == "plex-token"
    assert entry.data["plex_server_url"] == "http://192.168.1.2:32400"
    assert entry.data["plex_libraries"] == ["2"]
    assert entry.data["auto_sync_interval_hours"] == 6
    # The import ran once and will not run again at the next start.
    assert imported.call_count == 1
    assert imported.call_args.args[3].isoformat() == "2026-01-01T08:00:00+00:00"
    assert imported.call_args.args[4] is False
    assert "import_on_setup" not in entry.data
    assert "import_start_date" not in entry.data
    assert entry.state is ConfigEntryState.LOADED


async def test_plex_by_address_that_does_not_answer(hass, trakt, plex):
    result = await connect_trakt(hass, trakt)
    configure = hass.config_entries.flow.async_configure
    result = await configure(result["flow_id"], {"next_step_id": "plex_manual"})
    plex.error = OSError("no route")
    answers = {"plex_server_url": "192.168.1.2:32400", "plex_token": "t"}
    result = await configure(result["flow_id"], answers)
    assert result["errors"] == {"base": "plex_cannot_connect"}
    plex.error = None
    result = await configure(result["flow_id"], answers)
    assert result["step_id"] == "plex_libraries"
    result = await configure(
        result["flow_id"],
        {
            "auto_sync_history": False,
            "auto_sync_interval_hours": 6,
            "import_on_setup": False,
        },
    )
    assert result["result"].data["plex_server_url"] == "http://192.168.1.2:32400"
    assert result["result"].data["plex_libraries"] == []


async def test_reauth(hass, freezer, trakt):
    entry = await setup_video(hass, access_token="dead", refresh_token="dead")
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow = hass.config_entries.flow.async_progress_by_handler(DOMAIN)[0]
    assert flow["step_id"] == "trakt_reauth"
    configure = hass.config_entries.flow.async_configure
    result = await configure(flow["flow_id"], {})
    assert result["step_id"] == "trakt"
    trakt.authorized = True
    scrobbler = entry.runtime_data
    # Home Assistant warns when this helper meets an entry with an update listener.
    with patch.object(
        config_entries.ConfigFlow,
        "async_update_reload_and_abort",
        side_effect=AssertionError,
    ):
        result = await configure(flow["flow_id"], {})
        await hass.async_block_till_done(wait_background_tasks=True)
    assert result["reason"] == "trakt_reauth_successful"
    assert entry.runtime_data is not scrobbler
    assert entry.data["refresh_token"] == "refresh-1"
    assert entry.data["media_players"] == [PLAYER]
    assert entry.state is ConfigEntryState.LOADED


async def options(hass, entry, step):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "video"
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    ), result["menu_options"]


async def test_options(hass, trakt, plex):
    entry = await setup_video(hass, excluded_players=["media_player.kids"], **PLEX)
    configure = hass.config_entries.options.async_configure

    result, menu = await options(hass, entry, "behaviour")
    assert menu == [
        "behaviour",
        "sensors",
        "plex_sign_in",
        "plex_manual",
        "plex_change",
        "plex_remove",
    ]
    # Off for an entry that never had the option, and the lists can be emptied.
    defaults = {
        str(key): key.default()
            for key in result["data_schema"].schema
            if callable(key.default)
    }
    assert defaults["match_by_title"] is False
    await configure(
        result["flow_id"],
        {
            "all_players": True,
            "scrobble_percentage": 90,
            "update_watching": False,
            "match_by_title": True,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data["media_players"] == entry.data["excluded_players"] == []
    assert entry.data["all_players"] is True
    assert entry.data["scrobble_percentage"] == 90
    assert entry.runtime_data.tracker.percentage == 90

    result, _ = await options(hass, entry, "sensors")
    await configure(
        result["flow_id"],
        {
            "enable_upcoming": False,
            "enable_next_to_watch": False,
            "enable_watchlist": True,
            "enable_stats": False,
            "enable_recommendations": False,
            "upcoming_days": 14,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get("sensor.movies_and_shows_watchlist").state == "0"

    result, _ = await options(hass, entry, "plex_change")
    assert result["step_id"] == "plex_libraries"
    assert "import_on_setup" not in result["data_schema"].schema
    await configure(
        result["flow_id"],
        {
            "plex_libraries": ["1"],
            "auto_sync_history": False,
            "auto_sync_interval_hours": 12,
        },
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data["plex_libraries"] == ["1"]
    assert entry.data["plex_token"] == "plex-token"

    _, menu = await options(hass, entry, "plex_remove")
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "plex_server_url" not in entry.data
    assert "plex_token" not in entry.data
    assert entry.runtime_data.plex is None
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize("kind", ["music", "video"])
async def test_each_kind_keeps_its_own_options(hass, trakt, kind):
    from .test_integration import setup  # noqa: PLC0415

    with patch("pylast.LastFMNetwork.scrobble"):
        entry = await (setup(hass) if kind == "music" else setup_video(hass))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == ("init" if kind == "music" else "video")
    assert bool(entry.supported_subentry_types) is (kind == "music")
