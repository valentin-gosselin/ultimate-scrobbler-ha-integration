# Ultimate Scrobbler for Home Assistant

Scrobble what plays on your Home Assistant media players: **music** to Last.fm, ListenBrainz, Libre.fm, Koito or Maloja, and now **movies and shows** to Trakt.

> **Already using LastFM Scrobbler? Nothing to do.** This is the same integration under a new name. Update, restart, and your scrobblers keep their accounts, their options, their entities and the listens that were waiting. Nothing new is installed or shown unless you add movies and shows yourself.

- **Counts what you really played.** For music, listening time is measured: skipping ahead does not count, pausing and resuming is still one play, and playing a track again counts again. For movies and shows, the position reached is what counts, and skipping to it does not: see the options below.
- **One playback, one scrobble.** The same playback often shows up on several entities (Music Assistant, a universal player, a Plex client...). The integration follows what plays, not the entities.
- **Nothing is lost.** When a service is down, scrobbles are saved, survive a restart, and are sent later with their original time. One exception: a movie or an episode that has to be looked up on Trakt by its title cannot be recognised while Trakt is down, and is then not scrobbled.
- **Only when you want.** Scrobble only when you are home, or when a switch is on.
- **Music and video stay apart.** They are two separate scrobblers. A problem with Trakt or Plex never stops your music from being scrobbled.

## Installation

Requires Home Assistant 2025.6 or later.

### With HACS (recommended)

