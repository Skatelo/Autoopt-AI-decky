"""Live Check, and Steam's FPS counter: is it really drawn?"""
import asyncio

import pytest
from conftest import APPID
from test_artifacts import meter
from test_clarity import LSFG
from test_engine import play, rig  # noqa: F401
from test_fps import Compositor, runtime  # noqa: F401
from test_pace import game, on, record, steam  # noqa: F401

from autoopt import detector, drivers, fps, pace
from autoopt import engine as engine_module


def process(proc, number, name, environment=(), cmdline=b"x\0"):
    folder = proc / str(number)
    folder.mkdir(parents=True)
    (folder / "comm").write_text(f"{name}\n")
    (folder / "cmdline").write_bytes(cmdline)
    (folder / "environ").write_bytes(b"\0".join(item.encode() for item in environment) + b"\0")


def test_what_the_game_was_started_with(tmp_path):
    process(tmp_path, 10, "steam", ["VKD3D_FRAME_RATE=99"])
    process(tmp_path, 11, "game.exe", [f"SteamAppId={APPID}", "VKD3D_FRAME_RATE=45"])
    process(tmp_path, 12, "other.exe", [f"SteamGameId={APPID}1", "VKD3D_FRAME_RATE=30"])
    (tmp_path / "13").mkdir()
    (tmp_path / "self").mkdir()
    found = detector.game_environment(APPID, tmp_path)
    assert "VKD3D_FRAME_RATE=45" in found and not {"VKD3D_FRAME_RATE=99", "VKD3D_FRAME_RATE=30"} & found
    assert detector.game_environment("1", tmp_path) == set()


def test_the_program_that_draws_the_counter(tmp_path):
    assert detector.fps_counter(tmp_path) == (False, set(), "")
    (tmp_path / "conf").write_text("no_display\n")
    process(tmp_path, 10, "gamescope-wl")
    assert detector.fps_counter(tmp_path) == (True, set(), "")
    process(tmp_path, 11, "mangoapp", [f"MANGOHUD_CONFIGFILE={tmp_path}/conf"])
    assert detector.fps_counter(tmp_path) == (True, {"11"}, "no_display\n")
    (tmp_path / "conf").unlink()
    process(tmp_path, 12, "mangoapp")
    process(tmp_path, 13, "mangoapp", cmdline=b"")  # crashed, not cleaned up yet
    assert detector.fps_counter(tmp_path) == (True, {"11", "12"}, "")


def test_a_reading_needs_no_warm_up(runtime, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fps, "WARMUP_SECONDS", 60)

    async def go(warmup):
        found = fps.Meter()
        async with Compositor(runtime, [22.2] * 60):
            try:
                await fps.measure(APPID, found, 1, runtime, warmup=warmup)
            except fps.Unavailable:
                pass
        return found

    assert round(asyncio.run(go(False)).average) == 45 and not asyncio.run(go(True)).frames


@pytest.mark.parametrize("frames, title, text", [
    ([(45, 130)], "Working", "100% of the frames"), ([(60, 130)], "Not working", "runs faster"), ([(36, 100)], "On, but too heavy here", "does not reach"),
    ([(46, 100), (39, 20)], "On, but uneven here", "only 86%")])
def test_the_words_for_it(frames, title, text):
    found = pace.live(meter(*frames), 45, 90)
    assert found[0] == title and text in found[1] and "45 real FPS" in found[1]


def test_without_a_limit_of_our_own_faster_is_fine():
    assert pace.live(meter((70, 100)), 60, 60)[0] == "Working"


# ---------------------------------------------------------------- Live Check


@pytest.fixture
def now(game, monkeypatch):  # noqa: F811
    """The panel while the game runs. ``started``: what the game's process says it was started with."""
    game.frames, game.started, game.stuck = [(45, 130)], set(), None
    monkeypatch.setattr(engine_module, "LIVE_SECONDS", -1.95)

    async def measure(appid, found, limit, warmup=True):
        assert appid == APPID and not warmup
        if game.stuck:
            raise game.stuck
        found.merge(meter(*game.frames))
        if not game.frames:
            await asyncio.Event().wait()

    monkeypatch.setattr(fps, "measure", measure)
    monkeypatch.setattr(detector, "game_environment", lambda appid: game.started)

    def look():
        game.rig.running.add(APPID)
        return asyncio.run(game.rig.engine.live())

    game.look = look
    return game


STARTED = {"SteamAppId=1", "VKD3D_FRAME_RATE=45", "VKD3D_SWAPCHAIN_LATENCY_FRAMES=2",
           "DXVK_CONFIG=dxgi.syncInterval=1;d3d9.presentInterval=1;dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2;dxgi.maxFrameRate=45;d3d9.maxFrameRate=45"}


def test_nothing_runs(now):
    assert asyncio.run(now.rig.engine.live()) == {}


def test_the_switch_is_off(now):
    now.frames = [(62, 200)]
    found = now.look()
    assert (found["fps"], found["pace"], found["text"]) == ("62 FPS", "Off", "")


