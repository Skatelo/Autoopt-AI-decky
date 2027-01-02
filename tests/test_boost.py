"""More clock for the graphics card in scenes that are too heavy for Steam's Frame Limit, and only as long as it helps."""
import asyncio
import time
from types import SimpleNamespace

import pytest
from conftest import APPID
from test_drivers import level, tool  # noqa: F401
from test_engine import play, rig  # noqa: F401
from test_pace import OLED, game, record  # noqa: F401

from autoopt import detector, drivers, pace


class Device:
    """A card whose own control gives ``auto`` of its speed, and a processor that reaches ``processor`` FPS, or ``starved`` at the high clock."""

    def __init__(self, auto=0.8, processor=200.0, starved=None, limit=(60, True), by=pace.BOTH, rates=(60,)):
        self.auto, self.processor, self.starved = auto, processor, starved or processor
        self.matcher, self.boost = pace.Matcher(list(rates)), pace.Boost()
        self.matcher.choose(limit, by)
        self.now, self.log, self.shown, self.cap = 0.0, [], 0.0, 60

    def play(self, full, seconds):
        """``full``: the FPS that the card could reach in this scene at its highest clock."""
        high = 0
        for _ in range(int(seconds * 2)):
            on = self.boost.on
            card = full * (1 if on else self.auto)
            self.shown = min(card, self.starved if on else self.processor, self.cap)
            for _ in range(round(self.shown)):
                self.matcher.add(1000 / self.shown)
            self.now += 0.5
            high += self.boost.decide(self.now, self.matcher.latest(1000), self.matcher, 100 * self.shown / card)
            if self.boost.on != on:
                self.log.append((self.now, self.boost.on))
        return high / 2


def test_a_heavy_scene_gets_back_to_the_limit_and_the_clock_goes_down_after_it():
    it = Device()
    assert it.play(100, 20) == 0  # at the limit there is nothing to do
    it.play(65, 10)
    assert it.boost.on and it.shown == 60 and it.log[0][0] <= 22
    it.play(65, 60)
    assert it.boost.on and len(it.log) == 1
    it.play(100, 15)
    assert not it.boost.on and len(it.log) == 2 and it.shown == 60


def test_it_stays_up_while_it_helps_even_if_the_limit_is_out_of_reach():
    it = Device()
    it.play(55, 60)
    assert it.boost.on and it.shown == 55 and len(it.log) == 1


def test_a_clock_that_brings_nothing_is_given_up_ever_longer():
    it = Device(auto=1)
    high = it.play(50, 1800)
    starts = [now for now, on in it.log if on]
    gaps = [later - now for now, later in zip(starts, starts[1:])]
    assert high <= 30 and all(a <= b for a, b in zip(gaps, gaps[1:])) and gaps[0] >= 30 and gaps[-1] <= 620


def test_a_processor_that_needs_the_power_gets_it_back():
    """Seen on a Steam Deck: with the card at its highest clock, the processor became the limit and the game slower."""
    it = Device(processor=53, starved=45)
    high = it.play(60, 600)
    assert not it.boost.on and high <= 30 and it.shown == pytest.approx(48)


@pytest.mark.parametrize("more", [
    {"limit": (0, False)}, {"limit": (60, False)}, {"limit": None}, {"by": pace.GAME},
    {"limit": (90, True), "rates": OLED},  # the highest value: the player limits nothing
])
def test_without_a_limit_to_hold_nothing_happens(more):
    assert Device(**more).play(50, 60) == 0


def test_a_slow_processor_is_no_reason():
    assert Device(processor=45).play(100, 120) == 0


def test_on_a_screen_with_one_rate_the_highest_limit_counts():
    assert Device().matcher.goal == 60 and Device(limit=(40, True), rates=OLED).matcher.goal == 40
    assert Device(by=pace.STEAM).matcher.goal == 60


def test_short_dips_are_left_alone():
    it = Device()
    for _ in range(20):
        it.play(65, 0.5)
        it.play(100, 3)
    assert not it.log


