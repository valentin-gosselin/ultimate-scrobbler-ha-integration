"""Config flow for the scrobblers.

An entry scrobbles music, or movies and shows. The steps of the second kind are
in video/flow.py.

A music entry holds the behaviour (players, conditions...) and, when there is one, the
Last.fm account, stored the way it always was. Every other destination is a
subentry, so accounts can be added or removed without touching the rest.

The provider filter belongs to each destination: a provider that scrobbles by
itself to one service has to be skipped there, and only there.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import pylast
import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryData,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.const import (
    CONF_API_KEY,
    CONF_ENTITY_ID,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_TOKEN,
    CONF_URL,
    CONF_USERNAME,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ALL_PLAYERS,
    CONF_KIND,
    KIND_VIDEO,
    CONF_API_SECRET,
    CONF_CHECK_ENTITY,
    CONF_PERSONAL_PLAYERS,
    CONF_PROVIDER_FILTER_LIST,
    CONF_PROVIDER_FILTER_MODE,
    CONF_SCROBBLE_PERCENTAGE,
    CONF_SESSION_KEY,
    CONF_TYPE,
    CONF_UPDATE_NOW_PLAYING,
    DOMAIN,
    LASTFM_API_ACCOUNT_URL,
    LASTFM_BUILTIN_API_KEY,
    LASTFM_BUILTIN_API_SECRET,
    LISTENBRAINZ_URL,
    PROVIDER_FILTER_MODES,
    PROVIDER_FILTER_OFF,
    SUBENTRY_DESTINATION,
    TYPE_LASTFM,
    TYPE_LIBREFM,
    TYPE_LISTENBRAINZ,
)
from .destinations import (
    LIBREFM_API_KEY,
    DestinationAuthError,
    DestinationError,
    async_find_listenbrainz,
)
from .scrobbler import mass_providers
from .video import flow as video_flow
from .video import takeover
from .video.trakt import TraktAuthError, TraktError, TraktNotFound

_LOGGER = logging.getLogger(__name__)

# Error code of Last.fm for a link that is too old.
TOKEN_EXPIRED = "15"

DEFAULT_NAME = "My Scrobbler"
PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _provider_field(hass: HomeAssistant, current: list[str]) -> Any:
    """Let the user pick Music Assistant providers, or type them."""
    # Only music providers can be the source of a track.
    options = {
        provider.instance_id: f"{provider.name} ({provider.domain})"
        for provider in mass_providers(hass)
        if getattr(provider.type, "value", provider.type) == "music"
    }
    if not options:
        return TextSelector(TextSelectorConfig(multiple=True))
    # Keep the saved providers that are offline for now.
    options = {value: value for value in current} | options
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=value, label=label)
                for value, label in options.items()
            ],
            mode=SelectSelectorMode.DROPDOWN,
            multiple=True,
            custom_value=True,
        )
    )


def _behaviour_schema(
    hass: HomeAssistant, current: Mapping[str, Any] | None = None
) -> dict[Any, Any]:
    """Build the fields shared by the setup and the options."""
    current = current or {}

    def required(key: str, default: Any) -> vol.Required:
        return vol.Required(key, default=current.get(key, default))

    def clearable(key: str) -> vol.Optional:
        # A default would come back whenever the user empties the field.
        return vol.Optional(key, description={"suggested_value": current.get(key, [])})

    return {
        required(CONF_SCROBBLE_PERCENTAGE, 50): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=100)
        ),
        required(CONF_UPDATE_NOW_PLAYING, True): bool,
        required(CONF_ALL_PLAYERS, False): bool,
        clearable(CONF_ENTITY_ID): EntitySelector(
            EntitySelectorConfig(
                filter=EntityFilterSelectorConfig(domain="media_player"),
                multiple=True,
            )
        ),
        clearable(CONF_CHECK_ENTITY): EntitySelector(
            EntitySelectorConfig(
                filter=EntityFilterSelectorConfig(
                    domain=["person", "input_boolean", "switch", "binary_sensor"]
                ),
                multiple=True,
            )
        ),
        clearable(CONF_PERSONAL_PLAYERS): EntitySelector(
            EntitySelectorConfig(
                filter=EntityFilterSelectorConfig(domain="media_player"),
                multiple=True,
            )
        ),
    }


def _filter_schema(
    hass: HomeAssistant, current: Mapping[str, Any] | None = None
) -> dict[Any, Any]:
    """Build the fields of the provider filter of a destination."""
    current = current or {}
    providers = current.get(CONF_PROVIDER_FILTER_LIST) or []
    return {
        vol.Required(
            CONF_PROVIDER_FILTER_MODE,
            default=current.get(CONF_PROVIDER_FILTER_MODE, PROVIDER_FILTER_OFF),
        ): SelectSelector(
            SelectSelectorConfig(
                options=PROVIDER_FILTER_MODES,
                mode=SelectSelectorMode.DROPDOWN,
                translation_key=CONF_PROVIDER_FILTER_MODE,
            )
        ),
        vol.Optional(
            CONF_PROVIDER_FILTER_LIST, description={"suggested_value": providers}
        ): _provider_field(hass, providers),
    }


def _behaviour(user_input: dict[str, Any]) -> dict[str, Any]:
    """Complete the submitted behaviour with the fields left empty."""
    return {
        CONF_ENTITY_ID: [],
        CONF_CHECK_ENTITY: [],
        CONF_PERSONAL_PLAYERS: [],
        **user_input,
    }


def _filter(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Return the submitted provider filter, complete."""
    return {
        CONF_PROVIDER_FILTER_MODE: user_input[CONF_PROVIDER_FILTER_MODE],
        CONF_PROVIDER_FILTER_LIST: user_input.get(CONF_PROVIDER_FILTER_LIST, []),
    }