def test_it_works(now):
    on(now)
    now.started = STARTED
    found = now.look()
    assert found["fps"] == "45 FPS" and found["pace"] == "Working" and "100%" in found["text"] and found["name"]
    assert "Mode: timer" in found["text"]


def test_it_says_when_frames_are_tied_to_the_screen(now, monkeypatch):
    monkeypatch.setattr(detector, "timed", lambda game, root: True)
    on(now)
    now.started = {item.replace("maxFrameLatency=2", "maxFrameLatency=1") for item in STARTED}
    found = now.look()
    assert found["pace"] == "Working" and "Mode: exact" in found["text"]
    now.started = STARTED  # started before SteamOS or Proton was updated
    assert now.look()["pace"] == "Not active yet"


def test_the_mode_is_left_out_where_it_says_nothing(now):
    on(now)
    now.rig.engine.settings.driver = False  # no launch options of ours, so nothing is known about the queue
    assert now.look()["pace"] == "Working" and "Mode" not in now.look()["text"]
    now.rig.engine.settings.driver = True
    record(now)["pace_fps"], now.frames = 90, [(90, 260)]  # the screen itself is the limit
    steam(now.rig, "")
    found = now.look()
    assert found["pace"] == "Working" and "90 real FPS" in found["text"] and "Mode" not in found["text"]


def test_the_game_runs_since_before_the_switch(now):
    on(now)
    now.started = {"SteamAppId=1"}
    found = now.look()
    assert found["pace"] == "Not active yet" and "start it again" in found["text"]
    now.started = {item.replace("45", "30") for item in STARTED}  # an older limit
    assert now.look()["pace"] == "Not active yet"
    now.started = set()  # cannot be read here: the numbers decide
    assert now.look()["pace"] == "Working"


def test_steam_does_not_have_it_yet(now):
    asyncio.run(now.rig.engine.set_pace(APPID, True))
    now.started = STARTED
    assert now.look()["pace"] == "Not active yet" and "not in Steam yet" in now.look()["text"]


def test_paused_says_why(now):
    record(now).update(pace=True, pace_fps=0, pace_text="Paused: because.")
    assert now.look()["pace"] == "Paused" and "because" in now.look()["text"]


def test_generated_frames_are_told_apart(now):
    record(now)["stack"], record(now)["framegen"] = [LSFG], 2
    on(now)
    now.started = {item.replace("dxgi.syncInterval=1;d3d9.presentInterval=1;", "") for item in STARTED}  # V-Sync stays off for LSFG-VK
    now.frames = [(90, 260)]
    found = now.look()
    assert found["fps"] == "90 FPS, 45 of them real" and found["pace"] == "Working" and "Mode" not in found["text"]


def test_no_numbers(now):
    on(now)
    now.started, now.stuck = STARTED, fps.Unavailable("Update SteamOS")
    found = now.look()
    assert found["fps"] == "FPS unknown" and found["pace"] == "On" and "started with the limit of 45" in found["text"] and "Update SteamOS." in found["text"]
    now.stuck, now.frames = None, []
    assert "no new picture" in now.look()["text"]


def test_a_game_autoopt_never_touched(now):
    now.rig.engine.store.games.clear()
    assert now.look()["pace"] == "Off"


# ---------------------------------------------------------------- the FPS counter


@pytest.fixture
def counter(rig, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine_module, "COUNTER_SECONDS", 0)

    def look(*seen, after=()):
        seen, after, calls = list(seen), list(after), []

        async def run(tool, *arguments):
            calls.append((tool, *arguments))
            seen[:] = after
            return ""

        monkeypatch.setattr(detector, "fps_counter", lambda: seen.pop(0) if len(seen) > 1 else seen[0])
        monkeypatch.setattr(drivers, "run", run)
        return asyncio.run(rig.engine.counter()), calls

    return look


RUNS = (True, {"6", "7"}, "mangoapp_steam\npreset=1\n")


def test_a_healthy_counter_is_left_alone(counter):
    assert counter(RUNS) == ({"ok": True, "message": ""}, [])


def test_a_dead_counter_is_started_again(counter):
    result, calls = counter((True, set(), ""), after=[RUNS])
    assert result["ok"] and calls[-1] == ("systemctl", "--user", "restart", "gamescope-mangoapp.service") and "reset-failed" in calls[0]


def test_a_counter_that_keeps_crashing_is_told(counter):
    result, calls = counter(RUNS, (True, {"8"}, ""), after=[(True, {"9"}, ""), (True, {"10"}, "")])
    assert not result["ok"] and "crashing" in result["message"] and len(calls) == 2


def test_steam_did_not_pass_it_on(counter):
    result, calls = counter((True, {"7"}, "no_display\n"))
    assert result["hidden"] and not result["ok"] and not calls
    assert counter((True, {"7"}, "no_display=0\npreset=1"))[0]["ok"]


def test_one_lasting_program_among_several_is_enough(counter):
    assert counter((True, {"7", "8"}, ""), (True, {"7", "9"}, "")) == ({"ok": True, "message": ""}, [])


def test_desktop_mode(counter):
    result, calls = counter((False, set(), ""))
    assert "only in Game Mode" in result["message"] and not calls