def test_while_the_screen_holds_the_game_back_the_processor_is_not_blamed():
    """At the high clock, the card has time to spare until the screen has come up again."""
    it = Device(rates=OLED, limit=(60, True))
    it.play(62, 1.5)
    assert it.boost.on
    it.matcher._go(50, it.now)
    it.cap = 50
    it.play(62, 30)
    assert it.boost.on and it.boost.proven


def test_it_ends_when_the_load_is_unknown_or_the_limit_goes():
    it = Device()
    it.play(65, 5)
    assert it.boost.on and not it.boost.decide(it.now, 50, it.matcher, None)
    it.play(65, 5)
    assert it.boost.on
    it.matcher.choose((0, False), pace.BOTH)
    assert it.play(65, 1) == 0


def test_no_frames_change_nothing():
    it = Device()
    assert not it.boost.decide(1, 0, it.matcher, 99)
    it.play(65, 5)
    assert all(it.boost.decide(it.now + second, 0, it.matcher, 0) for second in range(5))


def test_it_has_three_seconds_to_prove_itself():
    """The load is an average, and the clock itself needs a moment."""
    it = Device()
    it.play(65, 1.5)
    assert it.boost.on
    assert all(it.boost.decide(it.now + wait, 52, it.matcher, 97) for wait in (0.5, 1.5, 2.5))
    assert not it.boost.decide(it.now + 3.5, 52, it.matcher, 97)


def test_a_small_gain_is_enough_if_it_reaches_the_limit():
    it = Device(auto=0.96)
    it.play(59, 30)
    assert it.boost.on and it.shown == 59


def test_a_short_light_scene_does_not_lower_it():
    it = Device()
    for _ in range(5):
        it.play(65, 10)
        it.play(100, 5)
    assert len(it.log) == 1


def test_after_it_helped_a_failure_counts_as_the_first_one():
    it = Device()
    it.boost.hint.wrong(-1000)
    it.boost.hint.wrong(-1000)
    it.play(65, 10)
    it.play(100, 15)
    assert not it.boost.on and it.boost.hint.pause == pace.BOOST_PAUSE


# ---------------------------------------------------------------- with SteamOS's service


@pytest.fixture
def heavy(game, tool, monkeypatch):  # noqa: F811
    """The running game, 48 FPS at a limit of 60, or ``game.high`` with the high clock. Time runs 25 times as fast."""
    engine = game.rig.engine
    engine.clock, engine._steam, game.high, game.tool = drivers.Clock(str(tool)), (60, True), 60, tool
    record(game)["pace"] = True
    real = asyncio.sleep
    monkeypatch.setattr("autoopt.engine.HOLD_SECONDS", 0.02)
    monkeypatch.setattr("autoopt.engine.time", SimpleNamespace(time=time.time, monotonic=lambda: 25 * time.monotonic()))
    monkeypatch.setattr(detector, "gpu_busy", lambda: 97)

    async def follow(appid, matcher, runtime=None):
        matcher.show([60])
        while True:
            rate = game.high if level(tool) == "high" else 48
            for _ in range(8):
                matcher.add(1000 / rate)
            await real(0.005)

    monkeypatch.setattr(pace, "follow", follow)
    return game


async def until(check, seconds=5):
    for _ in range(int(seconds * 100)):
        if check():
            return
        await asyncio.sleep(0.01)
    assert check()


def test_the_clock_goes_up_in_the_heavy_scene_and_back_when_the_game_ends(heavy):
    engine = heavy.rig.engine

    async def go():
        await engine._fit_screen({APPID})
        await until(lambda: engine._boosted)
        assert level(heavy.tool) == "high" and engine._held.exists()
        assert "raised for this heavy scene, to get back to 60 FPS" in engine._live_pace(APPID, record(heavy))[1]
        await asyncio.sleep(0.3)  # more than the check
        assert engine._boosted
        await engine._fit_screen(set())
        assert level(heavy.tool) == "auto" and not engine._boosted and not engine._held.exists()
        await asyncio.sleep(0.2)
        assert level(heavy.tool) == "auto"

    asyncio.run(go())


