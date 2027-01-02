"""Console Smoothness and Steam's Frame Limit. gamescope knows only the last request, so each one must also carry what the player set."""
import asyncio
import time

import pytest
from conftest import APPID
from test_artifacts import meter
from test_engine import play, rig  # noqa: F401
from test_fps import Compositor, runtime  # noqa: F401
from test_pace import LCD, OLED, Game, game, record, switch  # noqa: F401

from autoopt import fps as frames
from autoopt import pace

ONLY_REFRESH = 4
FOLLOW, RELEASE = pace.follow, pace.release  # the real ones. ``game`` replaces them


def limited(fps, screen=OLED, by=pace.BOTH, limits=True, **more):
    it = Game(screen, **more)
    it.matcher.choose((fps, limits), by)
    return it


# ---------------------------------------------------------------- both together


@pytest.mark.parametrize("rate", [47, 52, 57])
@pytest.mark.parametrize("sync", [True, False])
def test_below_the_limit_the_screen_follows_the_game(rate, sync):
    alone = limited(60, by=pace.STEAM, sync=sync).play(rate, 60)
    it = limited(60, sync=sync)
    share, shown = it.play(rate, 60)
    assert share >= 0.95 > alone[0] and shown >= 0.95 * rate
    assert all(target <= 60 for _, target in it.changes) and it.matcher.request()[1]  # and the limit was never gone


@pytest.mark.parametrize("fps, screen, hz", [(60, OLED, 60), (45, OLED, 90), (40, OLED, 80), (30, OLED, 90), (40, LCD, 40), (50, LCD, 50)])
def test_a_game_that_reaches_the_limit_stays_there(fps, screen, hz):
    it = limited(fps, screen)
    share, shown = it.play(200, 60)
    assert share == 1 and shown == pytest.approx(fps, abs=0.5) and not it.changes
    assert it.matcher.request() == (fps, True) and it.matcher._hz() == hz
    assert it.matcher.state() == ("Working", f"The screen runs at {hz} Hz for {fps} FPS, within Steam's Frame Limit of {fps}. 100% of the frames stay equally long.")


def test_a_lighter_scene_goes_back_up_to_the_limit_and_not_beyond():
    it = limited(60)
    it.play(48, 40)
    assert it.matcher.target and it.matcher.request()[1]
    assert it.play(200, 60)[1] == pytest.approx(60, abs=0.5) and it.matcher.target == 0
    assert it.matcher.request() == (60, True)


def test_from_several_refreshes_per_frame_it_gets_up_again_too():
    """At 41 FPS the screen runs at 82 Hz. With a limit of 41, Steam's limiter would hold the game there, and nobody would see that it got faster."""
    it = limited(60)
    it.play(41, 40)
    assert it.matcher.target == 41 and it.matcher.request() == (82, True)
    assert it.play(200, 20)[1] == pytest.approx(60, abs=0.5) and it.matcher.target == 0


@pytest.mark.parametrize("limits", [True, False])
@pytest.mark.parametrize("slow", [41, 34, 30, 26])
def test_it_is_above_the_limit_for_a_moment_at_most(slow, limits):
    it = limited(60, limits=limits)
    it.play(slow, 40)
    assert it.matcher._hz() > 60
    begin = it.now
    it.play(200, 10)
    assert it.changes[-1][1] == 0 and it.changes[-1][0] - begin < 0.75  # also the last change: it stays there


def test_a_short_burst_is_not_beyond_the_limit():
    matcher = pace.Matcher(OLED)
    matcher.choose((60, True), pace.BOTH)
    for ms in [1000 / 41] * 41 + [1000 / 82] * 20:  # a quarter of a second
        matcher.add(ms)
    assert not matcher._beyond()
    for ms in [1000 / 62] * 60:  # as uneven as real frames are
        matcher.add(ms)
    assert not matcher._beyond()


