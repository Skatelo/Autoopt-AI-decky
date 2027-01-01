"""Console Smoothness: a limit the game holds and the screen shows evenly, with a short queue."""
import asyncio
import shlex

import pytest
from conftest import APPID
from test_artifacts import OPTIFG, meter
from test_clarity import LSFG, MAKO
from test_engine import play, rig  # noqa: F401
from test_upgrade import steam

from autoopt import drivers, pace, patcher, prompt


# ---------------------------------------------------------------- the limit


@pytest.mark.parametrize("screen, multiplier, expected", [
    (60, 1, [60, 30]), (90, 1, [90, 45, 30]), (120, 1, [120, 60, 40, 30]), (40, 1, [40]), (90, 2, [45]), (120, 2, [60, 30]), (144, 3, [48]), (165, 1, [165, 55, 33]), (40, 2, []), (60, 3, [])])
def test_only_rates_the_screen_shows_evenly(screen, multiplier, expected):
    assert pace.steps(screen, multiplier) == expected
    assert all(screen % (step * multiplier) == 0 for step in expected)


def test_the_limit_is_what_nearly_every_frame_reaches():
    assert pace.pick(meter((70, 100)), 90) == 45 and pace.pick(meter((95, 100)), 90) == 90
    assert pace.pick(meter((60, 80), (40, 20)), 90) == 30  # 60 on average is not enough, the slow moments count
    assert pace.pick(meter((60, 97), (40, 3)), 90) == 45
    assert pace.pick(meter((20, 100)), 90) == 30 and pace.pick(meter((60, 100)), 40, 2) == 0
    assert pace.on_time(meter((45, 100)), 45) == 1 and pace.on_time(meter(), 45) == 0


def test_the_options_survive_the_shell_and_come_out_again():
    env = pace.options(45, 90)
    assert shlex.split(" ".join(env)) == [
        "DXVK_CONFIG=dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2;dxgi.maxFrameRate=45;d3d9.maxFrameRate=45",
        "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2", "VKD3D_FRAME_RATE=45"]
    text, added = drivers.add("gamemoderun %command% -dx11", env)
    assert added == env and drivers.remove(text, added, False) == "gamemoderun %command% -dx11"
    assert pace.options(90, 90) == ['DXVK_CONFIG="dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2"', "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2"]  # the screen is the limit
    assert "VKD3D_FRAME_RATE=45" in pace.options(45, 90, 2)  # generated frames fill the screen, the real ones still need it


def test_what_the_ai_is_told():
    assert "hold 45" in prompt.paced(45, patcher.Context()) and "V-Sync on" in prompt.paced(45, patcher.Context())
    assert "V-Sync" not in prompt.paced(45, patcher.Context(stack=[MAKO]))  # the rules for these tools say off


# ---------------------------------------------------------------- together


@pytest.fixture
def game(rig, play):  # noqa: F811
    asyncio.run(play.session(25))
    rig.engine.hardware["refresh_hz"] = 90
    play.rig, play.even = rig, True
    return play


def record(game):
    return game.rig.engine.store.games[APPID]


def switch(game, on=True):
    return asyncio.run(game.rig.engine.set_pace(APPID, on))


def session(game, fps, options):
    asyncio.run(game.session(1000 / fps))
    return steam(game.rig, options)


def test_from_the_switch_to_a_held_limit_and_back(game):
    options = steam(game.rig, "gamemoderun %command%")
    assert switch(game)["ok"] and record(game)["pace_fps"] == 0 and "next play test" in record(game)["pace_text"]
    asked = len(game.rig.asked)
    options = session(game, 62, options)
    assert record(game)["pace_fps"] == 45 and "VKD3D_FRAME_RATE=45 gamemoderun %command%" in options
    assert len(game.rig.asked) == asked and "after" not in record(game)["fps"]  # measured with the limit before the AI does anything
    assert game.rig.engine._goal(record(game), 1) == (45, 45)
    options = session(game, 45, options)
    assert "100% of the frames came in time for 45" in record(game)["pace_text"]
    assert len(game.rig.asked) == asked  # held by our own limit: nothing to correct
    assert next(g for g in game.rig.engine.state()["games"] if g["appid"] == APPID)["has_backup"]
    assert switch(game, False)["ok"] and steam(game.rig, options) == "gamemoderun %command%" and not record(game)["pace_text"]


def test_a_known_play_test_is_used_at_once(game):
    session(game, 62, "")
    assert "45 real FPS" in switch(game)["message"] and record(game)["pace_fps"] == 45


