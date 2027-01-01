"""Live Check, and Steam's FPS counter: is it really drawn?"""
import asyncio
import pathlib
import subprocess
import sys

import pytest
from conftest import APPID
from test_artifacts import meter
from test_clarity import LSFG
from test_engine import play, rig  # noqa: F401
from test_fps import Compositor, runtime  # noqa: F401
from test_pace import OLED, game, record, switch  # noqa: F401

from autoopt import detector, drivers, fps
from autoopt import engine as engine_module


def process(proc, number, name, environment=(), cmdline=b"x\0"):
    folder = proc / str(number)
    folder.mkdir(parents=True)
    (folder / "comm").write_text(f"{name}\n")
    (folder / "cmdline").write_bytes(cmdline)
    (folder / "environ").write_bytes(b"\0".join(item.encode() for item in environment) + b"\0")


def thread(proc, number, name):
    folder = proc / str(number) / "task" / f"{number}1"
    folder.mkdir(parents=True)
    (folder / "comm").write_text(f"{name}\n")


@pytest.mark.parametrize("name, found", [
    ("AMD FSR Interpo", "FSR"), ("AMD ML Interpol", "FSR"), ("XeSS-FG Present", "XeSS"), ("dxvk-cs", "")])
def test_frame_generation_inside_the_game_is_seen(tmp_path, name, found):
    process(tmp_path, 10, "other.exe", ["SteamAppId=99"])
    thread(tmp_path, 10, "AMD FSR Interpo")  # another game's
    process(tmp_path, 11, "game.exe", [f"SteamGameId={APPID}"])
    thread(tmp_path, 11, name)
    (tmp_path / "12").mkdir()
    assert detector.generator(APPID, tmp_path) == found


@pytest.mark.skipif(not pathlib.Path("/proc/self/task").exists(), reason="needs Linux")
@pytest.mark.parametrize("name, found", [
    ("AMD FSR Interpolation Thread", "FSR"), ("AMD ML Interpolation Thread", "FSR"), ("XeSS-FG Presenter Thread", "XeSS"), ("AMD FSR Presenter", "")])
def test_frame_generation_is_seen_in_a_real_process(name, found):
    """Linux itself shortens the names that the libraries give their threads."""
    code = """if True:
        import sys, threading
        def work():
            open(f"/proc/self/task/{threading.get_native_id()}/comm", "w").write(sys.argv[1])
            print("ready", flush=True)
            sys.stdin.read()
        threading.Thread(target=work).start()
    """
    with subprocess.Popen([sys.executable, "-c", code, name], env={"SteamAppId": "424242424"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as game:
        assert game.stdout.readline() == b"ready\n"
        assert detector.generator("424242424") == found and detector.generator("424242425") == ""
        game.stdin.close()
    assert detector.generator("424242424") == ""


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


# ---------------------------------------------------------------- Live Check


@pytest.fixture
def now(game, monkeypatch):  # noqa: F811
    """The panel while the game runs."""
    game.frames, game.stuck, game.inside = [(45, 130)], None, ""
    monkeypatch.setattr(engine_module, "LIVE_SECONDS", -1.95)

    async def measure(appid, found, limit, warmup=True):
        assert appid == APPID and not warmup
        if game.stuck:
            raise game.stuck
        found.merge(meter(*game.frames))
        if not game.frames:
            await asyncio.Event().wait()

    monkeypatch.setattr(fps, "measure", measure)
    monkeypatch.setattr(detector, "generator", lambda appid: game.inside)

    def look(screen=(), target=0, frames=(), vrr=False):
        """``frames``: what Console Smoothness has seen so far."""

        async def go():
            game.rig.running.add(APPID)
            await game.rig.engine._fit_screen({APPID})
            for _, matcher in game.rig.engine._pacing.values():
                matcher.show(list(screen), vrr)
                matcher.target = target
                for ms in frames:
                    matcher.add(ms)
            found = await game.rig.engine.live()
            await game.rig.engine.release_screen()
            return found

        return asyncio.run(go())

    game.look = look
    return game


def test_nothing_runs(now):
    assert asyncio.run(now.rig.engine.live()) == {}


def test_the_switch_is_off(now):
    now.frames = [(62, 200)]
    found = now.look()
    assert (found["fps"], found["pace"], found["text"]) == ("62 FPS", "Off", "")


@pytest.mark.parametrize("target, frames, vrr, screen, title, text", [
    (52, [19.2] * 90, False, OLED, "Working", "runs at 52 Hz for 52 FPS, no FPS limit is set. 100%"),
    (41, [24.4] * 90, False, OLED, "Working", "runs at 82 Hz for 41 FPS"),
    (52, [19.2, 38.4] * 45, False, OLED, "Adjusting", "50% of the frames"),
    (0, [50, 90] * 20, False, OLED, "Uneven here", "Lower graphics"),
    (0, [16.7] * 90, False, [60], "Working", "one fixed refresh rate"),
    (0, [16.7, 33.3] * 45, False, [], "Uneven here", "one fixed refresh rate"),
    (0, [19.2] * 90, True, [], "Working", "supports VRR"),
    (0, [], False, OLED, "Looking", "fitting the screen")])
def test_the_words_for_it(now, target, frames, vrr, screen, title, text):
    switch(now)
    found = now.look(screen, target, frames, vrr)
    assert found["pace"] == title and text in found["text"]


@pytest.mark.parametrize("stack, inside, text", [([LSFG], "", "Frame generation found: LSFG-VK"), ([], "FSR", "Frame generation found: FSR")])
def test_generated_frames_are_told_apart(now, stack, inside, text):
    record(now)["stack"], now.inside, now.frames = stack, inside, [(90, 260)]
    if stack:
        record(now)["framegen"] = 2
    found = now.look()
    assert found["fps"] == "90 FPS, about 45 of them real" and text in found["text"]


def test_no_numbers(now):
    now.stuck = fps.Unavailable("Update SteamOS")
    found = now.look()
    assert found["fps"] == "FPS unknown" and "Update SteamOS." in found["text"]
    now.stuck, now.frames = None, []
    assert "no new picture" in now.look()["text"]


def test_why_it_is_not_possible(now):
    switch(now)

    async def go():
        now.rig.running.add(APPID)
        for _ in range(2):
            await now.rig.engine._fit_screen({APPID})
            await asyncio.sleep(0.05)
        await now.rig.engine._fit_screen({APPID})
        return await now.rig.engine.live()

    now.follow = fps.Unavailable("This SteamOS version cannot report FPS yet")
    found = asyncio.run(go())
    assert found["pace"] == "Not possible" and "cannot report FPS yet." in found["text"]


def test_right_after_switching_it_on(now):
    switch(now)

    async def go():
        now.rig.running.add(APPID)
        return await now.rig.engine.live()  # the screen is fitted a few seconds later

    assert asyncio.run(go())["pace"] == "Starting"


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