def test_a_few_frames_are_not_beyond_the_limit():
    matcher = pace.Matcher(OLED)
    matcher.choose((60, True), pace.BOTH)
    for _ in range(4):
        matcher.add(1000 / 82)
    assert not matcher._beyond()


@pytest.mark.parametrize("generated", [2, 3])
def test_generated_frames_count_towards_the_limit(generated):
    share, shown = limited(60, sync=False, noise=0.03, generated=generated, counted=True).play(50, 90)
    assert share >= 0.9 and 0.93 * 50 <= shown <= 60


def test_the_counter_helps_below_the_limit_too():
    """A game that hands in more than the limiter takes: the screen goes up as far as the limit allows, and not beyond."""
    matcher = pace.Matcher(OLED)
    matcher.choose((60, True), pace.BOTH)
    matcher._go(46, 0.0)
    for step in range(140):
        now = 2 + step / 46
        matcher.add(1000 / 46)
        matcher.count(now, round(75 * now))
        if matcher.decide(now) != 46:
            break
    assert matcher.request() == (60, True) and now < 4.5


def test_all_frames_the_limiter_lets_through_are_no_loss():
    """40 of 80 refreshes bring a frame, because the limiter wants it so. That is not a counter that counts too much."""
    matcher = pace.Matcher(OLED)
    matcher.choose((40, True), pace.BOTH)
    for step in range(9):
        matcher.count(step / 4, round(60 * step / 4))
    assert matcher._incoming(40) == pytest.approx(60, abs=2) and matcher.others == 1


@pytest.mark.parametrize("fps", [90, 120, 0])
def test_the_highest_value_is_no_limit(fps):
    it, free = limited(fps, sync=False, counted=True), Game(OLED, sync=False, counted=True)
    assert it.play(64, 60) == free.play(64, 60) and it.changes == free.changes
    assert it.matcher.request() == (it.matcher.target, False) and "no FPS limit is set." in it.matcher.state()[1]


def test_a_refresh_rate_chosen_in_steam_is_the_upper_end_but_no_limit():
    it = limited(60, limits=False)
    assert it.play(200, 30)[1] == pytest.approx(60, abs=0.5) and it.matcher.request() == (60, False)
    assert it.play(50, 60)[0] >= 0.95 and it.matcher.target < 60 and not it.matcher.request()[1]
    assert "no FPS limit is set." in it.matcher.state()[1]


def test_a_slow_game_may_need_a_faster_screen_than_the_limit():
    """At 32 FPS with a limit of 50, an LCD runs at 50 Hz. Only 60 Hz shows 30 FPS evenly."""
    it = limited(50, LCD)
    alone = limited(50, LCD, by=pace.STEAM).play(32.5, 60)[0]
    assert it.play(32.5, 60)[0] > alone + 0.25 and it.matcher.target == 30 and it.matcher.request() == (60, True)


def test_a_new_limit_does_not_forget_vrr():
    matcher = pace.Matcher()
    matcher.show(OLED, True)
    matcher.choose((60, True), pace.BOTH)
    assert matcher.vrr


def test_vrr_is_left_alone_and_keeps_the_limit():
    matcher = pace.Matcher()
    matcher.choose((60, True), pace.BOTH)
    matcher.show(OLED, True)
    for step in range(300):
        matcher.add(1000 / 53)
        matcher.decide(2 + step / 53)
    assert matcher.follows and matcher.request() == (60, True)


# ---------------------------------------------------------------- only one of them


def test_only_the_game():
    it = limited(40, by=pace.GAME)
    assert it.play(52, 60)[1] >= 0.96 * 52 and it.matcher.request() == (it.matcher.target, False)
    assert "Steam's Frame Limit of 40 is off while you play" in it.matcher.state()[1]


def test_only_the_game_with_a_refresh_rate_set_in_steam():
    it = limited(50, by=pace.GAME, limits=False)
    it.play(64, 60)
    assert it.matcher.target > 60 and "is off while" not in it.matcher.state()[1]  # there was no limit


