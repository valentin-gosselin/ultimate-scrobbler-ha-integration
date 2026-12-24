# LastFM Scrobbler for Home Assistant

Scrobble what plays on your Home Assistant media players to **Last.fm**, **ListenBrainz**, **Libre.fm**, or your own **Koito** or **Maloja** server, to one of them or to all of them at once.

- **Counts what you really listened to.** Listening time is measured: skipping ahead does not count, pausing and resuming is still one listen, and playing a track again counts again.
- **One playback, one scrobble.** The same music often shows up on several entities (Music Assistant, a universal player, a Plex client...). The integration follows the track, not the entities.
- **Nothing is lost.** When a service is down, listens are saved, survive a restart, and are sent later with their original time.
- **Only when you want.** Scrobble only when you are home, or when a switch is on.

## Installation

Requires Home Assistant 2025.6 or later.

### With HACS (recommended)

1. In [HACS](https://hacs.xyz/), open the menu in the top right corner, then **Custom repositories**.
2. Add `https://github.com/valentin-gosselin/lastfm-scrobbler-ha-integration` with the type **Integration**.
3. Install **LastFM Scrobbler**, then restart Home Assistant.

### Manually

Copy `custom_components/lastfm_scrobbler` to the `custom_components` directory of your configuration, then restart Home Assistant.

## Setup

Go to **Settings > Devices & services > Add integration** and search for **LastFM Scrobbler**. Choose your first destination:

| Destination | What you need |
| --- | --- |
| Last.fm | Authorize the integration on last.fm, there is nothing to create or copy. |
| ListenBrainz | The user token from your [ListenBrainz settings](https://listenbrainz.org/settings/). |
| Koito, Maloja | The address of your server (for example `http://192.168.1.10:4110`) and an API key created there. |
| Libre.fm | Your username and password. The password is used once and is not stored. |

If you prefer to use your own Last.fm API application, choose **Advanced**.

### Send to several services

On the page of the integration, use **Add destination** on your scrobbler. Each destination has its own queue: one being down does not delay the others.

## Options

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

## The scrobbler entity

Each scrobbler has a `media_player` entity showing the track it is following. Its attributes give the last track that counted (`last_scrobble`) and the number of listens waiting for a service (`pending_scrobbles`).

## Troubleshooting

Enable debug logs, then look for `lastfm_scrobbler`:

```yaml
logger:
  default: info
  logs:
    custom_components.lastfm_scrobbler: debug
```

When reporting a wrong artist or title, please include the attributes of your media player while the track is playing (**Developer tools > States**).

## Development

```bash
pip install pytest-homeassistant-custom-component pylast
pytest
```
