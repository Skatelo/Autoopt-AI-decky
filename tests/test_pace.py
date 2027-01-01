"""Console Smoothness: a limit the game holds and the screen shows evenly, with a short queue."""
import asyncio
import os
import shlex

import pytest
from conftest import APPID
from test_artifacts import OPTIFG, meter
from test_clarity import LSFG, MAKO
from test_engine import play, rig  # noqa: F401
from test_upgrade import steam

from autoopt import detector, drivers, fps, pace, patcher, prompt, search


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
        "DXVK_CONFIG=dxgi.syncInterval=1;d3d9.presentInterval=1;dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2;dxgi.maxFrameRate=45;d3d9.maxFrameRate=45",
        "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2", "VKD3D_FRAME_RATE=45"]
    text, added = drivers.add("gamemoderun %command% -dx11", env)
    assert added == env and drivers.remove(text, added, False) == "gamemoderun %command% -dx11"
    assert pace.options(90, 90) == ['DXVK_CONFIG="dxgi.syncInterval=1;d3d9.presentInterval=1;dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2"', "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2"]  # the screen is the limit
    assert "VKD3D_FRAME_RATE=45" in pace.options(45, 90, 2)  # generated frames fill the screen, the real ones still need it


def test_the_shortest_queue_only_where_it_was_measured_to_work():
    dxvk, queue, _ = pace.options(45, 90, 1, True)
    assert "dxgi.maxFrameLatency=1;d3d9.maxFrameLatency=1" in dxvk and "dxgi.syncInterval=1" in dxvk
    assert queue == "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2"  # Direct3D 12 falls to 30 FPS with 1
    assert "maxFrameLatency=2" in pace.options(90, 90, 1, True)[0]  # at the full rate there is no time to take turns
    generated = pace.options(45, 90, 2, True)[0]
    assert "maxFrameLatency=2" in generated and "Interval" not in generated  # frame generators ask for V-Sync off


def test_the_web_is_searched_for_smoothness_too(game, monkeypatch):
    asked = []

    async def research(*args, smooth=False):
        asked.append(smooth)
        return [], []

    monkeypatch.setattr(search, "research", research)
    found = game.rig.engine.installed[APPID]
    asyncio.run(game.rig.engine._research(found, False))
    on(game)
    asyncio.run(game.rig.engine._research(found, False))
    assert asked == [False, True]
    assert "frame pacing" in search.queries("X", smooth=True)[0] and search.queries("X", smooth=True)[1:] == search.queries("X")


def test_whether_frames_can_be_tied_to_the_screen(game, tmp_path, monkeypatch):
    engine = game.rig.engine
    layer, found = tmp_path / "layer.so", engine.installed[APPID]
    dxgi = detector.windows_folder(found, engine.steam) / "drive_c/windows/system32/dxgi.dll"
    dxgi.parent.mkdir(parents=True, exist_ok=True)

    def write(path, text, time):
        path.write_bytes(text)
        os.utime(path, (time, time))
        return detector.timed(found, engine.steam, layer)

    assert not write(dxgi, b"..enablePresentTiming..", 1)  # no gamescope
    assert not write(layer, b"past_present_timing", 1)  # SteamOS 3.9
    assert write(layer, b"..VK_EXT_present_timing..", 2)  # SteamOS 3.10
    monkeypatch.setattr(detector.timed, "__defaults__", (layer,))
    assert "dxgi.maxFrameLatency=1" in on(game)
    assert not write(dxgi, b"older Proton", 2)  # noticed without a restart
    assert "dxgi.maxFrameLatency=2" in steam(game.rig, "")
    monkeypatch.setattr(detector, "windows_folder", lambda game, root: None)
    assert detector.timed(found, engine.steam, layer) is False  # never started: no Windows folder yet


def test_what_the_ai_is_told():
    assert "Search the web also for this game's known fixes against uneven frame pacing" in prompt.paced(45, patcher.Context())
    assert "hold 45" in prompt.paced(45, patcher.Context()) and "V-Sync on" in prompt.paced(45, patcher.Context())
    assert "V-Sync" not in prompt.paced(45, patcher.Context(stack=[MAKO]))  # the rules for these tools say off