def test_a_clock_that_does_not_help_is_put_back_in_the_running_game(heavy):
    engine, heavy.high = heavy.rig.engine, 48

    async def go():
        await engine._fit_screen({APPID})
        await until(lambda: engine._boosted)
        await until(lambda: not engine._boosted)
        await asyncio.sleep(0.1)
        assert level(heavy.tool) == "auto" and not engine._held.exists()
        await engine._fit_screen(set())

    asyncio.run(go())


@pytest.mark.parametrize("reason", ["by hand", "tested", "kept", "driver", "trial", "refused", "unknown"])
def test_when_the_clock_is_left_alone(heavy, reason, monkeypatch):
    engine, said = heavy.rig.engine, []
    engine._log.warning = lambda *args: said.append(args)
    if reason == "by hand":
        (heavy.tool.parent / "level").write_text("manual\n")
    elif reason in ("tested", "kept"):
        record(heavy)["clock"] = {"mode": "auto" if reason == "tested" else "high", "text": ""}
    elif reason == "driver":
        engine.settings.driver = False
    elif reason == "trial":
        engine._trial = object()
    elif reason == "refused":
        (heavy.tool.parent / "refuse").touch()
    else:
        monkeypatch.setattr(detector, "gpu_busy", lambda: None)

    async def go():
        await engine._fit_screen({APPID})
        await asyncio.sleep(0.4)
        assert not engine._boosted and not engine._held.exists()
        await engine._fit_screen(set())

    asyncio.run(go())
    assert level(heavy.tool) == ("manual" if reason == "by hand" else "auto")
    assert not said
    tries = (heavy.tool.parent / "calls").read_text().count("set-") if (heavy.tool.parent / "calls").exists() else 0
    assert tries == (reason == "refused")  # once, and not again and again


def test_given_back_by_something_else_it_is_not_raised_again_at_once(heavy):
    engine = heavy.rig.engine

    async def go():
        await engine._fit_screen({APPID})
        await until(lambda: engine._boosted)
        await engine.release_clock()  # for example because the player switched Tune Graphics Driver off
        await asyncio.sleep(0.3)
        assert not engine._boosted and level(heavy.tool) == "auto"
        await engine._fit_screen(set())

    asyncio.run(go())


def test_the_long_clock_test_waits_for_the_scene_to_end(heavy):
    engine = heavy.rig.engine
    engine._meters[APPID] = None, drivers.SplitMeter(), "after"
    record(heavy)["clock"] = {"mode": "high", "text": ""}
    engine._boosted = True
    asyncio.run(engine._tune_clock(APPID))
    assert engine._clocked == "" and not engine._held.exists()
    engine._boosted = False
    asyncio.run(engine._tune_clock(APPID))
    assert engine._clocked == APPID and level(heavy.tool) == "high"
    engine._meters.clear()


def test_an_error_there_is_logged_and_does_not_stop_the_screen(heavy, monkeypatch):
    engine, said = heavy.rig.engine, []
    engine._log.warning = lambda *args: said.append(args)
    monkeypatch.setattr(detector, "gpu_busy", lambda: 1 / 0)

    async def go():
        await engine._fit_screen({APPID})
        await asyncio.sleep(0.1)
        assert not engine._pacing[APPID][0].done()
        await engine._fit_screen(set())

    asyncio.run(go())
    assert len(said) == 1 and "ZeroDivisionError" in repr(said[0])


@pytest.mark.parametrize("multiplier, rate, goal, told", [(2, 48, 60, True), (0, 48, 60, False), (2, 60, 60, False), (2, 20, 25, False)])
def test_mako_is_named_when_it_could_fill_the_gap(heavy, multiplier, rate, goal, told):
    engine, matcher = heavy.rig.engine, pace.Matcher([60])
    matcher.choose((goal, True), pace.BOTH)
    for _ in range(100):
        matcher.add(1000 / rate)
    engine._pacing[APPID] = None, matcher
    record(heavy)["stack"] = [{"id": "mako", "name": "MAKO", "active": True, "frame_gen": True, "multiplier": multiplier}]
    text = engine._live_pace(APPID, record(heavy))[1]
    assert ("MAKO can fill such gaps: set its Frame Generation Type to Adaptive and Target FPS to 60." in text) == told == ("MAKO" in text)
    engine._pacing.clear()