def test_only_steam():
    it = limited(60, by=pace.STEAM)
    assert it.play(200, 30)[0] == 1 and it.matcher.state()[0] == "Working" and "of 60 sets the pace" in it.matcher.state()[1]
    share, _ = it.play(47, 30)
    assert share < 0.9 and not it.changes and it.matcher.request() == (60, True)
    title, text = it.matcher.state()
    assert title == "Uneven here" and "does not keep up" in text


def test_only_steam_with_a_refresh_rate():
    it = limited(60, by=pace.STEAM, limits=False)
    it.play(200, 30)
    assert it.matcher.request() == (60, False) and "stays at the 60 Hz set in Steam" in it.matcher.state()[1]


@pytest.mark.parametrize("steam, title, text", [
    (None, "Not possible", "does not say"), ((0, False), "Nothing to follow", "off or at its highest"), ((90, True), "Nothing to follow", "off or at its highest"),
])
def test_only_steam_without_a_limit(steam, title, text):
    matcher = pace.Matcher(OLED)
    matcher.choose(steam, pace.STEAM)
    assert matcher.state()[0] == title and text in matcher.state()[1]
    assert matcher.request() == (steam or (0, False))


# ---------------------------------------------------------------- what gamescope is asked


def requests(runtime, monkeypatch, steam, by=pace.BOTH, target=0, later=None, screen=OLED, repeat=10, then=None):  # noqa: F811
    """What gamescope hears while playing, and after the end. Without the second request for the other kind of screen."""
    monkeypatch.setattr(pace, "REPEAT", repeat)

    async def go():
        async with Compositor(runtime, [19.2] * 10**6) as server:
            server.screen = 1, screen
            matcher = pace.Matcher()
            matcher.choose(steam, by)
            monkeypatch.setattr(matcher, "decide", lambda now: setattr(matcher, "target", target))
            task = asyncio.create_task(pace.follow(APPID, matcher, runtime))
            while len(matcher.recent) < 2:  # the first frames are there
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.1)
            if later:
                matcher.choose(*later)
                await asyncio.sleep(0.1)
            if then is not None:  # another screen is plugged in
                monkeypatch.setattr(matcher, "decide", lambda now: setattr(matcher, "target", 0))
                matcher.show(then)
                await asyncio.sleep(0.1)
            playing = len(server.targets)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.05)
            assert not any((one[0], one[1] ^ 1) != two for one, two in zip(server.targets[::2], server.targets[1::2]))
            said = [(fps, not flags & ONLY_REFRESH) for fps, flags in server.targets]
            return said[:playing:2], said[playing::2]

    return asyncio.run(go())


def test_steams_limit_survives(runtime, monkeypatch):  # noqa: F811
    """Until version 1.26, the first request erased it, and so did the end of the game."""
    assert requests(runtime, monkeypatch, (60, True), target=52) == ([(52, True)], [(60, True)])


def test_nothing_is_asked_while_steams_request_is_right(runtime, monkeypatch):  # noqa: F811
    for steam, by in (((60, True), pace.BOTH), ((90, True), pace.BOTH), (None, pace.BOTH), ((60, True), pace.STEAM), ((90, True), pace.GAME), ((60, True), pace.STEAM)):
        assert requests(runtime, monkeypatch, steam, by, repeat=0.01) == ([], []), (steam, by)


def test_a_fixed_screen_keeps_the_limit(runtime, monkeypatch):  # noqa: F811
    assert requests(runtime, monkeypatch, (40, True), screen=[], repeat=0.01) == ([], [])


def test_another_screen_while_playing_keeps_the_limit(runtime, monkeypatch):  # noqa: F811
    for screen in ([], [60], LCD):
        assert requests(runtime, monkeypatch, (40, True), target=39, then=screen)[0] == [(78, True), (40, True)], screen