def test_too_slow_for_the_limit_lets_the_ai_lower_the_graphics_and_then_goes_down(game):
    switch(game)
    game.even = False
    options = session(game, 64, "")
    asked = len(game.rig.asked)
    options = session(game, 36, options)
    asyncio.run(game.rig.drain())
    assert len(game.rig.asked) == asked + 1 and "CONSOLE SMOOTHNESS" in str(game.rig.asked[-1]) and "hold 45" in str(game.rig.asked[-1])
    record(game).update(tunes=3, fps={})
    options = session(game, 36, options)
    assert record(game)["pace_fps"] == 30 and "VKD3D_FRAME_RATE=30" in options and "=45" not in options
    game.even = True
    session(game, 30, options)
    assert not game.rig.engine._capped(record(game))  # that is our own limit, nothing to remove


def test_a_session_before_steam_had_it_does_not_count(game):
    switch(game)
    asyncio.run(game.session(1000 / 62))
    asyncio.run(game.session(1000 / 62))  # the frontend was not there
    assert record(game)["pace_fps"] == 45 and record(game)["pace"] and "after" not in record(game)["fps"]


def test_a_limit_that_does_nothing_goes_again(game):
    switch(game)
    options = session(game, 62, "")
    assert session(game, 62, options) == "" and not record(game)["pace"] and "did not take hold" in record(game)["pace_text"]


@pytest.mark.parametrize("own", ["sleep 1; %command%", 'DXVK_CONFIG="a=1" VKD3D_SWAPCHAIN_LATENCY_FRAMES=3 VKD3D_FRAME_RATE=50 %command%'])
def test_the_players_own_options_win_and_nothing_repeats(game, own):
    switch(game)
    assert session(game, 62, own) == own and record(game)["pace_fps"] == 45
    assert session(game, 62, own) == own and not record(game)["pace"] and "your own launch options" in record(game)["pace_text"]
    assert record(game)["fps"]["after"]  # the measurement stays


def test_it_lives_next_to_another_driver_option(game, monkeypatch):
    monkeypatch.setattr(drivers, "plain_display", lambda hardware: [drivers.PLAIN_DISPLAY])
    switch(game)
    options = session(game, 62, "%command%")
    asyncio.run(game.rig.engine.set_artifact(APPID, 5))
    options = steam(game.rig, options)
    assert drivers.PLAIN_DISPLAY in options and options.count("DXVK_CONFIG") == 1
    asyncio.run(game.rig.engine.set_artifact(APPID, 0))
    options = steam(game.rig, options)
    assert "DXVK_CONFIG" in options and drivers.PLAIN_DISPLAY not in options


def test_restore_takes_it_back(game):
    switch(game)
    options = session(game, 62, "%command%")
    assert game.rig.engine._driver_changed({"appid": APPID, "pace": True}) and not game.rig.engine._driver_changed({"appid": APPID})
    assert asyncio.run(game.rig.engine.restore(APPID))["ok"] and steam(game.rig, options) == "%command%" and not record(game)["pace"]


def test_where_it_cannot_work(game):
    engine = game.rig.engine
    assert not asyncio.run(engine.set_pace("1", True))["ok"]
    engine.settings.driver = False
    assert "Tune Graphics Driver" in switch(game)["message"]
    engine.settings.driver = True
    record(game)["stack"], record(game)["framegen"] = [OPTIFG], 2
    assert "only with LSFG-VK and MAKO" in switch(game)["message"]
    record(game)["stack"], record(game)["own_framegen"] = [LSFG], True
    assert "only with LSFG-VK and MAKO" in switch(game)["message"]
    record(game)["own_framegen"] = False
    record(game)["stack"], engine.hardware["refresh_hz"] = [LSFG], 40
    assert "40 Hz" in switch(game)["message"] and not record(game).get("pace")


def test_mako_limits_real_frames_itself(game):
    record(game)["stack"], record(game)["framegen"] = [MAKO], 2
    assert switch(game)["ok"]
    asyncio.run(game.rig.engine._check_pace(APPID, record(game), meter((50, 200)), 2))
    assert "Real FPS Limit in MAKO to 45" in record(game)["pace_text"] and game.rig.engine._pace_env(record(game)) == []
    asyncio.run(game.rig.engine._check_pace(APPID, record(game), meter((60, 200)), 2))
    assert "did not take hold" in record(game)["pace_text"] and record(game)["pace"]


def test_another_number_of_frames_picks_again(game):
    switch(game)
    session(game, 62, "")
    asyncio.run(game.rig.engine.set_framegen(APPID, 2))
    assert record(game)["pace"] and record(game)["pace_fps"] == 0
