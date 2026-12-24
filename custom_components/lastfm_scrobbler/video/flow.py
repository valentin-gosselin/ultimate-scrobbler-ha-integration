"""Steps of the config and options flows for movies and shows."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntry, OptionsFlow
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    DateTimeSelector,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from ..const import CONF_KIND, KIND_VIDEO
from . import plex, trakt
from .const import (
    CONF_ALL_PLAYERS,
    CONF_AUTO_SYNC_HISTORY,
    CONF_AUTO_SYNC_INTERVAL_HOURS,
    CONF_CHECK_ENTITY,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_EXCLUDED_PLAYERS,
    CONF_IMPORT_ON_SETUP,
    CONF_IMPORT_START_DATE,
    CONF_MATCH_BY_TITLE,
    CONF_MEDIA_PLAYERS,
    CONF_PLEX_CLIENT_ID,
    CONF_PLEX_LIBRARIES,
    CONF_PLEX_SERVER_URL,
    CONF_PLEX_TOKEN,
    CONF_SCROBBLE_PERCENTAGE,
    CONF_UPCOMING_DAYS,
    CONF_UPDATE_WATCHING,
    DEFAULT_NAME,
    DEFAULT_PERCENTAGE,
    DEFAULT_SYNC_HOURS,
    DEFAULT_UPCOMING_DAYS,
    GROUPS,
    TRAKT_ACTIVATE_URL,
    TRAKT_APPS_URL,
    TRAKT_CLIENT_ID,
    TRAKT_CLIENT_SECRET,
    group_option,
)

_LOGGER = logging.getLogger(__name__)

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
PLAYERS = EntitySelector(
    EntitySelectorConfig(
        filter=EntityFilterSelectorConfig(domain="media_player"), multiple=True
    )
)
# How long a Plex PIN is trusted to be still valid.
PIN_SECONDS = 600
PLEX_KEYS = (
    CONF_PLEX_SERVER_URL,
    CONF_PLEX_TOKEN,
    CONF_PLEX_CLIENT_ID,
    CONF_PLEX_LIBRARIES,
    CONF_AUTO_SYNC_HISTORY,
    CONF_AUTO_SYNC_INTERVAL_HOURS,
)


def _slider(low: int, high: int, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=low,
            max=high,
            step=1,
            unit_of_measurement=unit,
            mode=NumberSelectorMode.SLIDER,
        )
    )


def _behaviour_schema(current: Mapping[str, Any], new: bool) -> dict[Any, Any]:
    def clearable(key: str) -> vol.Optional:
        return vol.Optional(key, description={"suggested_value": current.get(key, [])})

    return {
        clearable(CONF_MEDIA_PLAYERS): PLAYERS,
        vol.Required(
            CONF_ALL_PLAYERS, default=current.get(CONF_ALL_PLAYERS, False)
        ): bool,
        clearable(CONF_EXCLUDED_PLAYERS): PLAYERS,
        vol.Required(
            CONF_SCROBBLE_PERCENTAGE,
            default=current.get(CONF_SCROBBLE_PERCENTAGE, DEFAULT_PERCENTAGE),
        ): vol.All(_slider(50, 100, "%"), vol.Coerce(int)),
        vol.Required(
            CONF_UPDATE_WATCHING, default=current.get(CONF_UPDATE_WATCHING, True)
        ): bool,
        # On for a new setup, off for people who had it working without.
        vol.Required(
            CONF_MATCH_BY_TITLE, default=current.get(CONF_MATCH_BY_TITLE, new)
        ): bool,
        clearable(CONF_CHECK_ENTITY): EntitySelector(
            EntitySelectorConfig(
                filter=EntityFilterSelectorConfig(
                    domain=["person", "input_boolean", "switch", "binary_sensor"]
                ),
                multiple=True,
            )
        ),
    }


def _behaviour(user_input: dict[str, Any]) -> dict[str, Any]:
    """Complete the submitted behaviour with the fields left empty."""
    return {
        CONF_MEDIA_PLAYERS: [],
        CONF_EXCLUDED_PLAYERS: [],
        CONF_CHECK_ENTITY: [],
        **user_input,
    }


class TraktSteps:
    """Connect a Trakt account with a code typed on its website."""

    hass: HomeAssistant
    _app: tuple[str, str] = (TRAKT_CLIENT_ID, TRAKT_CLIENT_SECRET)
    _device: dict[str, Any] | None = None

    async def _trakt_connected(self, account: dict[str, Any]) -> Any:
        """Handle the account that was just connected."""
        raise NotImplementedError

    async def async_step_trakt_own(self, user_input: dict[str, Any] | None = None):
        """Use the user's own Trakt application."""
        if user_input is not None:
            self._app = (
                user_input[CONF_CLIENT_ID].strip(),
                user_input[CONF_CLIENT_SECRET].strip(),
            )
            return await self.async_step_trakt()
        return self.async_show_form(
            step_id="trakt_own",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CLIENT_ID): str,
                    vol.Required(CONF_CLIENT_SECRET): PASSWORD,
                }
            ),
            description_placeholders={"apps_url": TRAKT_APPS_URL},
        )

    async def async_step_trakt(self, user_input: dict[str, Any] | None = None):
        """Show the code, then check that it was accepted."""
        errors: dict[str, str] = {}
        session = async_get_clientsession(self.hass)
        client_id, client_secret = self._app
        if user_input is not None and self._device:
            try:
                token = await trakt.async_device_token(
                    session, client_id, client_secret, self._device["device_code"]
                )
            except trakt.TraktError as err:
                # Expired, refused or already used: start again with a new one.
                _LOGGER.debug("Trakt code no longer valid: %s", err)
                self._device = None
                errors["base"] = "code_expired"
            else:
                if token:
                    return await self._trakt_connected(
                        {
                            CONF_CLIENT_ID: client_id,
                            CONF_CLIENT_SECRET: client_secret,
                            **trakt.token_fields(token, {}),
                        }
                    )
                errors["base"] = "not_authorized_yet"

        if self._device is None:
            try:
                self._device = await trakt.async_device_code(session, client_id)
            except (trakt.TraktError, trakt.TraktNotFound) as err:
                _LOGGER.warning("Trakt gave no code: %s", err)
                return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="trakt",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={
                "url": self._device.get("verification_url") or TRAKT_ACTIVATE_URL,
                "code": self._device["user_code"],
            },
        )