def test_after_a_crash_gamescope_hears_steams_limit(runtime):  # noqa: F811
    async def go():
        async with Compositor(runtime, [19.2] * 10**6) as server:
            for steam in ((60, True), (50, False), None):
                await pace.release(steam, runtime)
                await asyncio.sleep(0.05)
            return [(fps, not flags & ONLY_REFRESH) for fps, flags in server.targets]

    assert asyncio.run(go())[::2] == [(60, True), (50, False), (0, False)]


def test_only_the_game_lifts_the_limit_and_brings_it_back(runtime, monkeypatch):  # noqa: F811
    playing, after = requests(runtime, monkeypatch, (60, True), pace.GAME, repeat=0.01)
    assert len(playing) > 1 and set(playing + after[:-1]) == {(0, False)}  # again and again, as Steam repeats its own. One may still be on its way at the end
    assert after[-1] == (60, True)


def test_the_highest_value_comes_back_as_steam_had_it(runtime, monkeypatch):  # noqa: F811
    assert requests(runtime, monkeypatch, (90, True), target=52) == ([(52, False)], [(90, True)])


@pytest.mark.parametrize("later, said", [
    (((40, True), pace.BOTH), (52, True)),  # a new limit: Steam has overwritten the request
    (((60, True), pace.STEAM), (60, True)),
    (((60, True), pace.GAME), (52, False)),
])
def test_changes_while_playing(runtime, monkeypatch, later, said):  # noqa: F811
    playing, after = requests(runtime, monkeypatch, (60, True), target=52, later=later)
    assert playing == [(52, True), said] and after == [later[0]]


def test_the_same_again_changes_nothing():
    it = limited(60)
    it.play(50, 30)
    target = it.matcher.target
    it.matcher.choose((60, True), pace.BOTH)
    assert target and it.matcher.target == target
    it.matcher.choose((50, True), pace.BOTH)
    assert it.matcher.target == 0 and it.matcher.rates == OLED


# ---------------------------------------------------------------- the panel


def test_the_choice_and_steams_value_reach_the_running_game(game):  # noqa: F811
    engine = game.rig.engine

    async def go():
        game.rig.running.add(APPID)
        await engine.steam_limit(60, True)
        await engine.set_pace(APPID, True)
        matcher = engine._pacing[APPID][1]
        assert (matcher.steam, matcher.by) == ((60, True), pace.BOTH)
        assert (await engine.set_pace_by(APPID, pace.GAME))["ok"] and matcher.by == pace.GAME
        await engine.steam_limit(40, True)
        assert matcher.steam == (40, True) and matcher.by == pace.GAME
        await engine.steam_limit(-1, False)
        assert matcher.steam is None
        assert not (await engine.set_pace_by(APPID, 3))["ok"] and not (await engine.set_pace_by("1", pace.GAME))["ok"]
        await engine._fit_screen(set())
        await engine._fit_screen({APPID})
        assert engine._pacing[APPID][1].by == pace.GAME  # kept for the next time
        await engine._fit_screen(set())
        game.rig.running.clear()

    asyncio.run(go())
    assert record(game)["pace_by"] == pace.GAME
    asyncio.run(engine.restore(APPID))
    assert not record(game)["pace_by"]


def test_after_a_crash_steams_limit_comes_back_as_soon_as_it_is_known(game):  # noqa: F811
    engine = game.rig.engine
    engine._fitted.touch()

    async def go():
        await engine.release_screen()
        assert game.log[-1] == "released" and game.steam is None
        await engine.steam_limit(-1, False)
        assert game.log.count("released") == 1
        await engine.steam_limit(60, True)
        assert game.log.count("released") == 2 and game.steam == (60, True)
        await engine.steam_limit(50, True)
        assert game.log.count("released") == 2
        engine._fitted.touch()
        await engine.release_screen()
        assert game.steam == (50, True)
        await engine.steam_limit(40, True)
        assert game.log.count("released") == 3

    asyncio.run(go())


