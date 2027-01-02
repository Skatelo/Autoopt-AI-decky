"""Console Smoothness: the screen follows the frames, real and generated ones, without any FPS limit."""
import asyncio
import random
import struct
import threading
import time
from pathlib import Path

import pytest
from conftest import APPID
from test_artifacts import OPTIFG, meter
from test_clarity import LSFG, MAKO
from test_engine import play, rig  # noqa: F401
from test_fps import Compositor, runtime  # noqa: F401
from test_upgrade import steam

from autoopt import detector, fps, pace, patcher, prompt, search

OLED, LCD = list(range(45, 91)), list(range(40, 61))

# ---------------------------------------------------------------- which refresh rate


def test_what_a_screen_can_show_evenly():
    assert pace.targets([60]) == [30, 60] and pace.targets([]) == []
    assert set(range(24, 91)) - set(pace.targets(OLED)) == set()
    assert [pace.refresh(target, OLED) for target in (52, 41, 30, 0)] == [52, 82, 90, 90]
    assert pace.even([20] * 9 + [40]) == 0.9 and pace.even([]) == 0


class Game:
    """A game on a simulated screen. ``rate`` is what it could reach, ``screen`` has the refresh rates of a real one."""

    def __init__(self, screen, sync=True, noise=0.0, load=True, generated=1, counted=False, overlay=0, share=1.0):
        self.counted, self.overlay, self.handed, self.looked, self.lost = counted, overlay, 0, 0.0, 0  # overlay: its pictures per shown frame
        self.matcher, self.sync, self.noise, self.generated = pace.Matcher(screen), sync, noise, generated
        self.now, self.ready, self.shown, self.random, self.load = 0.0, 0.0, 0.0, random.Random(3), load
        self.share = share  # of each frame's time that the graphics card works. Below 1, the processor is the limit
        self.changes, self.frames, self.asked = [], [], 0.0
        self.wrong, self.extra, self.tick = random.Random(5), 0, 0

    def play(self, rate, seconds):
        """Returns the share of even frames and the FPS on the screen, both for the second half."""
        end, begin, worked = self.now + seconds, self.now, 0.0
        waiting, rows = [], []
        while self.now < end:
            fps_, limits = self.matcher.request()
            hz = pace.refresh(fps_, self.matcher.rates)
            self.now += 1 / hz
            self.tick += 1
            while self.ready <= self.now and len(waiting) < 2:  # a game works ahead by two frames at most
                waiting.append(self.ready)
                self.handed += 1
                if (len(rows) + len(waiting)) % self.generated == 0:
                    self.work = max(0.3, self.random.gauss(1, self.noise)) / rate
                work = getattr(self, "work", 1 / rate)
                worked += work
                self.ready = max(self.ready, self.now - 1 / 45) + work
            if waiting and not (limits and self.tick % max(1, hz // fps_)):  # gamescope's limiter takes a frame only every few refreshes, and in turn
                self.handed += self.overlay
                if not self.sync and not limits:
                    self.lost += len(waiting) - 1
                    del waiting[:-1]  # only the newest one is shown
                waiting.pop(0)
                rows.append((self.now, 1000 * (self.now - self.shown)))
                self.matcher.add(rows[-1][1])
                self.shown = self.now
            if self.counted and self.now - self.looked >= pace.COUNT:
                self.looked = self.now
                self.extra += self.wrong.randint(2, 10) if self.wrong.random() < 0.09 else 0  # the thread wakes up for nothing at times. As often and as much as in real gamescope on a busy server
                self.matcher.count(self.now, self.handed + self.extra)
            if self.load and self.now - self.asked >= pace.COUNT:
                self.matcher.busy(min(100, round(100 * self.share * worked / (self.now - self.asked))))
                self.asked, worked = self.now, 0.0
            before = self.matcher.target
            if self.matcher.decide(self.now) != before:
                self.changes.append((self.now, self.matcher.target))
        late = [ms for now, ms in rows if now > begin + seconds / 2]
        return pace.even(late), 1000 * len(late) / sum(late)


@pytest.mark.parametrize("screen", [OLED, LCD])
@pytest.mark.parametrize("rate", [47, 52, 56])
def test_every_frame_stays_equally_long_and_none_is_lost(screen, rate):
    before = Game([screen[-1]]).play(rate, 60)
    after = Game(screen).play(rate, 60)
    assert after[0] >= 0.95 > before[0] and after[1] >= 0.96 * rate


@pytest.mark.parametrize("rate", [64, 77, 85])
def test_also_between_60_and_the_top(rate):
    share, shown = Game(OLED).play(rate, 60)
    assert share >= 0.95 and shown >= 0.96 * rate


def test_a_game_that_reaches_the_screen_is_left_alone():
    game = Game(OLED)
    assert game.play(200, 60)[1] == pytest.approx(90, abs=0.5) and not game.changes


@pytest.mark.parametrize("generated", [2, 3, 4])
@pytest.mark.parametrize("sync", [True, False])
def test_generated_frames_count_like_real_ones(generated, sync):
    share, shown = Game(OLED, sync, 0.03, generated=generated).play(60, 90)
    assert share >= 0.9 and shown >= 0.93 * 60


@pytest.mark.parametrize("screen, rate, hz", [(OLED, 41, 82), (OLED, 34, 68), (OLED, 26, 78), (LCD, 28, 56)])
def test_slow_games_get_several_refreshes_per_frame(screen, rate, hz):
    game = Game(screen)
    share, shown = game.play(rate, 60)
    assert pace.refresh(game.matcher.target, screen) == hz and share >= 0.95 and shown >= 0.98 * rate
    assert Game([screen[-1]]).play(rate, 60)[0] < 0.9


def test_a_slow_game_that_gets_faster_is_followed():
    """Here nothing waits for the screen, so the FPS show it at once. No look at a faster rate is needed."""
    game = Game(OLED)
    game.play(34, 30)
    game.changes.clear()
    assert game.play(40, 20)[0] >= 0.95 and len(game.changes) <= 2 and game.matcher.target == 40
    assert game.play(200, 40)[1] == pytest.approx(90, abs=0.5) and game.matcher.target == 0  # all the screen can do


def test_from_half_to_full_speed_in_one_go():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed = 45, 0.0  # 90 Hz, two refreshes per frame
    for _ in range(190):
        matcher.add(1000 / 90)
    assert matcher.decide(5.0) == 0


@pytest.mark.parametrize("rate", [33, 35, 38])
def test_the_lcd_has_nothing_for_these(rate):
    game = Game(LCD)
    before = Game([60]).play(rate, 60)
    assert game.play(rate, 60) == before and not game.changes  # nothing gained, nothing lost
    title, text = game.matcher.state()
    assert title == "Uneven here" and "60 Hz" in text and "no refresh rate for that" in text


@pytest.mark.parametrize("noise", [0.2, 0.3])
@pytest.mark.parametrize("rate", [57, 72, 80])
@pytest.mark.parametrize("seed", range(3))
@pytest.mark.parametrize("counted", [True, False])
def test_very_uneven_frames_do_not_pull_the_screen_down(noise, rate, seed, counted):
    """Until version 1.23.0 the screen went down step by step, and up to a quarter of the frames was never shown."""
    free, game = Game([90], False, noise), Game(OLED, False, noise, counted=counted)
    free.random, game.random = random.Random(seed), random.Random(seed)
    assert game.play(rate, 120)[1] >= 0.82 * free.play(rate, 120)[1]
    assert min((target or 90 for now, target in game.changes if now > 30), default=90) >= 0.75 * rate


def test_frames_that_are_uneven_at_any_rate():
    """One slower screen is tried. It does not help, so it goes back and never that low again."""
    matcher, now, seen = pace.Matcher(OLED), 0.0, []
    for number in range(1, 2000):
        ms = 1000 / pace.refresh(matcher.target, OLED) * (2 if number % 7 == 0 else 1)
        now += ms / 1000
        matcher.add(ms)
        before = matcher.target
        if matcher.decide(now) != before:
            seen.append(matcher.target)
    assert seen[:3] == [78, 68, 78] and min(seen[3:]) >= 78


def test_a_hitch_while_trying_a_faster_rate_is_no_answer():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.back, matcher.had, matcher.changed = 71, 67, 58.0, 0.0
    for _ in range(70):
        matcher.add(1000 / 62)
    assert matcher.decide(5.0) == 71 and matcher.back == 67  # promising, but one second is not enough
    for _ in range(60):
        matcher.add(1000 / 62)
    assert matcher.decide(6.0) == 71 and matcher.back == 0 and matcher.need == pytest.approx(62 / 71 - pace.SPARE, abs=0.01)


def test_the_load_is_a_moving_average():
    matcher = pace.Matcher(OLED)
    matcher.busy(None)
    assert matcher.load is None
    for percent in (90, None, 50, 90):
        matcher.busy(percent)
    assert matcher.load is None  # too few to tell
    matcher.busy(50)
    assert matcher.load == 70
    matcher.busy(50)
    assert matcher.load == 60


def test_without_v_sync_it_does_not_creep_down():
    """A slower screen would look more even in numbers while it skips frames."""
    game = Game(OLED, False, 0.06, generated=2)
    game.play(60, 120)
    assert min(target for now, target in game.changes if now > 30) >= 54


@pytest.mark.parametrize("load, seconds", [(True, 25), (False, pace.LONGEST_WAIT + 25)])
def test_it_speeds_up_again_when_the_scene_gets_lighter(load, seconds):
    game = Game(OLED, load=load)
    game.play(50, 120)
    game.play(80, seconds)
    assert game.play(80, 20)[1] >= 0.95 * 80
    game.play(52, 10)
    share, shown = game.play(52, 20)
    assert share >= 0.95 and shown >= 0.95 * 52


def steady(matcher, rate, begin, end, load=None):
    """Frames at exactly this rate. Returns the last answer."""
    for number in range(round((end - begin) * rate)):
        matcher.add(1000 / rate)
        matcher.busy(load)
        matcher.decide(begin + number / rate)
    return matcher.target


def test_less_work_for_the_graphics_card_is_noticed_right_away():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.wait, matcher.tried = 50, 0.0, pace.LONGEST_WAIT, 95
    assert steady(matcher, 50, 0, 20, 95) == 50  # the next look is due after 48 seconds
    assert steady(matcher, 50, 20, 25, 95 - pace.LIGHTER + 1) == 50
    assert steady(matcher, 50, 25, 25.5, 95 - pace.LIGHTER) > 50


def test_after_a_yes_it_goes_on_at_once():
    """From 45 to 90 Hz in a few seconds, not in a minute."""
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.back, matcher.had, matcher.changed = 50, 47, 47.0, 0.0
    assert steady(matcher, 50, 0, pace.SETTLE + pace.WINDOW + 0.1) > 50 and matcher.back == 50


def test_a_loading_picture_does_not_move_the_screen():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed = 50, 0.0
    steady(matcher, 50, 0, 3)
    assert steady(matcher, 3, 3, 30) == 50 and max(matcher.recent) == 20


def test_a_much_slower_screen_is_no_fit():
    """It would look even in numbers, but every sixth frame would be skipped."""
    assert steady(pace.Matcher([48, 60]), 28, 0, 20) == 0
    assert steady(pace.Matcher([48, 60]), 24.6, 0, 20) == 24


def test_a_new_scene_takes_one_change():
    game = Game(OLED)
    game.play(75, 100)
    game.changes.clear()
    begin = game.now
    game.play(58, 8)
    assert [target for now, target in game.changes if now < begin + 8 and target < 70] in ([57], [58])


def test_it_is_calm_in_a_steady_scene():
    game = Game(OLED, noise=0.03)
    game.play(57, 300)
    assert sum(now > 120 for now, _ in game.changes) <= 8  # two for each look at a faster rate


def test_loading_says_nothing_about_the_speed():
    game = Game(OLED)
    game.play(200, 10)
    for _ in range(20):
        game.now += 1
        game.matcher.add(1000)
        assert game.matcher.decide(game.now) == 0


@pytest.mark.parametrize("screen", [[], [60]])
def test_a_screen_with_one_refresh_rate(screen):
    matcher = pace.Matcher(screen)
    for step in range(900):
        matcher.add(20)
        assert matcher.decide(step / 50) == 0


def vrr(rates, ms, seconds=12, matcher=None, start=0.0):
    """Frames that stay exactly as long as the game needs for them, as VRR shows them."""
    if not matcher:
        matcher = pace.Matcher()
        matcher.show(rates, True)
    now, seen = start, set()
    while now < start + seconds:
        now += ms / 1000
        matcher.add(ms)
        seen.add(matcher.decide(now))
    return matcher, seen


@pytest.mark.parametrize("rates", [[], [144], list(range(48, 145))])
def test_a_screen_with_vrr_is_left_alone(rates):
    """Most gaming monitors and newer handhelds. Nothing to fit there, and a slower screen would hold the game back."""
    matcher, seen = vrr(rates, 1000 / 91)
    title, words = matcher.state()
    assert seen == {0} and title == "Working" and "VRR" in words and "91 FPS" in words * bool(rates) + "91 FPS" * (not rates)


def test_a_screen_that_could_do_vrr_but_has_it_off_is_fitted():
    """Then each frame stays for whole refreshes, here for one or two of 144 per second."""
    matcher, now = pace.Matcher(), 0.0
    matcher.show(list(range(48, 145)), True)
    seen = set()
    for step in range(900):
        ms = 1000 / 144 * (1 if step % 2 else 2)  # 96 FPS
        now += ms / 1000
        matcher.add(ms)
        seen.add(matcher.decide(now))
        if matcher.target:
            break
    assert not matcher.follows and 86 <= matcher.target <= 96


@pytest.mark.parametrize("every, follows", [(10, False), (2, True)])
def test_some_frames_between_the_refreshes(every, follows):
    """One in ten is a late frame on a screen with VRR off. One in two is VRR, with a game that is sometimes on the beat."""
    matcher, now, seen = pace.Matcher(), 0.0, set()
    matcher.show(list(range(48, 145)), True)
    for step in range(600):
        ms = 1000 / 144 * (1.5 if step % every == 0 else 1 if step % 4 == 1 else 2)
        now += ms / 1000
        matcher.add(ms)
        seen.add(matcher.decide(now))
        if matcher.target:
            break
    assert matcher.follows is follows and (seen == {0}) is follows


def test_vrr_switched_on_while_the_screen_is_fitted():
    matcher = pace.Matcher()
    matcher.show(list(range(48, 145)), True)
    matcher._go(90, 0.0)
    _, seen = vrr(None, 1000 / 77, matcher=matcher)
    assert matcher.target == 0 and matcher.follows and seen == {90, 0}


def test_vrr_switched_off_while_playing():
    matcher, _ = vrr(list(range(48, 145)), 1000 / 91)
    now = 12.0
    for step in range(900):
        ms = 1000 / 144 * (1 if step % 2 else 2)
        now += ms / 1000
        matcher.add(ms)
        if matcher.decide(now):
            break
    assert not matcher.follows and matcher.target


def test_a_steady_rate_near_the_beat_stays_followed():
    matcher, _ = vrr(list(range(48, 145)), 1000 / 91)
    _, seen = vrr(None, 1000 / 72, matcher=matcher, start=12.0)  # exactly two refreshes per frame
    assert seen == {0} and matcher.follows


def test_without_vrr_it_is_never_taken_for_one():
    matcher = pace.Matcher(list(range(48, 145)))
    vrr(None, 1000 / 91, matcher=matcher)
    assert not matcher.follows and matcher.target


# ---------------------------------------------------------------- frames that come in, but never reach the screen


@pytest.mark.parametrize("generated", [1, 2, 3])
@pytest.mark.parametrize("seed", range(3))
def test_the_screen_catches_up_at_once_if_frames_get_lost(generated, seed):
    """Without the counter this took 7 to 60 seconds, one careful step after the other."""
    game = Game(OLED, False, 0.03, generated=generated, counted=True)
    game.random = random.Random(seed)
    game.play(60, 40)
    game.play(80, 5)
    assert pace.refresh(game.matcher.target, OLED) >= 75
    share, shown = game.play(80, 20)
    assert share >= 0.9 and shown >= 0.95 * 80


@pytest.mark.parametrize("seed", range(5))
def test_few_frames_get_lost(seed):
    game = Game(OLED, False, 0.08, generated=2, counted=True)
    game.random = random.Random(seed)
    game.play(60, 40)
    lost, handed = game.lost, game.handed
    game.play(60, 60)
    assert game.lost - lost <= 0.05 * (game.handed - handed)


@pytest.mark.parametrize("sync", [True, False])
def test_the_performance_overlay_is_not_taken_for_frames(sync):
    """Its pictures wake the same thread. When it is switched on, the counter doubles, but the game is as fast as before."""
    game = Game(OLED, sync, 0.03, counted=True)
    game.play(57, 40)
    for game.overlay in (1, 0, 1):
        game.changes.clear()
        share, shown = game.play(57, 60)
        assert share >= 0.9 and shown >= 0.95 * 57
        assert sum(target == 0 or target > 75 for _, target in game.changes) <= 1  # one look, and then it knows


def handed_in(matcher, shown, incoming, begin, end):
    """So many frames per second reach the screen, and so many come in."""
    for number in range(round((end - begin) * shown)):
        now = begin + number / shown
        matcher.add(1000 / shown)
        if not matcher.counts or now - matcher.counts[-1][0] >= pace.COUNT:
            matcher.count(now, round(incoming * now))
        matcher.decide(now)
    return matcher.target


def test_a_wrong_jump_is_not_repeated_soon():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed = 50, 0.0
    assert handed_in(matcher, 50, 70, 0, 4) in range(67, 72) and matcher.told and matcher.back == 50
    begin = matcher.changed
    assert handed_in(matcher, 50, 50, begin, begin + 5) == 50 and matcher.counter.until > begin + 5
    assert handed_in(matcher, 50, 70, begin + 5, matcher.counter.until - 0.1) == 50


def test_a_moment_with_more_frames_is_no_reason():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.wait = 50, 0.0, pace.LONGEST_WAIT
    assert handed_in(matcher, 50, 52, 0, 20) == 50  # within 5%
    assert handed_in(matcher, 50, 50, 20, 24) == handed_in(matcher, 50, 70, 24, 24.9) == 50  # for less than a second


def test_a_game_that_waits_for_the_screen_is_still_tried_out():
    """It never hands in more frames than the screen takes, so the counter cannot tell that it could be faster."""
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed = 50, 0.0
    target = handed_in(matcher, 50, 70, 0, 4)
    begin = matcher.changed
    assert handed_in(matcher, target, target, begin, begin + 4) > target


def test_two_refreshes_per_frame_lose_nothing():
    """At 41 FPS the screen runs at 82 Hz. More pictures than that come from somewhere else."""
    matcher = pace.Matcher(OLED)
    for more in (45, 60):
        matcher.target, matcher.changed, matcher.wait = 41, 0.0, 100
        assert handed_in(matcher, 41, more, 0, 20) == 41 and matcher.changed == 0  # not even for a moment


def test_a_screen_with_few_refresh_rates():
    """48 come in, and nothing between 45 and 60 Hz exists. So it stays calm."""
    matcher = pace.Matcher([45, 60])
    matcher.target, matcher.changed, matcher.wait = 45, 0.0, pace.LONGEST_WAIT
    assert handed_in(matcher, 45, 48, 0, 20) == 45 and matcher.changed == 0


def test_lost_frames_are_noticed_after_a_long_steady_scene():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.wait = 50, 0.0, 100
    assert handed_in(matcher, 50, 50, 0, 60) == 50
    assert handed_in(matcher, 50, 70, 60, 64) >= 60


def test_the_counter_is_right_again_after_the_overlay():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.wait = 50, 0.0, 100
    assert handed_in(matcher, 50, 100, 0, 20) == 50 and matcher.others > 1.9  # the overlay doubles it
    assert handed_in(matcher, 50, 50, 20, 24) == 50 and matcher.others < 1.05
    assert handed_in(matcher, 50, 56, 24, 27) >= 54


def test_all_the_screen_can_do():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed = 60, 0.0
    handed_in(matcher, 60, 200, 0, 3.6)
    assert matcher.target == 0 and matcher.back == 60


def test_gamescopes_thread_is_found_and_counted(runtime, monkeypatch):  # noqa: F811
    """The fake compositor runs in this process, so a real thread here with that name is found the same way."""
    stop, ready, seen = threading.Event(), threading.Event(), []

    def images():
        Path(f"/proc/self/task/{threading.get_native_id()}/comm").write_text("gamescope_img")
        ready.set()
        while not stop.is_set():
            time.sleep(0.002)

    async def go():
        async with Compositor(runtime, [19.2] * 300) as server:
            server.screen = 1, OLED
            _, writer = await fps.connect(runtime)
            counter = pace._counter(writer)
            writer.close()
            matcher = pace.Matcher()
            monkeypatch.setattr(matcher, "count", lambda now, total: seen.append(total))
            with pytest.raises((EOFError, OSError)):
                await pace.follow(APPID, matcher, runtime)
            return counter

    thread = threading.Thread(target=images)
    monkeypatch.setattr(pace, "COUNT", 0)
    thread.start()
    try:
        assert ready.wait(5)
        counter = asyncio.run(go())
        first = pace._handed_in(counter)
        time.sleep(0.1)
        assert pace._handed_in(counter) - first >= 5
    finally:
        stop.set()
        thread.join()
    assert len(seen) > 100 and seen == sorted(seen) and seen[-1] > seen[0]
    for _ in range(100):  # Linux needs a moment to clean up
        if pace._handed_in(counter) is None:
            return
        time.sleep(0.02)
    pytest.fail("the thread is gone, but not its counter")


def test_it_goes_on_when_the_counter_disappears(runtime, monkeypatch):  # noqa: F811
    """Three good looks, then nothing readable any more. Every frame still gets handled."""
    looks, seen, matcher = iter([10, 20, 30]), [], pace.Matcher()
    monkeypatch.setattr(pace, "COUNT", 0)
    monkeypatch.setattr(pace, "_counter", lambda writer: Path("gone"))
    monkeypatch.setattr(pace, "_handed_in", lambda counter: next(looks, None))
    monkeypatch.setattr(matcher, "count", lambda now, total: seen.append(total))

    async def go():
        async with Compositor(runtime, [19.2] * 60) as server:
            server.screen = 1, OLED
            with pytest.raises((EOFError, OSError)):
                await pace.follow(APPID, matcher, runtime)

    asyncio.run(go())
    assert seen == [10, 20, 30] and len(matcher.recent) >= 60


def test_it_works_without_the_counter(runtime):  # noqa: F811
    """Another compositor, or an older gamescope: then it looks for the right rate step by step."""
    async def go():
        async with Compositor(runtime, [19.2] * 60) as server:
            server.screen = 1, OLED
            _, writer = await fps.connect(runtime)
            assert pace._counter(writer) is None
            matcher = pace.Matcher()
            with pytest.raises((EOFError, OSError)):
                await pace.follow(APPID, matcher, runtime)
            assert len(matcher.recent) >= 60 and not matcher.counts
            writer.close()

    asyncio.run(go())


def test_an_unreadable_counter(tmp_path):
    (tmp_path / "status").write_text("Name:\tx\nnonvoluntary_ctxt_switches:\t5\n")
    assert pace._handed_in(tmp_path / "status") is None and pace._handed_in(tmp_path / "none") is None
    (tmp_path / "status").write_text("Name:\tx\nvoluntary_ctxt_switches:\t7\nnonvoluntary_ctxt_switches:\t5\n")
    assert pace._handed_in(tmp_path / "status") == 7


def test_without_rights_to_the_counter_it_goes_on_without():
    class Denied:
        def get_extra_info(self, name):
            return self

        def getsockopt(self, *args):
            raise PermissionError

    assert pace._counter(Denied()) is None


# ---------------------------------------------------------------- a scene that gets heavier at a bad moment


@pytest.mark.parametrize("sync, generated", [(True, 1), (False, 1), (False, 2)])
def test_a_heavier_scene_right_after_a_slower_screen(sync, generated):
    """It looks as if the slower screen did not help. Up to 1.24, the screen then stayed far too fast, in most games without V-Sync."""
    good = 0
    for seed in range(12):
        game = Game(OLED, sync, 0.08, generated=generated, counted=True)
        game.random = random.Random(seed)
        game.play(75, 30 + 20 * random.Random(seed + 1000).random())
        game.play(58, 8)
        good += game.play(58, 20)[0] >= 0.85
    assert good >= 11


@pytest.mark.parametrize("before", [0.0, 30.0])
def test_a_wrong_count_does_not_leave_the_screen_too_fast(before):
    """The counter is off for a moment on a busy device: 62 instead of 56. The faster screen shows nothing more, so it goes back."""
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.had = 56, 0.0, before
    assert handed_in(matcher, 56, 62, 0, 3.6) == 61
    assert handed_in(matcher, 57, 57, 3.6, 8) == 56
    assert matcher.need == pace.CLOSE


def test_single_wrong_looks_at_the_counter_do_not_matter():
    """Read from real gamescope on a busy server, 57 FPS with V-Sync: 15 per look, and now and then up to 24."""
    matcher, total = pace.Matcher(OLED), 0
    for number, seen in enumerate([15, 14, 15, 24, 15, 14, 20, 15, 14]):
        total += seen
        matcher.count(number / 4, total)
    assert 57 <= matcher._incoming(57) <= 60


def test_a_counter_that_is_often_wrong_gets_ignored_longer():
    matcher, now, jumps = pace.Matcher(OLED), 0.0, []
    matcher.target, matcher.changed = 56, 0.0
    while now < 130:  # always 62 on the counter, and never more than 57 on the screen
        before, shown = matcher.told, min(57, matcher.target)
        handed_in(matcher, shown, 62 if matcher.target == 56 else shown, now, now + 0.5)
        now += 0.5
        if matcher.told and not before:
            jumps.append(now)
    waits = [after - before for before, after in zip(jumps, jumps[1:])]
    assert len(waits) >= 2 and waits[0] >= 12 and waits[1] >= 24 and waits == sorted(waits)


def test_a_try_ends_in_a_much_heavier_scene():
    """Straight to the right rate, not back to the old one first."""
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.back, matcher.changed = 79, 74, 0.0
    now, seen = 0.0, [79]
    while matcher.target not in (57, 58) and now < 10:
        handed_in(matcher, 58, 58, now, now + 0.25)
        now += 0.25
        if matcher.target != seen[-1]:
            seen.append(matcher.target)
    assert len(seen) == 2 and now <= 4


def test_a_heavier_scene_is_not_tolerated_as_uneven_frames():
    """From a run in real gamescope: 40.5 FPS at 42 Hz, one step down to 40, and right then the scene falls to 34."""
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.before, matcher.share = 40, 0.0, 42, 40.5 / 42
    assert handed_in(matcher, 34.2, 34.2, 0, 12) in (34, 35)


def test_slower_helped_or_not():
    def after(shown):
        """30 Hz less than the screen can do brought a new frame in 80% of the refreshes. What now?"""
        matcher = pace.Matcher(OLED)
        matcher.target, matcher.changed, matcher.before, matcher.share = 60, 0.0, 75, 0.8
        return handed_in(matcher, shown, shown, 0, 3.6)

    assert after(50) == 75  # as uneven as before
    assert after(58) in (57, 58)  # much better, so go on
    assert after(37) in (36, 37)  # the scene got heavier


# ---------------------------------------------------------------- SteamOS


def test_the_screen_is_asked_to_change_and_the_fps_never(runtime, monkeypatch):  # noqa: F811
    clock = iter(range(10**9))
    monkeypatch.setattr(pace.time, "monotonic", lambda: next(clock) / 50)
    monkeypatch.setattr(pace, "REPEAT", 1)

    async def go():
        async with Compositor(runtime, [19.2] * 400) as server:
            server.screen = 1 | 2, OLED
            matcher = pace.Matcher()
            with pytest.raises((EOFError, OSError)):
                await pace.follow(APPID, matcher, runtime)
            assert matcher.rates == OLED
            return server

    server = asyncio.run(go())
    assert {target for target, _ in server.targets} >= {51} and server.asked[0] == int(APPID)
    assert all(flags & 2 and flags & 4 for _, flags in server.targets)  # 4: only_change_refresh_rate
    assert {flags & 1 for _, flags in server.targets} == {0, 1}  # the built-in screen and an external one
    asked = [target for target, _ in server.targets[::2]]
    assert any(target and target == again for target, again in zip(asked, asked[1:]))  # Steam may have changed it in between


def test_a_refused_request_is_an_error():
    async def go():
        reader = asyncio.StreamReader()
        reader.feed_data(struct.pack("=III", 1, 12 << 16, 0))  # wl_display.error
        return await fps.read_event(reader)

    with pytest.raises(ConnectionError, match="refused"):
        asyncio.run(go())


def test_the_normal_refresh_rate_comes_back(runtime, monkeypatch):  # noqa: F811
    async def go():
        async with Compositor(runtime, [19.2] * 10**6) as server:
            server.screen = 1, OLED
            matcher = pace.Matcher()
            monkeypatch.setattr(matcher, "decide", lambda now: setattr(matcher, "target", 52))
            task = asyncio.create_task(pace.follow(APPID, matcher, runtime))
            await asyncio.sleep(0.1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.05)
            stopped = list(server.targets)
            server.targets.clear()
            await pace.release(None, runtime)
            await asyncio.sleep(0.05)
            return stopped, server.targets

    stopped, crashed = asyncio.run(go())
    assert [target for target, _ in stopped[-2:]] == [0, 0] and [target for target, _ in crashed] == [0, 0]


# ---------------------------------------------------------------- together


@pytest.fixture
def game(rig, play, monkeypatch):  # noqa: F811
    asyncio.run(play.session(25))
    play.rig, play.even, play.follow, play.log, play.inside = rig, True, None, [], ""

    async def follow(appid, matcher, runtime=None):
        if play.follow:
            raise play.follow
        play.log.append(f"follow {appid}")
        try:
            await asyncio.Event().wait()
        finally:
            play.log.append("normal")

    async def release(steam=None):
        play.log.append("released")
        play.steam = steam

    monkeypatch.setattr(pace, "follow", follow)
    monkeypatch.setattr(pace, "release", release)
    monkeypatch.setattr(detector, "generator", lambda appid: play.inside)
    return play


def record(game):
    return game.rig.engine.store.games[APPID]


def switch(game, on=True):
    return asyncio.run(game.rig.engine.set_pace(APPID, on))


def test_it_starts_at_once_in_the_running_game_and_ends_with_it(game):
    engine = game.rig.engine

    async def go():
        game.rig.running.add(APPID)
        assert (await engine.set_pace(APPID, True))["ok"]
        await asyncio.sleep(0)
        assert game.log == [f"follow {APPID}"] and engine._fitted.exists()
        await engine.set_pace(APPID, False)
        assert game.log[1:] == ["normal"] and not engine._pacing and not engine._fitted.exists()
        await engine.set_pace(APPID, True)
        await asyncio.sleep(0)
        await engine._fit_screen({APPID, "1"})  # two games: whom should the screen follow?
        assert not engine._pacing
        await engine._fit_screen({APPID})
        await asyncio.sleep(0)
        await engine._fit_screen(set())
        assert game.log[-1] == "normal" and not engine._pacing

    asyncio.run(go())


def test_it_goes_on_after_a_problem_and_says_it_once(game):
    engine, said = game.rig.engine, []
    engine._log.info = lambda *args: said.append(args)
    switch(game)
    game.follow = fps.Unavailable("Only in Game Mode")

    async def go():
        for _ in range(4):
            await engine._fit_screen({APPID})
            await asyncio.sleep(0)
        game.follow = None
        await engine._fit_screen({APPID})
        await asyncio.sleep(0)
        assert game.log == [f"follow {APPID}"]
        await engine.release_screen()

    asyncio.run(go())
    assert len(said) == 1


def test_after_a_crash_the_screen_gets_its_normal_rate(game):
    game.rig.engine._fitted.touch()
    asyncio.run(game.rig.engine.release_screen())
    assert game.log == ["released"] and not game.rig.engine._fitted.exists()
    asyncio.run(game.rig.engine.release_screen())
    assert game.log == ["released"]


@pytest.mark.parametrize("pause, looks", [(0, 30), (60, 1)])
def test_the_screen_learns_how_busy_the_graphics_card_is(runtime, monkeypatch, pause, looks):  # noqa: F811
    """Several times a second. Every 5 seconds, as the play test does it, would be too slow for a new scene."""
    matcher, seen = pace.Matcher(), []
    monkeypatch.setattr(detector, "gpu_busy", lambda: 73)
    monkeypatch.setattr(pace, "COUNT", pause)
    monkeypatch.setattr(matcher, "busy", seen.append)

    async def go():
        async with Compositor(runtime, [19.2] * 30) as server:
            server.screen = 1, OLED
            with pytest.raises((EOFError, OSError)):
                await pace.follow(APPID, matcher, runtime)

    asyncio.run(go())
    assert len(seen) >= looks and set(seen) == {73} and (looks > 1 or len(seen) == 1)


def test_a_working_one_is_left_alone(game):
    switch(game)

    async def go():
        await game.rig.engine._fit_screen({APPID})
        first = game.rig.engine._pacing[APPID]
        await asyncio.sleep(0)
        await game.rig.engine._fit_screen({APPID})
        assert game.rig.engine._pacing[APPID] is first and game.log == [f"follow {APPID}"]
        await game.rig.engine.release_screen()

    asyncio.run(go())


@pytest.mark.parametrize("problem", [fps.Unavailable("Only in Game Mode"), ConnectionResetError()])
def test_no_game_mode_after_a_crash_is_fine(game, monkeypatch, problem):
    async def release(steam):
        raise problem

    monkeypatch.setattr(pace, "release", release)
    game.rig.engine._fitted.touch()
    asyncio.run(game.rig.engine.release_screen())
    assert not game.rig.engine._fitted.exists()


@pytest.mark.parametrize("on", [True, False])
def test_the_ai_hears_about_it_only_if_it_is_on(game, on):
    switch(game, on)
    notes = game.rig.engine._notes(APPID, detector.Scan(), patcher.Context())
    assert any("CONSOLE SMOOTHNESS" in note for note in notes) == on


def test_no_limit_is_set_anywhere(game):
    switch(game)
    options = steam(game.rig, "gamemoderun %command%")
    assert "dxgi.syncInterval=1" in options and options.endswith("gamemoderun %command%") and "rate" not in options.lower()
    switch(game, False)
    assert steam(game.rig, options) == "gamemoderun %command%"


@pytest.mark.parametrize("stack", [LSFG, MAKO, OPTIFG])
def test_frame_generators_keep_their_own_v_sync(game, stack):
    record(game)["stack"], record(game)["framegen"] = [stack], 2
    assert switch(game)["ok"] and steam(game.rig, "") == ""


def test_it_works_without_launch_options(game):
    game.rig.engine.settings.driver = False
    assert switch(game)["ok"] and steam(game.rig, "") == "" and record(game)["pace"]
    assert not asyncio.run(game.rig.engine.set_pace("1", True))["ok"]


def test_even_frames_are_not_taken_for_a_limit(game):
    for on, capped in ((False, True), (True, False)):
        switch(game, on)
        record(game)["fps"]["after"] = meter((40, 300 * 40)).saved()
        assert game.rig.engine._capped(record(game)) == capped


def test_frame_generation_is_noticed_while_playing(game):
    async def session(*inside):
        game.rig.running.add(APPID)
        await game.rig.engine._refresh()
        for game.inside in ("", *inside):
            await game.rig.engine.watch_fps()
            await asyncio.sleep(0)
        game.rig.running.clear()
        await game.rig.engine.watch_fps()

    asyncio.run(session("", "FSR", "FSR"))
    assert record(game)["seen_framegen"] == "FSR" and game.rig.engine._multiplier(record(game)) == 2
    asyncio.run(session("FSR", "FSR", "FSR", ""))  # back in the menu at the end
    assert record(game)["seen_framegen"] == "FSR"
    asyncio.run(session("FSR", "", ""))
    assert not record(game)["seen_framegen"] and game.rig.engine._multiplier(record(game)) == 1


@pytest.mark.parametrize("stack, own", [([OPTIFG], False), ([], True)])
def test_optiscalers_frames_are_not_counted_twice(game, monkeypatch, stack, own):
    """It uses the same libraries as the games, so the same threads are seen."""
    monkeypatch.setattr(game.rig.engine, "_stack", lambda *_: stack)
    record(game)["seen_framegen"] = "FSR"
    asyncio.run(game.rig.engine._check_picture(APPID, record(game)))
    assert record(game)["own_framegen"] == own


def test_the_old_limit_is_gone_after_the_update(game):
    record(game).update(pace=True, pace_fps=45, pace_text="Limited to 45", pace_guess=True)
    options = "VKD3D_FRAME_RATE=45 %command%"
    record(game)["driver_set"] = {"asked": ["VKD3D_FRAME_RATE=45"], "added": ["VKD3D_FRAME_RATE=45"], "wrapped": False}

    async def go():
        await game.rig.engine.start()
        await game.rig.engine.stop()

    asyncio.run(go())
    assert record(game)["pace"] and not {"pace_fps", "pace_text", "pace_guess"} & record(game).keys()
    asyncio.run(game.rig.engine._refresh())
    assert "VKD3D_FRAME_RATE" not in steam(game.rig, options)


def test_restore_takes_it_back(game):
    switch(game)
    options = steam(game.rig, "%command%")
    assert asyncio.run(game.rig.engine.restore(APPID))["ok"] and steam(game.rig, options) == "%command%" and not record(game)["pace"]


def test_the_web_is_searched_for_smoothness_too(game, monkeypatch):
    asked = []

    async def research(*args, smooth=False):
        asked.append(smooth)
        return [], []

    monkeypatch.setattr(search, "research", research)
    found = game.rig.engine.installed[APPID]
    asyncio.run(game.rig.engine._research(found, False))
    switch(game)
    asyncio.run(game.rig.engine._research(found, False))
    assert asked == [False, True]
    assert "frame pacing" in search.queries("X", smooth=True)[0] and search.queries("X", smooth=True)[1:] == search.queries("X")


def test_what_the_ai_is_told():
    told = prompt.paced(patcher.Context())
    assert "Search the web also for this game's known fixes against uneven frame pacing" in told and "without a limit of its own" in told and "V-Sync on" in told
    assert "V-Sync" not in prompt.paced(patcher.Context(stack=[MAKO]))  # the rules for these tools say off
