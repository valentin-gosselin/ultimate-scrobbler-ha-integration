# Changelog

All notable changes to this project will be documented in this file.

## [2.0.1] - 2026-12-30

### Fixed
- **The provider filter now works on tracks saved in the Music Assistant library** (#26). Music Assistant shows them as `library://...` wherever they are played from, so a blocked provider such as Spotify or Tidal was still scrobbled. The filter now uses the provider the queue is really streaming from.

## [2.0.0] - 2026-12-24

LastFM Scrobbler becomes **Ultimate Scrobbler**: the same integration, rewritten from the ground up, which now also scrobbles movies and shows to Trakt. Existing scrobblers keep their Last.fm account, their options and their entity, with nothing to do. The domain, the folder and the entity ids do not change. The repository is renamed, and GitHub redirects the old address.

### Added
- **Movies and shows**: a second kind of scrobbler sends what you watch to **Trakt**, with the "watching" status, from Plex, Jellyfin, Emby and Kodi players, and from any other player that exposes enough to identify what plays. It is added from the first setup step and is separate from music: nothing new is installed or shown for people who only scrobble music.
- **Plex**: sign in with Plex, choose your libraries, and send to Trakt what you watched without Home Assistant seeing it, automatically or with `import_plex_history`, with the real dates, and without importing again what was scrobbled live.
- **Trakt sensors** (upcoming, next to watch, watchlist, stats, recommendations, status), the `custom:trakt-card` dashboard card, and the actions `add_to_watchlist`, `remove_from_watchlist`, `mark_watched`, `refresh_data` and `report_playback`.
- **Takeover of Trakt Scrobbler** in one confirmation: account, options, Plex server, entity ids with their history and last sync date. The old integration is disabled, not removed, its actions keep answering under their old name, and everything can be given back from the options.
- A repair notice when the players you follow stay silent for two weeks while others show movies or episodes.
- Diagnostics for movies and shows, with the reason why something was not recognised.
- **Several destinations**: besides Last.fm, send your listens to **ListenBrainz**, **Libre.fm**, and self-hosted **Koito** or **Maloja** servers. Add as many as you want from the page of the integration.
- **Nothing is lost during an outage**: listens a service could not receive are saved, survive a restart, and are sent later with their original time.
- **Provider filter for each destination**: exclude a provider from Last.fm, for example, and keep it everywhere else.
- **Personal players**: your phone, for example, is scrobbled even when you are not home, while the speakers at home are not.
- **Album artist** is now sent (#25).
- A repair notice when a Music Assistant plugin scrobbles to the same service, which counts every track twice.
- When Last.fm revokes the session, Home Assistant asks you to connect again. Listens are kept meanwhile.
- The entity shows the last scrobble and the number of listens waiting.

### Changed
- Listening time is measured instead of reading the position of the player: skipping ahead no longer counts, nor does the time while your conditions are not met.
- The same playback shown by several players counts once, and a track played again counts again.
- Scrobbles carry the time the track started, as Last.fm expects, instead of the time they were sent.
- Radio songs count after 30 seconds instead of immediately, so skipping through stations is no longer scrobbled.
- Tracks of 30 seconds or less are no longer scrobbled, as Last.fm asks.
- The entity is now `playing` or `idle` instead of `unknown`, and the current track disappears when the music stops.
- Requires Home Assistant 2025.6 or later.

### Fixed
- The list of conditions, players or providers can be emptied from the options.
- A condition entity that no longer exists stopped the scrobbler with an error. It now counts as not met.

## [1.6.0] - 2026-08-07

### Added
- **One-click Last.fm connection (zero-config setup)**: the integration now ships a built-in Last.fm API app, so new users no longer have to create their own app or paste an API key, secret and session key. The setup flow offers **"Connect with Last.fm"**: authorize once on last.fm and the (non-expiring) session key is generated automatically. An **"Advanced"** path is still available for users who prefer their own API app.
- Translations for the new setup flow in all supported languages (en, fr, de, es, it, ru, zh-Hans).

### Changed
- The options flow now edits only the scrobbler behaviour; your Last.fm connection stays as configured.

### Compatibility
- **Existing setups keep working unchanged.** Entries created with the previous manual method still store and use the same `api_key` / `api_secret` / `session_key`, and the media player is untouched: no re-authentication needed after updating.

## [1.5.0] - 2026-07-21

### Added
- **Music Assistant provider filter**: New option to control which Music Assistant providers are scrobbled, with three modes: `off`, `blocklist` (scrobble everything except the listed providers) and `allowlist` (scrobble only the listed providers).
  - Providers are matched from the `media_content_id` prefix (Music Assistant encodes items as `<provider>://<type>/<id>`, e.g. `tidal://track/123`), matching on either the full provider instance id or its bare domain.
  - The setup/options form pre-fills a **dropdown with the Music Assistant music providers**, read live from the running integration, and falls back to free-text entry when Music Assistant can't be reached.
  - Primary use case: stop scrobbling **Tidal** (which scrobbles on its own) to avoid duplicate scrobbles, while still scrobbling local files.
- **"Scrobble from all players" mode**: New toggle to watch every `media_player` entity instead of a fixed list, so newly created Music Assistant players are picked up automatically. In this mode, players whose `media_content_type` isn't `music` (TV, YouTube, ...) are skipped to avoid scrobbling video as if it were music.

### Fixed
- **Concurrent double scrobbles** (#16): Fixed a race condition where the same track could be scrobbled 2-4 times. `update()` runs in Home Assistant's sync worker thread pool and overlapping cycles could both pass the "already scrobbled" check before either marked the track. The check-then-mark section is now guarded by a lock. This addresses the residual double-scrobble reports on v1.4.0 that the earlier network-timeout fix did not cover.

## [1.4.0] - 2026-01-07

### Added
- **Radio/Stream scrobbling** (#3): Support for scrobbling tracks from radio stations and streams that don't provide `media_duration` or `media_position`. Instead of waiting for a playback percentage, scrobbling now triggers on track change for these sources.
  - Intelligent jingle filtering: Automatically skips station jingles/news where the artist name contains the station name.
  - Works with Music Assistant radio streams and other sources without reliable duration info.
- **Binary sensor support** (#15 - thanks @p0lycarpio): `binary_sensor` entities can now be used as check entities to conditionally enable/disable scrobbling based on their on/off state.

### Fixed
- **Double scrobbles on network timeout** (#16): Fixed an issue where network timeouts during scrobbling could cause the same track to be scrobbled multiple times.
  - Track is now marked as scrobbled before the API call to prevent retries on timeout.
  - Now catches both `pylast.WSError` and `pylast.NetworkError` exceptions.
  - Last.fm's server-side deduplication (same timestamp + artist + track) provides additional protection.
- **Artist displayed with brackets** (#17): Fixed an issue where media players like Emby and Jellyfin return `media_artist` and `media_title` as Python lists (`['Artist Name']`) instead of strings, causing brackets to appear in scrobbles.
- **NetworkError not caught in Now Playing**: The `update_now_playing` method now also catches `pylast.NetworkError` in addition to `WSError`.

## [1.3.1] - 2025-01-26
### Added
- **Scrobbling duration**: Track duration is now included in the scrobble payload to improve accuracy and better reflect playback history.
- **Workaround for multi-artist tracks**: Improved handling for multi-artist metadata from Music Assistant (split by `/`). The scrobbling now only takes the first artist in cases where multiple artists are listed, improving compatibility with Last.fm's handling.
- **Multilingual support**: Added translations for ConfigFlow and OptionsFlow setup:
  - **French (fr)**
  - **Spanish (es)**
  - **German (de)**
  - **Italian (it)**
  - **Russian (ru)**
  - **Simplified Chinese (zh-Hans)**

### Changed
- **Cleaner metadata passing**: Refactored how artist, track, and album information are passed internally, relying on object attributes instead of explicit function arguments for cleaner and more maintainable code.
- **Empty album handling**: Replaced empty album strings (`""`) with `None` for better compatibility with the `pylast` library expectations.

### Fixed
- **Scrobble loop prevention**: Resolved an issue where multiple media players playing different tracks simultaneously could cause scrobbling loops. The loop now breaks only after successfully scrobbling the highest-priority track.
- **Improved metadata fallback**: Fixed cases where incomplete metadata from media players (e.g., missing artist or track information) caused scrobbling failures.
- **Radio playback handling**: Addressed cases where radio streams from Music Assistant were incorrectly passing station names as album information and unreliable durations. These are now excluded to avoid scrobbling errors.
- **Config flow robustness**: Added defaults for optional fields to prevent errors when fields are left empty during the setup process.

## [1.3.0] - 2025-01-23

### Added
- **ConfigFlow and OptionsFlow**: Configuration is now fully managed through the Home Assistant UI, removing the need for `configuration.yaml`.
- **Support for multiple Last.fm accounts**: Create separate configurations for different scrobblers with unique media sources and destination accounts.
- **Entity-based conditions (`check_entities`)**: Scrobbling can now be restricted to specific conditions (e.g., only when you're home or a switch is on).
- **Improved Metadata Handling**: Fixes for `Music Assistant` media players, including handling of multi-artist tracks (split by `/`) and radio playback metadata.
  
### Changed
- Removed YAML-based configuration. All configurations must now be set up via the Home Assistant UI.
- Updated documentation to reflect the transition to ConfigFlow and the new features.

### Fixed
- Improved handling of incomplete metadata from media players (e.g., missing artist or track).
- Fixed issues with media players sending incorrect album data when playing radio stations.

## [1.2.0] - 2024-04-19

### Fixed

- Fixed a bug that would cause the configured `scrobble_percentage` to be ignored.

### Added

- Support for updating the currently playing track on Last.fm.
- Updated `__init__.py` to add configuration for the new now playing functionality.

## [1.1.1] - 2023-10-15

### Fixed

- Error handling in `calculate_current_position` method to manage different data types and values for `last_updated_at`.
- Enhanced logging to provide more insightful information for debugging.

## [1.1.0] - 2023-10-09

### Added

- Support for adjustable scrobble percentage.
- Error handling for invalid media duration and position data.
- Logging to provide debugging information on the scrobbling process.

### Changed

- Updated README documentation with new configuration options and troubleshooting section.
- Improved code comments.
- Updated `__init__.py` and `media_player.py` to handle new scrobble percentage configuration.

## [1.0.0] - 2023-10-08

### Added

- Initial release of LastFM Scrobbler Integration for Home Assistant.
- Support for scrobbling tracks played on selected media players to a user's Last.fm account.
- Configuration via `configuration.yaml` and `secrets.yaml`.
- Documentation on installation, configuration, and usage in README.