class PlexSteps:
    """Connect a Plex server and choose its libraries."""

    hass: HomeAssistant
    _plex: dict[str, Any]
    _pin: tuple[int, str] | None = None
    _pin_made = 0.0
    _servers: list[dict[str, Any]]
    _libraries: dict[str, str]

    def _plex_current(self) -> Mapping[str, Any]:
        """Return the Plex settings being changed, if any."""
        return {}

    def _plex_extra_schema(self) -> dict[Any, Any]:
        """Return the fields added to the last step."""
        return {}

    async def _plex_finished(self, user_input: dict[str, Any]) -> Any:
        """Handle the Plex settings, complete in self._plex."""
        raise NotImplementedError

    async def async_step_plex_sign_in(self, user_input: dict[str, Any] | None = None):
        """Sign in on plex.tv: the user accepts a PIN there."""
        errors: dict[str, str] = {}
        session = async_get_clientsession(self.hass)
        client_id = self._plex.setdefault(
            CONF_PLEX_CLIENT_ID,
            self._plex_current().get(CONF_PLEX_CLIENT_ID) or uuid.uuid4().hex,
        )
        if user_input is not None and self._pin:
            token = await plex.async_check_pin(session, self._pin[0], client_id)
            if token:
                self._plex[CONF_PLEX_TOKEN] = token
                return await self.async_step_plex_server()
            errors["base"] = "plex_not_authorized_yet"
            if time.monotonic() - self._pin_made > PIN_SECONDS:
                # Too old to be accepted: offer a new link.
                self._pin = None
        if self._pin is None:
            self._pin = await plex.async_create_pin(session, client_id)
            self._pin_made = time.monotonic()
            if self._pin is None:
                return self.async_abort(reason="cannot_connect")
        return self.async_show_form(
            step_id="plex_sign_in",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"url": self._pin[1]},
        )

    async def async_step_plex_server(self, user_input: dict[str, Any] | None = None):
        """Choose the server, among those of the account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            return await self._plex_use(
                user_input[CONF_PLEX_SERVER_URL], "plex_server", user_input
            )
        try:
            await plex.async_ensure_plexapi(self.hass)
            self._servers = await self.hass.async_add_executor_job(
                plex.discover_servers, self._plex[CONF_PLEX_TOKEN]
            )
        except Exception as err:  # noqa: BLE001 - plexapi raises many kinds
            _LOGGER.warning("Plex servers not listed: %s", err)
            self._servers = []
            errors["base"] = "plex_cannot_connect"
        return self._plex_server_form(errors, {})

    def _plex_server_form(self, errors: dict[str, str], user_input: dict[str, Any]):
        default = user_input.get(CONF_PLEX_SERVER_URL) or (
            self._servers[0]["url"] if self._servers else vol.UNDEFINED
        )
        return self.async_show_form(
            step_id="plex_server",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PLEX_SERVER_URL, default=default): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(
                                    value=server["url"],
                                    label=f"{server['name']} ({server['url']})",
                                )
                                for server in self._servers
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            # Any other address can be typed.
                            custom_value=True,
                        )
                    )
                }
            ),
            errors=errors,
        )

    async def async_step_plex_manual(self, user_input: dict[str, Any] | None = None):
        """Give the address and the token of the server."""
        if user_input is not None:
            self._plex[CONF_PLEX_TOKEN] = user_input[CONF_PLEX_TOKEN].strip()
            return await self._plex_use(
                user_input[CONF_PLEX_SERVER_URL], "plex_manual", user_input
            )
        return self._plex_manual_form({}, self._plex_current())

    def _plex_manual_form(self, errors: dict[str, str], current: Mapping[str, Any]):
        return self.async_show_form(
            step_id="plex_manual",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_PLEX_SERVER_URL,
                        default=current.get(CONF_PLEX_SERVER_URL, vol.UNDEFINED),
                    ): str,
                    vol.Required(CONF_PLEX_TOKEN): PASSWORD,
                }
            ),
            errors=errors,
            description_placeholders={"example_url": "http://192.168.1.10:32400"},
        )

    async def _plex_use(self, url: str, step: str, user_input: dict[str, Any]):
        """Read the libraries of the chosen server, which proves it answers."""
        try:
            await plex.async_ensure_plexapi(self.hass)
            self._libraries = await self.hass.async_add_executor_job(
                plex.list_libraries, url, self._plex[CONF_PLEX_TOKEN]
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("Plex server %s not usable: %s", url, err)
            errors = {"base": "plex_cannot_connect"}
            if step == "plex_manual":
                return self._plex_manual_form(errors, user_input)
            return self._plex_server_form(errors, user_input)
        self._plex[CONF_PLEX_SERVER_URL] = plex.clean_url(url)
        return await self.async_step_plex_libraries()

    async def async_step_plex_libraries(
        self, user_input: dict[str, Any] | None = None
    ):
        """Choose the libraries and whether the history is sent by itself."""
        current = self._plex_current()
        if user_input is not None:
            self._plex |= {
                CONF_PLEX_LIBRARIES: user_input.get(CONF_PLEX_LIBRARIES, []),
                CONF_AUTO_SYNC_HISTORY: user_input[CONF_AUTO_SYNC_HISTORY],
                CONF_AUTO_SYNC_INTERVAL_HOURS: user_input[
                    CONF_AUTO_SYNC_INTERVAL_HOURS
                ],
            }
            return await self._plex_finished(user_input)
        known = [
            key
            for key in current.get(CONF_PLEX_LIBRARIES) or []
            if key in self._libraries
        ]
        return self.async_show_form(
            step_id="plex_libraries",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_PLEX_LIBRARIES, description={"suggested_value": known}
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[
                                SelectOptionDict(value=key, label=label)
                                for key, label in self._libraries.items()
                            ],
                            mode=SelectSelectorMode.DROPDOWN,
                            multiple=True,
                        )
                    ),
                    vol.Required(
                        CONF_AUTO_SYNC_HISTORY,
                        default=current.get(CONF_AUTO_SYNC_HISTORY, True),
                    ): bool,
                    vol.Required(
                        CONF_AUTO_SYNC_INTERVAL_HOURS,
                        default=current.get(
                            CONF_AUTO_SYNC_INTERVAL_HOURS, DEFAULT_SYNC_HOURS
                        ),
                    ): vol.All(_slider(1, 24, "h"), vol.Coerce(int)),
                    **self._plex_extra_schema(),
                }
            ),
        )


class VideoSetupSteps(TraktSteps, PlexSteps):
    """Steps creating a video entry, used by the config flow."""

    source: str | None

    def _video_init(self) -> None:
        self._video: dict[str, Any] = {CONF_KIND: KIND_VIDEO}
        self._video_name = DEFAULT_NAME
        self._plex = {}

    async def _trakt_connected(self, account: dict[str, Any]):
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **account}
            )
            # Tokens alone do not reload the entry: do it, it was failing. Not
            # with async_update_reload_and_abort, which is not meant for
            # entries that listen to their own updates.
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
            return self.async_abort(reason="trakt_reauth_successful")
        self._video |= account
        return await self.async_step_video_behaviour()

    async def async_step_trakt_reauth(self, user_input: dict[str, Any] | None = None):
        """Wait for the user: a code of Trakt is only valid for ten minutes."""
        if user_input is not None:
            data = self._get_reauth_entry().data
            self._app = (data[CONF_CLIENT_ID], data[CONF_CLIENT_SECRET])
            return await self.async_step_trakt()
        return self.async_show_form(step_id="trakt_reauth", data_schema=vol.Schema({}))

    async def async_step_video_behaviour(
        self, user_input: dict[str, Any] | None = None
    ):
        """Choose the players, then offer Plex."""
        if user_input is not None:
            self._video_name = user_input.pop(CONF_NAME)
            self._video |= _behaviour(user_input)
            return await self.async_step_plex()
        return self.async_show_form(
            step_id="video_behaviour",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                    **_behaviour_schema({}, new=True),
                }
            ),
        )

    async def async_step_plex(self, user_input: dict[str, Any] | None = None):
        """Offer to connect a Plex server."""
        return self.async_show_menu(
            step_id="plex", menu_options=["plex_sign_in", "plex_manual", "plex_skip"]
        )

    async def async_step_plex_skip(self, user_input: dict[str, Any] | None = None):
        """Do without Plex."""
        return self.async_create_entry(title=self._video_name, data=self._video)

    def _plex_extra_schema(self) -> dict[Any, Any]:
        return {
            vol.Required(CONF_IMPORT_ON_SETUP, default=False): bool,
            vol.Optional(CONF_IMPORT_START_DATE): DateTimeSelector(),
        }

    async def _plex_finished(self, user_input: dict[str, Any]):
        data = {**self._video, **self._plex}
        if user_input[CONF_IMPORT_ON_SETUP]:
            data[CONF_IMPORT_ON_SETUP] = True
            if user_input.get(CONF_IMPORT_START_DATE):
                data[CONF_IMPORT_START_DATE] = user_input[CONF_IMPORT_START_DATE]
        return self.async_create_entry(title=self._video_name, data=data)


class VideoOptionsFlow(PlexSteps, OptionsFlow):
    """Change a video entry. Its settings live in the data of the entry."""

    def __init__(self) -> None:
        """Start with no Plex change."""
        self._plex = {}

    @property
    def _data(self) -> Mapping[str, Any]:
        return self.config_entry.data

    def _save(self, changes: Mapping[str, Any], *removed: str):
        data = {
            key: value
            for key, value in {**self._data, **changes}.items()
            if key not in removed
        }
        # The update listener of the entry reloads it.
        self.hass.config_entries.async_update_entry(self.config_entry, data=data)
        return self.async_create_entry(data=dict(self.config_entry.options))

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        """Start with the menu."""
        return await self.async_step_video()

    async def async_step_video(self, user_input: dict[str, Any] | None = None):
        """Choose what to change."""
        from .takeover import can_undo  # noqa: PLC0415

        options = ["behaviour", "sensors", "plex_sign_in", "plex_manual"]
        if self._data.get(CONF_PLEX_SERVER_URL):
            options += ["plex_change", "plex_remove"]
        if can_undo(self.hass, self.config_entry):
            options.append("give_back")
        return self.async_show_menu(step_id="video", menu_options=options)

    async def async_step_behaviour(self, user_input: dict[str, Any] | None = None):
        """Change the players and the rules."""
        if user_input is not None:
            return self._save(_behaviour(user_input))
        return self.async_show_form(
            step_id="behaviour",
            data_schema=vol.Schema(_behaviour_schema(self._data, new=False)),
        )

    async def async_step_sensors(self, user_input: dict[str, Any] | None = None):
        """Choose which data is read from Trakt."""
        if user_input is not None:
            return self._save(user_input)
        return self.async_show_form(
            step_id="sensors",
            data_schema=vol.Schema(
                {
                    **{
                        vol.Required(
                            group_option(group),
                            default=self._data.get(group_option(group), default),
                        ): bool
                        for group, default in GROUPS.items()
                    },
                    vol.Required(
                        CONF_UPCOMING_DAYS,
                        default=self._data.get(
                            CONF_UPCOMING_DAYS, DEFAULT_UPCOMING_DAYS
                        ),
                    ): vol.All(_slider(1, 60, "d"), vol.Coerce(int)),
                }
            ),
        )

    def _plex_current(self) -> Mapping[str, Any]:
        return self._data

    async def async_step_plex_change(self, user_input: dict[str, Any] | None = None):
        """Change the libraries and the automatic sync of the current server."""
        self._plex[CONF_PLEX_TOKEN] = self._data[CONF_PLEX_TOKEN]
        return await self._plex_use(
            self._data[CONF_PLEX_SERVER_URL], "plex_manual", self._data
        )

    async def async_step_plex_remove(self, user_input: dict[str, Any] | None = None):
        """Forget the Plex server."""
        return self._save({}, *PLEX_KEYS)

    async def _plex_finished(self, user_input: dict[str, Any]):
        return self._save(self._plex)

    async def async_step_give_back(self, user_input: dict[str, Any] | None = None):
        """Give everything back to Trakt Scrobbler, after a confirmation."""
        from .takeover import TakeoverError, async_undo  # noqa: PLC0415

        if user_input is not None:
            try:
                await async_undo(self.hass, self.config_entry)
            except TakeoverError as err:
                return self.async_abort(
                    reason="give_back_failed",
                    description_placeholders={"error": str(err)},
                )
            return self.async_abort(reason="given_back")
        return self.async_show_form(step_id="give_back", data_schema=vol.Schema({}))


def options_flow(entry: ConfigEntry) -> OptionsFlow:
    """Return the options flow of a video entry."""
    return VideoOptionsFlow()