@pytest.mark.parametrize("by, target, playing", [(pace.STEAM, 0, (60, True)), (pace.BOTH, 0, (60, True)), (pace.BOTH, 52, (52, True))])
def test_after_a_crash_a_game_that_runs_already_gets_steams_limit_too(game, runtime, monkeypatch, by, target, playing):  # noqa: F811
    """The crash leaves gamescope without the limit. A game that needs no request of its own must not take that for Steam's setting."""
    engine = game.rig.engine
    monkeypatch.setattr(pace, "follow", lambda appid, matcher: FOLLOW(appid, matcher, runtime))
    monkeypatch.setattr(pace, "release", lambda steam: RELEASE(steam, runtime))
    monkeypatch.setattr(pace.Matcher, "decide", lambda self, now: setattr(self, "target", target))
    engine._fitted.touch()

    async def go():
        async with Compositor(runtime, [19.2] * 10**6) as server:
            server.screen = 1, OLED

            def last():
                fps_, flags = server.targets[-1]
                return fps_, not flags & ONLY_REFRESH

            await engine.release_screen()
            game.rig.running.add(APPID)
            await engine.set_pace(APPID, True)
            await engine.set_pace_by(APPID, by)
            while len(engine._pacing[APPID][1].recent) < 2:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert last() == (target, False)
            await engine.steam_limit(60, True)
            await asyncio.sleep(0.1)
            assert last() == playing and not engine._crashed
            await engine._fit_screen(set())
            await asyncio.sleep(0.05)
            assert last() == (60, True)

    asyncio.run(go())


def test_after_a_crash_it_tries_until_gamescope_has_the_limit(game, monkeypatch):  # noqa: F811
    engine, said = game.rig.engine, []
    problems = [None, frames.Unavailable("busy"), ConnectionResetError(), "changed", None]

    async def release(steam):
        said.append(steam)
        problem = problems.pop(0)
        if problem == "changed":
            engine._steam = 50, True  # the player is faster
        elif problem:
            raise problem

    monkeypatch.setattr(pace, "release", release)
    engine._fitted.touch()

    async def go():
        await engine.release_screen()
        await engine.watch_fps()
        assert said == [None]  # not known yet
        await engine.steam_limit(60, True)
        for _ in range(5):
            await engine.watch_fps()

    asyncio.run(go())
    assert said == [None, (60, True), (60, True), (60, True), (50, True)]


def test_a_problem_right_after_the_crash_is_tried_again(game, monkeypatch):  # noqa: F811
    engine, said = game.rig.engine, []

    async def release(steam):
        said.append(steam)
        if len(said) == 1:
            raise frames.Unavailable("busy")

    monkeypatch.setattr(pace, "release", release)

    async def go():
        await engine.steam_limit(60, True)
        engine._fitted.touch()
        await engine.release_screen()
        for _ in range(3):
            await engine.watch_fps()

    asyncio.run(go())
    assert said == [(60, True)] * 2


@pytest.mark.parametrize("fps, limits, known", [(0, False, (0, False)), (999, True, (999, True)), (1000, True, None), (2**32, True, None), (-1, False, None)])
def test_only_sensible_values_from_the_panel_count(game, fps, limits, known):  # noqa: F811
    asyncio.run(game.rig.engine.steam_limit(fps, limits))
    assert game.rig.engine._steam == known


# ---------------------------------------------------------------- two at once


def slow_end(monkeypatch, seen):
    async def follow(appid, matcher):
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)
            seen.append(matcher.steam)

    monkeypatch.setattr(pace, "follow", follow)


def test_a_game_that_ends_hears_a_change_until_the_end(game, monkeypatch):  # noqa: F811
    engine, seen = game.rig.engine, []
    slow_end(monkeypatch, seen)

    async def go():
        game.rig.running.add(APPID)
        await engine.steam_limit(60, True)
        await engine.set_pace(APPID, True)
        await asyncio.sleep(0)
        end = asyncio.create_task(engine._fit_screen(set()))
        await asyncio.sleep(0.01)
        await engine.steam_limit(40, True)
        await end

    asyncio.run(go())
    assert seen == [(40, True)] and not engine._pacing


