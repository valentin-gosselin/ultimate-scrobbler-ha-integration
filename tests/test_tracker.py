"""Tests for the listening logic."""

import pytest

from custom_components.lastfm_scrobbler.tracker import (
    Listen,
    Observation,
    Track,
    Tracker,
)

T0 = 1_800_000_000


def track(title="Creep", duration=240, album="Pablo Honey", artist="Radiohead"):
    return Track(artist, title, album, None, duration)


class Sim:
    """Replay a listening session, one observation every 10 seconds."""

    def __init__(self, **kwargs):
        self.tracker = Tracker(**kwargs)
        self.now = T0
        self.listens = []
        self.now_playing = []
        self.tracker.observe([], self.now)

    def step(self, *seen, seconds=10, gate=True):
        self.now += seconds
        update = self.tracker.observe(seen if gate else [], self.now)
        if update.listen:
            self.listens.append(update.listen)
        if update.now_playing:
            self.now_playing.append(update.now_playing.title)

    def play(self, item, seconds, start=0, player="hifi", gate=True, **kwargs):
        for elapsed in range(0, seconds + 1, 10):
            self.step(Observation(player, item, start + elapsed, **kwargs), gate=gate)

    @property
    def titles(self):
        return [listen.track.title for listen in self.listens]


@pytest.mark.parametrize("minutes", [1, 3, 4, 6, 10, 45])
def test_one_play_is_one_listen(minutes):
    sim = Sim()
    sim.play(track(duration=minutes * 60), minutes * 60)
    assert len(sim.listens) == 1


def test_timestamp_is_the_start_of_the_track():
    sim = Sim()
    sim.play(track(), 240)
    assert sim.listens[0].listened_at == T0 + 10