# ---------------------------------------------------------------- together


@pytest.fixture
def game(rig, play):  # noqa: F811
    asyncio.run(play.session(25))
    rig.engine.hardware["model"] = "deck_oled"
    rig.engine.hardware["refresh_hz"] = 90
    play.rig, play.even = rig, True
    return play


def record(game):
    return game.rig.engine.store.games[APPID]


def switch(game, on=True):
    return asyncio.run(game.rig.engine.set_pace(APPID, on))


def on(game, options=""):
    """The switch, and what the frontend does right after it. No play test."""
    assert switch(game)["ok"]
    return steam(game.rig, options)


def session(game, rate, options):
    asyncio.run(game.session(1000 / rate))
    return steam(game.rig, options)


def test_from_the_switch_to_a_held_limit_and_back(game):
    options = steam(game.rig, "gamemoderun %command%")
    assert "Limited to 45" in switch(game)["message"]
    options, asked = steam(game.rig, options), len(game.rig.asked)
    assert record(game)["pace_text"].startswith("Set in Steam. Limited to 45") and "VKD3D_FRAME_RATE=45 gamemoderun %command%" in options
    assert len(game.rig.asked) == asked and "after" not in record(game)["fps"]  # measured with the limit before the AI does anything
    assert game.rig.engine._goal(record(game), 1) == (45, 45)
    options = session(game, 45, options)
    assert "100% of the frames came in time for 45" in record(game)["pace_text"]
    assert len(game.rig.asked) == asked  # held by our own limit: nothing to correct
    assert next(g for g in game.rig.engine.state()["games"] if g["appid"] == APPID)["has_backup"]
    assert switch(game, False)["ok"] and steam(game.rig, options) == "gamemoderun %command%" and not record(game)["pace_text"]


def test_a_known_play_test_is_used_at_once(game):
    game.rig.engine.hardware["refresh_hz"] = 60
    session(game, 62, "")
    assert "60 real FPS" in switch(game)["message"] and record(game)["pace_fps"] == 60 and not record(game)["pace_guess"]


def test_too_slow_for_the_limit_lets_the_ai_lower_the_graphics_and_then_goes_down(game):
    options = on(game)
    record(game)["pace_guess"] = False
    game.even = False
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
    asyncio.run(game.session(1000 / 62))  # the frontend was not there
    assert record(game)["pace_fps"] == 45 and record(game)["pace"] and "after" not in record(game)["fps"]


def test_a_limit_that_does_nothing_goes_again(game):
    options = on(game)
    assert session(game, 62, options) == "" and not record(game)["pace"] and "did not take hold" in record(game)["pace_text"]


@pytest.mark.parametrize("own", ["sleep 1; %command%", 'DXVK_CONFIG="a=1" VKD3D_SWAPCHAIN_LATENCY_FRAMES=3 VKD3D_FRAME_RATE=50 %command%'])
def test_the_players_own_options_win_and_nothing_repeats(game, own):
    assert on(game, own) == own and not record(game)["pace"] and "your own launch options" in record(game)["pace_text"]
    assert steam(game.rig, own) == own and session(game, 62, own) == own and not record(game)["pace"]


def test_it_lives_next_to_another_driver_option(game, monkeypatch):
    monkeypatch.setattr(drivers, "plain_display", lambda hardware: [drivers.PLAIN_DISPLAY])
    options = on(game, "%command%")
    asyncio.run(game.rig.engine.set_artifact(APPID, 5))
    options = steam(game.rig, options)
    assert drivers.PLAIN_DISPLAY in options and options.count("DXVK_CONFIG") == 1 and record(game)["pace_text"].count("Set in Steam.") == 1
    asyncio.run(game.rig.engine.set_artifact(APPID, 0))
    options = steam(game.rig, options)
    assert "DXVK_CONFIG" in options and drivers.PLAIN_DISPLAY not in options


def test_restore_takes_it_back(game):
    options = on(game, "%command%")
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
    assert "Real FPS Limit in MAKO to 45" in record(game)["pace_text"] and game.rig.engine._pace_env(record(game)) == []
    asyncio.run(game.rig.engine._check_pace(APPID, record(game), meter((60, 200)), 2))
    assert "did not take hold" in record(game)["pace_text"] and record(game)["pace"]