@pytest.mark.parametrize("end", ["_fit_screen", "release_screen"])
def test_the_mark_for_a_crash_stays_while_a_game_is_followed(game, monkeypatch, end):  # noqa: F811
    engine = game.rig.engine
    slow_end(monkeypatch, [])

    async def go():
        game.rig.running.add(APPID)
        await engine.set_pace(APPID, True)
        await asyncio.sleep(0)
        ending = asyncio.create_task(engine._fit_screen(set()) if end == "_fit_screen" else engine.release_screen())
        await asyncio.sleep(0.01)
        await engine._fit_screen({APPID})  # from the panel, at the same time
        await ending
        assert APPID in engine._pacing and not engine._pacing[APPID][0].done() and engine._fitted.exists()
        await engine.release_screen()

    asyncio.run(go())


class Line:
    closed = False

    def write(self, data):
        if data:
            raise ConnectionResetError

    async def drain(self):
        pass

    def close(self):
        self.closed = True


def test_no_connection_stays_open(monkeypatch):
    lines = []

    async def connect(runtime=None):
        lines.append(Line())
        return None, lines[-1]

    monkeypatch.setattr(pace.fps, "connect", connect)
    monkeypatch.setattr(pace, "_counter", lambda writer: time.sleep(0.1))

    async def go():
        task = asyncio.create_task(FOLLOW(APPID, pace.Matcher()))
        await asyncio.sleep(0.03)  # it looks for the counter
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        with pytest.raises(ConnectionResetError):
            await RELEASE((60, True))

    asyncio.run(go())
    assert [line.closed for line in lines] == [True, True]


# ---------------------------------------------------------------- the play test


@pytest.fixture
def tuned(game, monkeypatch):  # noqa: F811
    """``tuned(38)``: what AutoOpt does after a play test with this many FPS, a little uneven."""
    engine, asked = game.rig.engine, []

    async def enqueue(appid, why):
        asked.append(why)

    monkeypatch.setattr(engine, "enqueue", enqueue)
    monkeypatch.setattr(type(engine.settings), "ready", lambda self: True)
    switch(game)

    def after(fps_, busy=(700, 10), **more):
        asked.clear()
        engine.store.games[APPID].update(
            status="optimized", tuned=True, unused=False, tunes=0, test="",
            fps={"after": {**meter((fps_ - 8, 100), (fps_, 100), (fps_ + 8, 100)).saved(), "busy": list(busy)}}, **more)
        asyncio.run(engine._after_play(APPID))
        return list(asked)

    return after


def test_graphics_are_not_lowered_for_fps_that_the_limit_never_allows(game, tuned):  # noqa: F811
    record(game)["limit"] = 0
    assert tuned(38) == ["tune"]  # too slow, and nothing else explains it
    record(game)["limit"] = 40
    assert tuned(38) == [] and record(game)["test"] == ""
    assert tuned(38, busy=(600, 10)) == []  # the processor is to blame, it seems
    before = dict(record(game))
    assert tuned(38, framegen=2) == []  # the limit counts generated frames too
    record(game).clear()
    record(game).update(before)
    assert tuned(33) == ["tune"]  # the game does not even reach the limit
    switch(game, False)
    assert tuned(38) == ["tune"]  # the limit is from a time when Console Smoothness was on


def test_the_limit_of_the_play_test_is_the_one_while_playing(game):  # noqa: F811
    engine = game.rig.engine

    async def go():
        game.rig.running.add(APPID)
        await engine.steam_limit(40, True)
        await engine.set_pace(APPID, True)
        for by, limit in ((pace.STEAM, 40), (pace.GAME, 0), (pace.BOTH, 40)):
            await engine.set_pace_by(APPID, by)
            await engine.watch_fps()
            assert record(game)["limit"] == limit
        game.rig.running.clear()
        await engine.steam_limit(60, True)  # Steam goes back to the profile of its menu
        await engine.watch_fps()
        assert record(game)["limit"] == 40

    asyncio.run(go())