1. In [HACS](https://hacs.xyz/), open the menu in the top right corner, then **Custom repositories**.
2. Add `https://github.com/valentin-gosselin/ultimate-scrobbler-ha-integration` with the type **Integration**.
3. Install **Ultimate Scrobbler**, then restart Home Assistant.

### Manually

Copy `custom_components/lastfm_scrobbler` to the `custom_components` directory of your configuration, then restart Home Assistant. The folder keeps its historical name, so that existing installations are updated in place.

## Setup

Go to **Settings > Devices & services > Add integration** and search for **Ultimate Scrobbler**. The first question is what to scrobble: **Music**, or **Movies and shows**. Add the integration a second time to have both.

## Music

Choose your first destination:

| Destination | What you need |
| --- | --- |
| Last.fm | Authorize the integration on last.fm, there is nothing to create or copy. |
| ListenBrainz | The user token from your [ListenBrainz settings](https://listenbrainz.org/settings/). |
| Koito, Maloja | The address of your server (for example `http://192.168.1.10:4110`) and an API key created there. |
| Libre.fm | Your username and password. The password is used once and is not stored. |

If you prefer to use your own Last.fm API application, choose **Advanced**.

### Send to several services

On the page of the integration, use **Add destination** on your scrobbler. Each destination has its own queue: one being down does not delay the others.

### Music options

| Option | Effect |
| --- | --- |
| Percentage | Share of the track to listen to before it counts. Four minutes are always enough, and tracks of 30 seconds or less never count, as Last.fm asks. |
| Now playing | Also show the current track on your profile. |
| All players | Follow every media player. Only music is scrobbled, and the track being followed is kept until it ends. |
| Media players | Players to follow otherwise. When several are playing, the first one in the list wins. |
| Conditions | Scrobble only when all these entities agree: a person is home, a switch, an input boolean or a binary sensor is on. Time spent while they do not is not counted. |
| Personal players | Players only you listen to, such as your phone. They count even when the conditions are not met. |
| Provider filter | Music Assistant providers to exclude, or the only ones to keep, **for each destination**. |

### Tracks counted twice?

This integration sends each listen once, but other tools may scrobble the same music to the same account:

- **Music Assistant** has its own scrobbling plugins. Home Assistant shows a repair notice when one of them sends to the same service as this integration.
- **Plex** scrobbles by itself when it is linked to your Last.fm account, including what other players report to it.
- **Streaming services** such as Tidal can be linked to Last.fm too. Their own apps then scrobble, but not necessarily what Music Assistant plays from them.

The [applications page](https://www.last.fm/settings/applications) of Last.fm lists what is connected to your account, and when it was last used. Keep only one tool for each source of music. If you would rather keep the other one, exclude its provider from the destination concerned with the provider filter.

### The music scrobbler entity

Each scrobbler has a `media_player` entity showing the track it is following. Its attributes give the last track that counted (`last_scrobble`) and the number of listens waiting for a service (`pending_scrobbles`).

## Movies and shows

1. Choose **Movies and shows**, then **Connect with Trakt**: open the link, type the code shown, come back and submit. There is nothing to create or copy. **Advanced** lets you use your own Trakt application instead.
2. Choose the players to follow and the share of a movie or an episode that makes it count (80% by default).
3. Optionally connect your Plex server, by signing in with Plex or with its address and a token.

A movie or an episode is sent to your Trakt history once, when you have watched enough of it. While it plays, it can also be shown as "watching" on your profile.

### What gets recognised

Trakt needs to know exactly which movie or episode is playing. How well that works depends on what the player tells Home Assistant:

| Source | Result |
| --- | --- |
| Plex players, with your Plex server connected | Works fully. The server gives the exact identifiers of the item, whatever the language of its title. |
| Players that give identifiers (IMDb, TMDB, TVDB or Trakt), as Kodi can | Works fully. The identifiers are used as they are. |
| Plex players without a server connected, Jellyfin, Emby, Kodi without identifiers | Works when Trakt has exactly one match for the title: a show with its season and episode numbers, or a movie with its year or its length. |
| Any other player, a Chromecast or an Apple TV for example | Only if the player exposes the title with enough to be sure: the show, the season and the episode number, or a movie title with its year or its length. This is the option **Find by title what players do not identify**. Many apps do not expose that much. |
| A player that shows only an app name, or an episode title without season and episode numbers | Does not work. Nothing is sent rather than a guess. |
| Netflix, Prime Video | Does not work. On a Google TV box, these apps do not give their titles to the system (measured in December 2026), so Home Assistant cannot know what plays. |
| YouTube, music, live TV | Ignored on purpose. |

When something is not recognised, the reason is written in the debug logs and in the diagnostics of the scrobbler (**Download diagnostics** on its page), for example "exists on Trakt, but not with this year, length or episode".

If Home Assistant has no usable player for a source, an automation can report the playback itself with the action `lastfm_scrobbler.report_playback`.

### Video options

Open **Configure** on the scrobbler.

| Option | Effect |
| --- | --- |
| Media players | Players to follow. |
| Follow all media players | Follow every player, including those added later, except the ones you exclude. |
| Counts as watched after | Position to reach in the movie or the episode. A viewing may start anywhere, since the beginning may have been seen another day, but at least half of what lies between where it started and that position must really have been watched: skipping to the end does not count. A jump during the first minute is taken for the search of where you had stopped. |
| Watching | Also show on Trakt what is playing now. |
| Find by title | See the table above. On by default for new setups. |
| Conditions | Scrobble only when all these entities agree, a person being home for example. |
| Trakt sensors | Choose the groups of sensors to create (see below). |
| Plex | Connect, change or disconnect the server, choose its libraries, and the automatic sync of its history. |

If the players you follow stay silent for two weeks while other players show movies or episodes, Home Assistant raises a repair notice naming them, so that a replaced TV box does not quietly stop your scrobbles.

### Plex history

With a Plex server connected, what you watched on Plex without Home Assistant seeing it (on a phone, away from home) can be sent to Trakt too, with the real dates:

- **Automatic sync**, every 6 hours by default and after a restart when it is due, or with the button **Sync Plex history**.
- **`lastfm_scrobbler.import_plex_history`** for the past, from the date you choose. With `dry_run`, nothing is sent: what would be added is counted, and listed in the logs.

Only your own Plex account is read. Trakt accepts the same item twice, so a Plex line is skipped when it is a viewing already known:

- Trakt holds the same item up to 30 minutes after the date of Plex, or before it by up to the length of the item (30 minutes at least): a viewing scrobbled live is dated when it counted, and Plex dates it near the end;
- this scrobbler counted that viewing itself, for as long as it went on, even the next day, and whether or not Trakt has received it yet.

Two limits follow. A second viewing started right after the first one, and not seen by Home Assistant, is taken for the same viewing. And if the end of a movie is watched more than its length after it counted, on a player Home Assistant does not see, Plex dates it too late to be recognised and it is added a second time.

### Sensors and dashboard card

| Sensor | Content |
| --- | --- |
| Upcoming shows, Upcoming movies | Your Trakt calendar for the coming days, in the format of the Upcoming Media Card. |
| Next to watch | The next episode of each show in progress. |
| Watchlist | Your watchlist. Off by default. |
| Stats | Your totals. Off by default. |
| Recommended shows, Recommended movies | Trakt recommendations. Off by default. |
| Status | Whether Trakt and Plex answer. |

The integration also provides a card, with nothing to install:

```yaml
type: custom:trakt-card
view: upcoming # or next_to_watch, watchlist, recommendations, stats
title: Coming soon # optional
max: 10 # optional
```

### Actions

| Action | Effect |
| --- | --- |
| `lastfm_scrobbler.add_to_watchlist`, `remove_from_watchlist` | Add or remove a movie or a show. |
| `lastfm_scrobbler.mark_watched` | Add a movie or an episode to your history, watched now. |
| `lastfm_scrobbler.import_plex_history` | Send your past Plex history to Trakt. |
| `lastfm_scrobbler.refresh_data` | Read the sensors again now. |
| `lastfm_scrobbler.report_playback` | Tell the scrobbler what a device is playing, from an automation. |

### Coming from Trakt Scrobbler

If you use the Trakt Scrobbler integration (`trakt_scrobbler`), Ultimate Scrobbler offers to take it over: Home Assistant shows it under **Discovered**, and the choice is also in the first setup step. One confirmation moves everything:

- your Trakt account, without signing in again, your options and your Plex server;
- the entities, with the same entity ids and their history, so dashboards keep working;
- the date of the last history sync, so nothing is imported twice.

Trakt Scrobbler is disabled, not removed, and only once the new scrobbler works. If anything fails on the way, everything is put back and a repair notice tells you why.

What happens to the rest:

- **Automations** calling `trakt_scrobbler.add_to_watchlist`, `remove_from_watchlist`, `mark_watched`, `import_plex_history` or `refresh_data` keep working: these actions stay available under their old name as long as the taken-over scrobbler runs. New automations should use `lastfm_scrobbler.*`.
- **`custom:trakt-card`** keeps working, with the same configuration.
- **Going back**: **Configure > Give everything back to Trakt Scrobbler** returns the account and the entities to Trakt Scrobbler and enables it again.
- Once you are happy, you can remove Trakt Scrobbler from HACS. Do it after the takeover, not before.

## Going back to 1.6.0

Music scrobblers with a Last.fm account work with 1.6.0 as before. Remove the movies and shows scrobbler first (give it back to Trakt Scrobbler if it came from there): 1.6.0 does not know what it is. A music scrobbler created without a Last.fm account cannot go back to 1.6.0 either, which only knows Last.fm.

## Troubleshooting

Enable debug logs, then look for `lastfm_scrobbler`:

```yaml
logger:
  default: info
  logs:
    custom_components.lastfm_scrobbler: debug
```

When reporting something that was not recognised or a wrong artist or title, please include the attributes of your media player while it is playing (**Developer tools > States**), and for movies and shows the diagnostics of the scrobbler.

## Development

```bash
pip install pytest-homeassistant-custom-component pylast plexapi
pytest
```