class _AccountSteps:
    """Steps connecting an account, shared by both flows."""

    hass: HomeAssistant
    _auth: tuple[pylast.SessionKeyGenerator, str] | None = None

    def _account_connected(self, title: str, unique_id: str, data: dict[str, Any]):
        """Handle the account that was just connected."""
        raise NotImplementedError

    def _known_account(self) -> Mapping[str, Any]:
        """Return the account being changed, if any."""
        return {}

    async def async_step_connect(self, user_input: dict[str, Any] | None = None):
        """Connect Last.fm: the user authorizes us on their website."""
        errors: dict[str, str] = {}
        known = self._known_account()
        # A session belongs to the application that created it.
        api_key = known.get(CONF_API_KEY, LASTFM_BUILTIN_API_KEY)
        api_secret = known.get(CONF_API_SECRET, LASTFM_BUILTIN_API_SECRET)

        if user_input is not None and self._auth:
            generator, url = self._auth
            try:
                (
                    session_key,
                    username,
                ) = await self.hass.async_add_executor_job(
                    generator.get_web_auth_session_key_username, url
                )
            except pylast.WSError as err:
                _LOGGER.debug("Last.fm authorization failed: %s", err)
                errors["base"] = "auth_failed"
                if str(err.status) == TOKEN_EXPIRED:
                    # Offer a new link.
                    self._auth = None
            except pylast.PyLastError as err:
                _LOGGER.debug("Last.fm cannot be reached: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return await self._account_connected(
                    f"Last.fm ({username})",
                    f"{TYPE_LASTFM}:{username.lower()}",
                    {
                        CONF_TYPE: TYPE_LASTFM,
                        CONF_API_KEY: api_key,
                        CONF_API_SECRET: api_secret,
                        CONF_SESSION_KEY: session_key,
                    },
                )

        if self._auth is None:
            generator = pylast.SessionKeyGenerator(
                pylast.LastFMNetwork(api_key=api_key, api_secret=api_secret)
            )
            try:
                url = await self.hass.async_add_executor_job(generator.get_web_auth_url)
            except pylast.PyLastError as err:
                _LOGGER.warning("Last.fm cannot be reached: %s", err)
                return self.async_abort(reason="cannot_connect")
            self._auth = (generator, url)

        return self.async_show_form(
            step_id="connect",
            data_schema=vol.Schema({}),
            errors=errors,
            description_placeholders={"auth_url": self._auth[1]},
        )

    async def async_step_listenbrainz(self, user_input: dict[str, Any] | None = None):
        """Connect ListenBrainz, Koito, Maloja or any compatible server."""
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            try:
                url, username = await async_find_listenbrainz(
                    async_get_clientsession(self.hass), user_input[CONF_URL], token
                )
            except DestinationAuthError:
                errors["base"] = "invalid_token"
            except DestinationError as err:
                _LOGGER.debug("No ListenBrainz API: %s", err)
                errors["base"] = "cannot_connect"
            else:
                server = (
                    "ListenBrainz"
                    if url == LISTENBRAINZ_URL
                    else url.split("://", 1)[-1].split("/", 1)[0]
                )
                return await self._account_connected(
                    f"{server} ({username})" if username else server,
                    f"{TYPE_LISTENBRAINZ}:{url}:{username or ''}".lower(),
                    {CONF_TYPE: TYPE_LISTENBRAINZ, CONF_URL: url, CONF_TOKEN: token},
                )

        url = (user_input or self._known_account()).get(CONF_URL, LISTENBRAINZ_URL)
        return self.async_show_form(
            step_id="listenbrainz",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_URL, default=url): str,
                    vol.Required(CONF_TOKEN): PASSWORD,
                }
            ),
            errors=errors,
            description_placeholders={
                "token_url": "https://listenbrainz.org/settings/",
                "example_url": "http://192.168.1.10:4110",
            },
        )

    async def async_step_librefm(self, user_input: dict[str, Any] | None = None):
        """Connect Libre.fm. The password is used once and not stored."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            generator = pylast.SessionKeyGenerator(
                pylast.LibreFMNetwork(
                    api_key=LIBREFM_API_KEY, api_secret=LIBREFM_API_KEY
                )
            )
            try:
                session_key = await self.hass.async_add_executor_job(
                    generator.get_session_key,
                    username,
                    pylast.md5(user_input[CONF_PASSWORD]),
                )
            except pylast.WSError as err:
                _LOGGER.debug("Libre.fm refused the login: %s", err)
                errors["base"] = "invalid_auth"
            except pylast.PyLastError as err:
                _LOGGER.debug("Libre.fm cannot be reached: %s", err)
                errors["base"] = "cannot_connect"
            else:
                return await self._account_connected(
                    f"Libre.fm ({username})",
                    f"{TYPE_LIBREFM}:{username.lower()}",
                    {
                        CONF_TYPE: TYPE_LIBREFM,
                        CONF_API_KEY: LIBREFM_API_KEY,
                        CONF_API_SECRET: LIBREFM_API_KEY,
                        CONF_SESSION_KEY: session_key,
                    },
                )

        return self.async_show_form(
            step_id="librefm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_USERNAME): str,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
            errors=errors,
        )


class ScrobblerConfigFlow(
    _AccountSteps, video_flow.VideoSetupSteps, ConfigFlow, domain=DOMAIN
):
    """Create a scrobbler."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow state."""
        self._video_init()
        # Entry of Trakt Scrobbler offered by a discovery.
        self._takeover_id: str | None = None
        self._account: dict[str, Any] = {}
        # First destination, when it is not Last.fm.
        self._destination: ConfigSubentryData | None = None

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Allow any number of destinations for music."""
        if config_entry.data.get(CONF_KIND) == KIND_VIDEO:
            return {}
        return {SUBENTRY_DESTINATION: DestinationFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the flow changing the behaviour."""
        if config_entry.data.get(CONF_KIND) == KIND_VIDEO:
            return video_flow.VideoOptionsFlow()
        return ScrobblerOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose what to scrobble."""
        options = ["music", "video"]
        if takeover.candidates(self.hass):
            options.append("takeover")
        return self.async_show_menu(step_id="user", menu_options=options)

    async def async_step_video(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how to connect Trakt."""
        return self.async_show_menu(
            step_id="video", menu_options=["trakt", "trakt_own"]
        )

    async def async_step_integration_discovery(
        self, discovery_info: dict[str, Any]
    ) -> ConfigFlowResult:
        """Offer to take over an installation of Trakt Scrobbler."""
        self._takeover_id = discovery_info["entry_id"]
        await self.async_set_unique_id(f"takeover_{self._takeover_id}")
        self._abort_if_unique_id_configured()
        return await self.async_step_takeover()

    async def async_step_takeover(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Take over Trakt Scrobbler: account, settings, entities and history."""
        old = next(
            (
                entry
                for entry in takeover.candidates(self.hass)
                if self._takeover_id in (None, entry.entry_id)
            ),
            None,
        )
        if old is None:
            return self.async_abort(reason="nothing_to_take_over")
        placeholders = {"name": old.title}
        self.context["title_placeholders"] = placeholders
        if user_input is None:
            return self.async_show_form(
                step_id="takeover",
                data_schema=vol.Schema({}),
                description_placeholders=placeholders,
            )
        # Chosen from the menu while Home Assistant also shows it as discovered:
        # this flow goes on, and the other one is closed when the entry exists.
        await self.async_set_unique_id(
            f"takeover_{old.entry_id}", raise_on_progress=False
        )
        self._abort_if_unique_id_configured()
        try:
            data = await takeover.async_prepare(self.hass, old)
        except TraktAuthError:
            return self.async_abort(reason="takeover_auth")
        except (TraktError, TraktNotFound):
            return self.async_abort(reason="cannot_connect")
        except takeover.TakeoverError as err:
            return self.async_abort(
                reason="takeover_failed", description_placeholders={"error": str(err)}
            )
        return self.async_create_entry(title=old.title, data=data)

    async def async_step_music(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the first destination."""
        return self.async_show_menu(
            step_id="music",
            menu_options=["connect", "listenbrainz", "librefm", "advanced"],
        )

    async def async_step_advanced(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use the user's own Last.fm application."""
        if user_input is not None:
            self._account = user_input
            return await self.async_step_behaviour()
        return self.async_show_form(
            step_id="advanced",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_API_KEY): str,
                    vol.Required(CONF_API_SECRET): PASSWORD,
                    vol.Required(CONF_SESSION_KEY): PASSWORD,
                }
            ),
            description_placeholders={"api_account_url": LASTFM_API_ACCOUNT_URL},
        )

    async def async_step_behaviour(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the players and the filters, then create the entry."""
        if user_input is not None:
            chosen = _filter(user_input)
            data = {**self._account, **_behaviour(user_input), **chosen}
            subentries = []
            if self._destination:
                for key in chosen:
                    del data[key]
                self._destination["data"] = {**self._destination["data"], **chosen}
                subentries = [self._destination]
            return self.async_create_entry(
                title=user_input[CONF_NAME], data=data, subentries=subentries
            )
        return self.async_show_form(
            step_id="behaviour",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                    **_behaviour_schema(self.hass),
                    **_filter_schema(self.hass),
                }
            ),
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Connect the account again after it was refused."""
        if entry_data.get(CONF_KIND) == KIND_VIDEO:
            return await self.async_step_trakt_reauth()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Wait for the user: the link of Last.fm is only valid for an hour."""
        if user_input is not None:
            return await self.async_step_connect()
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=vol.Schema({})
        )

    def _known_account(self) -> Mapping[str, Any]:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry().data
        return {}

    async def _account_connected(
        self, title: str, unique_id: str, data: dict[str, Any]
    ) -> ConfigFlowResult:
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            # The update listener of the entry reloads it.
            self.hass.config_entries.async_update_entry(
                entry,
                data={**entry.data, CONF_SESSION_KEY: data[CONF_SESSION_KEY]},
            )
            return self.async_abort(reason="reauth_successful")
        if data[CONF_TYPE] == TYPE_LASTFM:
            self._account = {k: v for k, v in data.items() if k != CONF_TYPE}
        else:
            self._destination = ConfigSubentryData(
                data=data,
                subentry_type=SUBENTRY_DESTINATION,
                title=title,
                unique_id=unique_id,
            )
        return await self.async_step_behaviour()


class DestinationFlow(_AccountSteps, ConfigSubentryFlow):
    """Add a destination to a scrobbler, or change it."""

    _connected: tuple[str, str, dict[str, Any]] | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose the service."""
        return self.async_show_menu(
            step_id="user", menu_options=["connect", "listenbrainz", "librefm"]
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose what to change."""
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["filter", "reconnect"]
        )

    async def async_step_reconnect(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Connect the account again, or another one of the same service."""
        steps = {
            TYPE_LASTFM: self.async_step_connect,
            TYPE_LISTENBRAINZ: self.async_step_listenbrainz,
            TYPE_LIBREFM: self.async_step_librefm,
        }
        return await steps[self._known_account()[CONF_TYPE]]()

    def _known_account(self) -> Mapping[str, Any]:
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_subentry().data
        return {}

    async def _account_connected(
        self, title: str, unique_id: str, data: dict[str, Any]
    ) -> SubentryFlowResult:
        if self.source == SOURCE_RECONFIGURE:
            return self.async_update_and_abort(
                self._get_entry(),
                self._get_reconfigure_subentry(),
                title=title,
                unique_id=unique_id,
                data_updates=data,
            )
        self._connected = (title, unique_id, data)
        return await self.async_step_filter()

    async def async_step_filter(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose which Music Assistant providers this destination receives."""
        if user_input is not None:
            if self._connected is None:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    data_updates=_filter(user_input),
                )
            title, unique_id, data = self._connected
            return self.async_create_entry(
                title=title, data={**data, **_filter(user_input)}, unique_id=unique_id
            )
        return self.async_show_form(
            step_id="filter",
            data_schema=vol.Schema(_filter_schema(self.hass, self._known_account())),
        )


class ScrobblerOptionsFlow(OptionsFlow):
    """Change the behaviour of a scrobbler."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit everything but the accounts."""
        data = self.config_entry.data
        # Without a Last.fm account here, each destination has its own filter.
        with_filter = bool(data.get(CONF_SESSION_KEY))
        if user_input is not None:
            changes = _behaviour(user_input)
            if with_filter:
                changes |= _filter(user_input)
            # The behaviour lives in the data of the entry since version 1.
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                data={**data, **changes},
            )
            return self.async_create_entry(data=dict(self.config_entry.options))

        schema = _behaviour_schema(self.hass, data)
        if with_filter:
            schema |= _filter_schema(self.hass, data)
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
