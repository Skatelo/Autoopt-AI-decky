"""Console Smoothness: the screen follows the frames, real and generated ones, without any FPS limit."""
import asyncio
import random
import struct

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

    def __init__(self, screen, sync=True, noise=0.0, load=True, generated=1):
        self.matcher, self.sync, self.noise, self.generated = pace.Matcher(screen), sync, noise, generated
        self.now, self.ready, self.shown, self.random, self.load = 0.0, 0.0, 0.0, random.Random(3), load
        self.changes, self.frames, self.asked = [], [], 0.0

    def play(self, rate, seconds):
        """Returns the share of even frames and the FPS on the screen, both for the second half."""
        end, begin, worked = self.now + seconds, self.now, 0.0
        waiting, rows = [], []
        while self.now < end:
            self.now += 1 / pace.refresh(self.matcher.target, self.matcher.rates)
            while self.ready <= self.now and len(waiting) < 2:  # a game works ahead by two frames at most
                waiting.append(self.ready)
                if (len(rows) + len(waiting)) % self.generated == 0:
                    self.work = max(0.3, self.random.gauss(1, self.noise)) / rate
                work = getattr(self, "work", 1 / rate)
                worked += work
                self.ready = max(self.ready, self.now - 1 / 45) + work
            if waiting:
                if not self.sync:
                    del waiting[:-1]  # only the newest one is shown
                waiting.pop(0)
                rows.append((self.now, 1000 * (self.now - self.shown)))
                self.matcher.add(rows[-1][1])
                self.shown = self.now
            if self.load and self.now - self.asked > 5:
                self.matcher.busy(min(100, round(100 * worked / (self.now - self.asked))))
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
def test_very_uneven_frames_do_not_pull_the_screen_down(noise, rate, seed):
    """Until version 1.23.0 the screen went down step by step, and up to a quarter of the frames was never shown."""
    free, game = Game([90], False, noise), Game(OLED, False, noise)
    free.random, game.random = random.Random(seed), random.Random(seed)
    assert game.play(rate, 120)[1] >= 0.82 * free.play(rate, 120)[1]
    assert min(target or 90 for now, target in game.changes if now > 30) >= 0.8 * rate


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
    matcher.busy(90)
    matcher.busy(None)
    matcher.busy(50)
    assert matcher.load == 70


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


def steady(matcher, rate, begin, end):
    """Frames at exactly this rate. Returns the last answer."""
    for number in range(round((end - begin) * rate)):
        matcher.add(1000 / rate)
        matcher.decide(begin + number / rate)
    return matcher.target


def test_less_work_for_the_graphics_card_is_noticed_right_away():
    matcher = pace.Matcher(OLED)
    matcher.target, matcher.changed, matcher.wait, matcher.load, matcher.tried = 50, 0.0, pace.LONGEST_WAIT, 95, 95
    assert steady(matcher, 50, 0, 20) == 50  # the next look is due after 48 seconds
    matcher.load = 95 - pace.LIGHTER + 1
    assert steady(matcher, 50, 20, 25) == 50
    matcher.load = 95 - pace.LIGHTER
    assert steady(matcher, 50, 25, 25.5) > 50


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


def test_the_normal_refresh_rate_comes_back(runtime):  # noqa: F811
    async def go():
        async with Compositor(runtime, [19.2] * 10**6) as server:
            server.screen = 1, OLED
            task = asyncio.create_task(pace.follow(APPID, pace.Matcher(), runtime))
            await asyncio.sleep(0.1)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.05)
            stopped = list(server.targets)
            server.targets.clear()
            await pace.release(runtime)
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

    async def release(runtime=None):
        play.log.append("released")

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


def test_the_screen_learns_how_busy_the_graphics_card_is(game, monkeypatch):
    switch(game)
    monkeypatch.setattr(detector, "gpu_busy", lambda: 73)

    async def go():
        game.rig.running.add(APPID)
        await game.rig.engine.watch_fps()
        load = game.rig.engine._pacing[APPID][1].load
        game.rig.running.clear()
        await game.rig.engine.watch_fps()
        return load

    assert asyncio.run(go()) == 73 and not game.rig.engine._pacing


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
    async def release():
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
    assert "Search the web also for this game's known fixes against uneven frame pacing" in told and "without any limit" in told and "V-Sync on" in told
    assert "V-Sync" not in prompt.paced(patcher.Context(stack=[MAKO]))  # the rules for these tools say off