def test_same_playback_on_three_entities_counts_once():
    sim = Sim()
    views = [track(album=a) for a in ("Pablo Honey", "Pablo Honey (Deluxe)", None)]
    for elapsed in range(0, 250, 10):
        order = views[elapsed // 10 % 3 :] + views[: elapsed // 10 % 3]
        sim.step(*(Observation(f"p{i}", v, elapsed) for i, v in enumerate(order)))
    assert len(sim.listens) == 1
    assert sim.now_playing == ["Creep"]


def test_skipped_track_does_not_count():
    sim = Sim()
    sim.play(track("Skipped"), 60)
    sim.play(track("Kept"), 240)
    assert sim.titles == ["Kept"]


def test_seeking_forward_is_not_listening():
    sim = Sim()
    sim.play(track(), 20)
    sim.play(track(), 40, start=200)
    assert sim.listens == []


def test_repeat_counts_each_play():
    sim = Sim()
    for _ in range(3):
        sim.play(track(), 240)
    assert len(sim.listens) == 3


def test_pause_then_resume_is_one_listen():
    sim = Sim()
    sim.play(track(), 60)
    for _ in range(30):
        sim.step()
    assert sim.listens == []
    sim.play(track(), 180, start=60)
    assert len(sim.listens) == 1


def test_time_away_from_home_does_not_count():
    sim = Sim()
    sim.play(track(), 200, gate=False)
    sim.play(track(), 40, start=200)
    assert sim.listens == []


def test_arriving_home_early_in_the_track_counts():
    sim = Sim()
    sim.play(track(), 50, gate=False)
    sim.play(track(), 180, start=60)
    assert len(sim.listens) == 1
    assert sim.listens[0].listened_at >= T0 + 60


def test_excluded_source_is_not_replaced_by_its_mirror():
    sim = Sim()
    for elapsed in range(0, 250, 10):
        sim.step(
            Observation("mass", track(), elapsed, allowed=False),
            Observation("plex", track(), elapsed),
        )
    assert sim.listens == []


def test_lagging_mirror_does_not_lose_or_add_listens():
    sim = Sim()
    sim.play(track("A"), 240)
    sim.play(track("B"), 100)
    sim.step(Observation("plex", track("A"), 239))
    sim.play(track("B"), 130, start=110)
    assert sim.titles == ["A", "B"]


def test_restart_of_home_assistant_does_not_count_twice():
    before = Sim()
    before.play(track(), 150)
    assert len(before.listens) == 1
    after = Tracker(history=list(before.tracker.history))
    now, found = before.now + 20, []
    for elapsed in range(170, 240, 10):
        update = after.observe([Observation("hifi", track(), elapsed)], now)
        found += [update.listen] if update.listen else []
        now += 10
    assert found == []


def test_starting_mid_track_uses_the_position():
    tracker = Tracker()
    update = tracker.observe([Observation("hifi", track(), 130)], T0)
    assert update.listen == Listen(track(), T0 - 130)


def test_radio_counts_each_song_once():
    sim = Sim()
    for title in ("One", "Two", "Three"):
        for _ in range(18):
            sim.step(Observation("radio", track(title, None), None))
    assert sim.titles == ["One", "Two", "Three"]


def test_jingles_do_not_count():
    sim = Sim()
    sim.play(track("Jingle", 20), 20)
    assert sim.listens == []


def test_suspended_system_is_not_listening():
    sim = Sim()
    sim.play(track(), 20)
    sim.step(Observation("hifi", track(), 30), seconds=3600)
    assert sim.listens == []


def test_percentage_is_respected():
    sim = Sim(percentage=90)
    sim.play(track(duration=200), 170)
    assert sim.listens == []
    sim.play(track(duration=200), 20, start=180)
    assert len(sim.listens) == 1


def test_stuck_player_does_not_hide_the_others():
    sim = Sim()
    stuck = Observation("tv", track("Old"), 9999, stale=True)
    for elapsed in range(0, 250, 10):
        sim.step(stuck, Observation("hifi", track(), elapsed))
    assert sim.titles == ["Creep"]


def test_sticky_keeps_the_current_track_when_another_room_starts():
    sim = Sim(sticky=True)
    for elapsed in range(0, 250, 10):
        other = [Observation("kitchen", track("Other"), 0)] if elapsed > 50 else []
        sim.step(*other, Observation("hifi", track(), elapsed))
    assert sim.titles == ["Creep"]


def test_mirror_listed_before_an_excluded_source_is_not_scrobbled():
    sim = Sim()
    for elapsed in range(0, 250, 10):
        sim.step(
            Observation("mirror", track(), elapsed),
            Observation("tidal", track(), elapsed, allowed=False),
        )
    assert sim.listens == []


def test_title_published_before_the_rest():
    """The album and the duration of the previous track stay for a moment."""
    sim = Sim()
    sim.play(track("Long", 600, "Long album"), 300)
    sim.step(Observation("hifi", track("Short", 600, "Long album"), 0), seconds=1)
    sim.play(track("Short", 200, "Short album"), 190)
    assert [(item.track.title, item.track.album, item.track.duration) for item in sim.listens] == [
        ("Long", "Long album", 600),
        ("Short", "Short album", 200),
    ]


def test_duration_arriving_after_the_track_counted_changes_nothing():
    sim = Sim()
    sim.play(track(duration=None), 40)
    sim.play(track(duration=200), 150, start=50)
    assert len(sim.listens) == 1


def test_mirror_without_album_does_not_erase_it():
    sim = Sim()
    for elapsed in range(0, 130, 10):
        view = track() if elapsed % 20 else track(album=None, duration=None)
        sim.step(Observation("hifi", view, elapsed))
    assert [(item.track.album, item.track.duration) for item in sim.listens] == [
        ("Pablo Honey", 240)
    ]


def test_long_pause_does_not_count_twice():
    sim = Sim()
    mix = track("Mix", 3600)
    sim.play(mix, 300)
    sim.step(seconds=2 * 3600)
    sim.play(mix, 300, start=310)
    assert len(sim.listens) == 1


def test_played_again_from_the_start_after_a_long_pause_counts_again():
    sim = Sim()
    mix = track("Mix", 3600)
    sim.play(mix, 300)
    sim.step(seconds=2 * 3600)
    sim.play(mix, 300)
    assert len(sim.listens) == 2


def test_same_position_days_later_is_another_play():
    sim = Sim()
    mix = track("Mix", 3600)
    sim.play(mix, 300)
    sim.step(seconds=3 * 86400)
    sim.play(mix, 300, start=310)
    assert len(sim.listens) == 2


def test_guess_of_a_mirror_without_duration_does_not_block_the_real_player():
    """A self-titled album looks like a station jingle on such a mirror."""
    sim = Sim()
    song = track("Sad But True", 324, "Metallica", "Metallica")
    mirror = track("Sad But True", None, "Metallica", "Metallica")
    for order in (0, 1):
        for elapsed in range(0, 200, 10):
            seen = [
                Observation("hifi", song, elapsed),
                Observation("mirror", mirror, None, allowed=False, guessed=True),
            ]
            sim.step(*seen[:: 1 - 2 * order])
        sim.step(seconds=3600)
    assert [item.track.duration for item in sim.listens] == [324, 324]


def test_guess_stands_when_no_view_has_a_duration():
    sim = Sim()
    jingle = track("News", None, "FIP", "FIP Info")
    for elapsed in range(0, 100, 10):
        sim.step(
            Observation("mirror", jingle, elapsed),
            Observation("mass", jingle, elapsed, allowed=False, guessed=True),
        )
    assert sim.listens == []


@pytest.mark.parametrize("stuck_first", [False, True])
def test_stuck_mirror_does_not_block_the_next_tracks_when_following_all(stuck_first):
    sim = Sim(sticky=True)
    for title in ("One", "Two", "Three", "Four"):
        for elapsed in range(0, 200, 10):
            seen = [
                Observation("mass", track(title, 200), elapsed),
                Observation("cast", track("One", None), None),
            ]
            sim.step(*reversed(seen) if stuck_first else seen)
    assert sim.titles == ["One", "Two", "Three", "Four"]


def test_following_all_still_keeps_the_current_track():
    sim = Sim(sticky=True)
    sim.play(track("Mine"), 60, player="z_hifi")
    for elapsed in range(70, 250, 10):
        sim.step(
            Observation("a_kitchen", track("Other"), elapsed - 70),
            Observation("z_hifi", track("Mine"), elapsed),
        )
    assert sim.titles == ["Mine"]