def test_another_number_of_frames_picks_again(game):
    on(game)
    asyncio.run(game.rig.engine.set_framegen(APPID, 2))  # not known which tool does it: not possible
    assert record(game)["pace"] and record(game)["pace_fps"] == 0 and "Paused" in record(game)["pace_text"] and not steam(game.rig, "")
    asyncio.run(game.rig.engine.set_framegen(APPID, 1))
    assert record(game)["pace_fps"] == 45


# ---------------------------------------------------------------- without a play test


def load(busy, *frames):
    found = meter(*frames)
    found.busy = [busy, 1]
    return found


def test_the_limit_to_begin_with():
    nothing = meter()
    assert [pace.start(nothing, screen, 1, True) for screen in (90, 60, 40)] == [45, 30, 40]
    assert [pace.start(nothing, screen) for screen in (60, 120, 144, 165)] == [60, 60, 48, 55]
    assert pace.start(nothing, 90, 2, True) == 45 and pace.start(nothing, 40, 2) == 0
    assert pace.start(meter((62, 200)), 60, 1, True) == 60  # it was that fast even before it was optimized
    assert pace.start(meter((25, 200)), 90, 1, True) == 45 and pace.start(meter((62, 60)), 60, 1, True) == 30  # too short to count


def test_the_first_play_test_corrects_it():
    assert pace.better(load(95, (45, 100)), 45, 90) == 45 and pace.better(meter((45, 100)), 45, 90) == 45
    assert pace.better(load(40, (45, 100)), 45, 90) == 90 and pace.better(load(41, (45, 100)), 45, 90) == 45
    assert pace.better(load(50, (30, 100)), 30, 120) == 40  # as high as fits, not one step at a time
    assert pace.better(load(99, (36, 100)), 45, 90) == 30


def test_it_goes_down_after_one_play_test_and_stays(game):
    options = session(game, 36, on(game))
    assert record(game)["pace_fps"] == 30 and "VKD3D_FRAME_RATE=30" in options
    session(game, 30, options)
    assert record(game)["pace_fps"] == 30 and "100% of the frames" in record(game)["pace_text"]


def test_a_game_whose_files_were_not_changed_gets_it_too(game):
    record(game).update(tuned=False, changes=[], status="advice", fps={})
    options = on(game)
    assert "VKD3D_FRAME_RATE=45" in options
    options = session(game, 45, options)
    assert "100% of the frames" in record(game)["pace_text"] and not record(game)["pace_guess"]
    assert not record(game).get("test")  # AutoOpt changed nothing, so there is nothing of its own to judge
    asyncio.run(game.rig.engine.watch_installs())
    assert record(game)["fps"] and "100% of the frames" in record(game)["pace_text"]  # a look at the library starts nothing anew
    record(game)["fps"] = {}
    session(game, 36, options)
    assert record(game)["pace_fps"] == 30  # nothing the AI could lower


def test_it_works_where_fps_cannot_be_measured(game):
    game.problem = fps.Unavailable("no")
    options = session(game, 45, on(game))
    assert "VKD3D_FRAME_RATE=45" in options and record(game)["pace_fps"] == 45


def test_a_switch_left_on_by_1_20_0_starts_working_by_itself(game):
    record(game).update(pace=True, pace_fps=0, pace_text="Console Smoothness picks the FPS limit after the next play test.", fps={})
    asyncio.run(game.rig.engine.watch_installs())
    assert "VKD3D_FRAME_RATE=45" in steam(game.rig) and "next play test" not in record(game)["pace_text"]


def test_it_comes_back_when_the_driver_switch_does(game):
    record(game).update(pace=True, pace_fps=0, pace_text="")
    game.rig.engine.settings.driver = False
    asyncio.run(game.rig.engine.watch_installs())
    assert "Paused: Switch on Tune Graphics Driver" in record(game)["pace_text"]
    told = len(game.rig.events)
    asyncio.run(game.rig.engine.watch_installs())
    assert len(game.rig.events) == told  # says it once
    game.rig.engine.settings.driver = True
    asyncio.run(game.rig.engine.watch_installs())
    assert record(game)["pace_fps"] == 45
