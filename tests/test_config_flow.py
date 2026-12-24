"""Tests for the setup, the destinations and the options."""

from unittest.mock import patch

import pylast
import pytest
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.lastfm_scrobbler.const import DOMAIN

from .test_integration import V1_DATA

SERVER = "http://koito.test:4110"
API = f"{SERVER}/apis/listenbrainz"
BEHAVIOUR = {
    "name": "Music",
    "scrobble_percentage": 50,
    "update_now_playing": True,
    "all_players": True,
    "provider_filter_mode": "off",
}
GENERATOR = "pylast.SessionKeyGenerator"


@pytest.fixture(autouse=True)
def no_setup():
    with patch(
        "custom_components.lastfm_scrobbler.async_setup_entry", return_value=True
    ):
        yield


@pytest.fixture
def lastfm_auth():
    with (
        patch(f"{GENERATOR}.get_web_auth_url", return_value="https://last.fm/auth"),
        patch(
            f"{GENERATOR}.get_web_auth_session_key_username",
            return_value=("new-session", "Bob"),
        ) as session,
    ):
        yield session


async def start(hass, choice):
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert flow["type"] is FlowResultType.MENU
    # Version 2.0.0 first asks what to scrobble.
    for step in ("music", choice):
        flow = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {"next_step_id": step}
        )
    return flow


async def submit(hass, flow, data):
    return await hass.config_entries.flow.async_configure(flow["flow_id"], data)


async def test_lastfm_is_stored_like_before(hass, lastfm_auth):
    flow = await start(hass, "connect")
    assert flow["description_placeholders"] == {"auth_url": "https://last.fm/auth"}

    lastfm_auth.side_effect = pylast.WSError(None, "14", "not authorized")
    flow = await submit(hass, flow, {})
    assert flow["errors"] == {"base": "auth_failed"}

    lastfm_auth.side_effect = None
    flow = await submit(hass, flow, {})
    done = await submit(hass, flow, BEHAVIOUR)
    assert done["type"] is FlowResultType.CREATE_ENTRY
    assert set(done["data"]) == {*V1_DATA, "personal_players"}
    assert done["data"]["session_key"] == "new-session"


async def test_start_with_a_self_hosted_server(hass, aioclient_mock):
    aioclient_mock.get(f"{SERVER}/1/validate-token", text="<html>")
    aioclient_mock.get(f"{API}/1/validate-token", status=401, json={"error": "no"})
    flow = await start(hass, "listenbrainz")
    account = {"url": SERVER, "token": "t"}
    flow = await submit(hass, flow, account)
    assert flow["errors"] == {"base": "invalid_token"}

    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{SERVER}/1/validate-token", text="<html>")
    aioclient_mock.get(
        f"{API}/1/validate-token", json={"valid": True, "user_name": "bob"}
    )
    flow = await submit(hass, flow, account)
    done = await submit(hass, flow, BEHAVIOUR)
    assert "session_key" not in done["data"]
    (subentry,) = done["result"].subentries.values()
    assert subentry.title == "koito.test:4110 (bob)"
    assert subentry.data == {
        "type": "listenbrainz",
        "url": API,
        "token": "t",
        "provider_filter_mode": "off",
        "provider_filter_list": [],
    }
    assert "provider_filter_mode" not in done["data"]


async def test_add_then_reconfigure_a_destination(hass):
    entry = MockConfigEntry(domain=DOMAIN, data=V1_DATA)
    entry.add_to_hass(hass)
    subentries = hass.config_entries.subentries
    handler = (entry.entry_id, "destination")
    login = {"username": "Bob", "password": "pw"}

    async def connect(flow, session):
        with patch(f"{GENERATOR}.get_session_key", return_value=session):
            return await subentries.async_configure(flow["flow_id"], login)

    async def add():
        flow = await subentries.async_init(handler, context={"source": "user"})
        return await subentries.async_configure(
            flow["flow_id"], {"next_step_id": "librefm"}
        )

    async def choose_filter(flow, mode):
        return await subentries.async_configure(
            flow["flow_id"],
            {"provider_filter_mode": mode, "provider_filter_list": ["tidal"]},
        )

    async def reconfigure(choice):
        flow = await subentries.async_init(
            handler,
            context={"source": "reconfigure", "subentry_id": subentry.subentry_id},
        )
        return await subentries.async_configure(
            flow["flow_id"], {"next_step_id": choice}
        )

    await choose_filter(await connect(await add(), "one"), "blocklist")
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Libre.fm (Bob)"
    assert "password" not in subentry.data

    again = await choose_filter(await connect(await add(), "two"), "off")
    assert again["reason"] == "already_configured"

    done = await connect(await reconfigure("reconnect"), "three")
    assert done["reason"] == "reconfigure_successful"
    (subentry,) = entry.subentries.values()
    assert subentry.data["session_key"] == "three"
    assert subentry.data["provider_filter_mode"] == "blocklist"

    await choose_filter(await reconfigure("filter"), "allowlist")
    (subentry,) = entry.subentries.values()
    assert subentry.data["session_key"] == "three"
    assert subentry.data["provider_filter_mode"] == "allowlist"


async def test_reauth_keeps_the_application_and_the_options(hass, lastfm_auth):
    entry = MockConfigEntry(domain=DOMAIN, data=V1_DATA)
    entry.add_to_hass(hass)
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == "reauth_confirm"
    flow = await submit(hass, flow, {})
    done = await submit(hass, flow, {})
    assert done["reason"] == "reauth_successful"
    assert entry.data == V1_DATA | {"session_key": "new-session"}


async def test_options_can_be_emptied(hass):
    entry = MockConfigEntry(
        domain=DOMAIN, data=V1_DATA | {"check_entity": ["person.bob"]}
    )
    entry.add_to_hass(hass)
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    options = {k: v for k, v in BEHAVIOUR.items() if k != "name"}
    await hass.config_entries.options.async_configure(flow["flow_id"], options)
    assert entry.data == V1_DATA | {"personal_players": []}
