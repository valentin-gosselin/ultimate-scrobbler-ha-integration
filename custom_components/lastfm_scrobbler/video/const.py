"""Constants of the video side. The keys are those `trakt_scrobbler` stored."""

from homeassistant.const import Platform

PLATFORMS = [Platform.MEDIA_PLAYER, Platform.SENSOR, Platform.BUTTON]

CONF_CLIENT_ID = "client_id"
CONF_CLIENT_SECRET = "client_secret"
CONF_ACCESS_TOKEN = "access_token"
CONF_REFRESH_TOKEN = "refresh_token"
CONF_CREATED_AT = "created_at"
CONF_EXPIRES_IN = "expires_in"
CONF_EXPIRES_AT = "expires_at"
TOKEN_KEYS = (
    CONF_ACCESS_TOKEN,
    CONF_REFRESH_TOKEN,
    CONF_CREATED_AT,
    CONF_EXPIRES_IN,
    CONF_EXPIRES_AT,
)

CONF_MEDIA_PLAYERS = "media_players"
CONF_ALL_PLAYERS = "all_players"
CONF_EXCLUDED_PLAYERS = "excluded_players"
CONF_CHECK_ENTITY = "check_entity"
CONF_SCROBBLE_PERCENTAGE = "scrobble_percentage"
CONF_UPDATE_WATCHING = "update_watching"
# Look up on Trakt what players other than media servers show by its title.
CONF_MATCH_BY_TITLE = "match_by_title"

CONF_PLEX_SERVER_URL = "plex_server_url"
CONF_PLEX_TOKEN = "plex_token"
CONF_PLEX_CLIENT_ID = "plex_client_id"
# Keys of the Plex libraries to use. Empty means all of them.
CONF_PLEX_LIBRARIES = "plex_libraries"
CONF_AUTO_SYNC_HISTORY = "auto_sync_history"
CONF_AUTO_SYNC_INTERVAL_HOURS = "auto_sync_interval_hours"
# Asked during the setup, done once, then removed from the entry.
CONF_IMPORT_ON_SETUP = "import_on_setup"
CONF_IMPORT_START_DATE = "import_start_date"

CONF_UPCOMING_DAYS = "upcoming_days"
GROUP_UPCOMING = "upcoming"
GROUP_NEXT = "next_to_watch"
GROUP_WATCHLIST = "watchlist"
GROUP_STATS = "stats"
GROUP_RECOMMENDATIONS = "recommendations"
# Sensor groups, and whether they are created when the option was never set.
GROUPS = {
    GROUP_UPCOMING: True,
    GROUP_NEXT: True,
    GROUP_WATCHLIST: False,
    GROUP_STATS: False,
    GROUP_RECOMMENDATIONS: False,
}

# Where the entry comes from: {"entry_id": ..., "pending": bool}.
CONF_TAKEOVER = "takeover"
TAKEOVER_ENTRY_ID = "entry_id"
TAKEOVER_PENDING = "pending"
# Changes of these keys are not a new configuration: no reload.
VOLATILE_KEYS = (*TOKEN_KEYS, CONF_TAKEOVER, CONF_IMPORT_ON_SETUP, CONF_IMPORT_START_DATE)

DEFAULT_NAME = "Movies and shows"
DEFAULT_PERCENTAGE = 80
DEFAULT_SYNC_HOURS = 6
DEFAULT_UPCOMING_DAYS = 30

# The application users authorize. As for any device flow, these identify the
# application and are shipped with it.
TRAKT_CLIENT_ID = "abDhseoq2ze4ROIPOS7RsVH-w1odJVz6FoVZnV3pXic"
TRAKT_CLIENT_SECRET = "BALzkBPJGTnTbNDrBUScURR2kYQvyeIb_9V_Psjanw4"
TRAKT_APPS_URL = "https://app.trakt.tv/settings/apps/api/new"
TRAKT_ACTIVATE_URL = "https://trakt.tv/activate"

OLD_DOMAIN = "trakt_scrobbler"


def group_option(group: str) -> str:
    """Return the option enabling a sensor group."""
    return f"enable_{group}"
