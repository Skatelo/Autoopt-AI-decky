"""Apex Neural Rendering tells in its log how many frames it adds. The lines are from real logs in its issue tracker."""
import asyncio
import os
import time

import pytest
from conftest import APPID
from test_any_tool import ANR_ON, EXE, anr
from test_clarity import LSFG
from test_engine import play, rig  # noqa: F401
from test_live import now  # noqa: F401
from test_pace import game, record  # noqa: F401

from autoopt import detector

START = "[12:57:12.224] [info] capabilities: ours, MultiFrameCountMax 5\n"
STOP = "[12:59:02.000] [info] frame generation feature released\n"


def line(clock, real, ours, theirs=0):
    return (f"[{clock}.089] [info] pacing: {real} real frames in 10.0 s, interval median 42.54 p99 47.24 max 61.04 ms, "
            f"0 spikes (0.0/min); evaluates ours {ours} NVIDIA's {theirs}; our evaluate CPU p99 0.923 max 0.971 ms\n")


@pytest.mark.parametrize("text, shown", [
    (START + line("12:58:35", 235, 235), 2),
    (START + line("12:58:45", 228, 342), 2),  # switched to 3x in the middle of these 10 seconds
    (START + line("12:58:55", 200, 594), 4),
    (START + line("12:58:35", 200, 0, 400), 3),  # NVIDIA's frames, through ANR
    (START + line("12:58:35", 235, 235) + line("12:58:45", 230, 460), 3),  # the newest line counts
    (START + line("12:58:35", 300, 0), 1),
    (START + line("12:58:35", 0, 0), 1),
    (START + line("12:58:55", 235, 235) + STOP, 1),
    (START + STOP + line("12:59:20", 235, 235), 2),
    (START + line("12:58:35", 235, 235) + "[12:59:30.000] [info] sr: still here\n", 1),  # only its upscaler goes on
    (START + line("23:59:55", 235, 235) + "[00:00:03.000] [info] sr: still here\n", 2),  # midnight
    (START + line("23:59:55", 235, 235) + "[00:00:40.000] [info] sr: still here\n", 1),
    (START, 1)])
def test_what_the_log_says(tmp_path, text, shown):
    (tmp_path / "nr_fg-20261231-125712.log").write_text(text)
    assert detector.anr_live([tmp_path]) == shown


@pytest.mark.parametrize("names", [("nr_fg-1.log", "anr-2.log"), ("anr-1.log", "nr_fg-2.log")])
def test_the_newest_log_counts_and_an_old_one_says_nothing(tmp_path, names):
    assert detector.anr_live([]) == detector.anr_live([tmp_path]) == 0
    old, new = tmp_path / names[0], tmp_path / names[1]
    old.write_text(line("12:58:35", 200, 600))
    os.utime(old, (time.time() - 20,) * 2)
    new.write_text(line("12:58:35", 200, 200))
    assert detector.anr_live([tmp_path]) == 2
    new.unlink()
    assert detector.anr_live([tmp_path]) == 4
    os.utime(old, (time.time() - 60,) * 2)  # from the last session
    assert detector.anr_live([tmp_path]) == 1


def test_a_long_log_is_read_from_its_end(tmp_path):
    (tmp_path / "nr_fg-1.log").write_text(line("12:00:00", 200, 600) + "[12:58:00.000] [info] x\n" * 20_000 + line("12:58:35", 200, 200))
    assert detector.anr_live([tmp_path]) == 2


def test_where_it_writes(world):
    alone = anr(world).parent
    assert detector.anr_folders(world.scan()) == [alone]
    world.write(world.install / EXE / "OptiScaler.ini", "[FrameGen]\n")
    inside = world.write(world.install / EXE / "OptiScaler/custom/Apex Neural Rendering/dlssg/nr_fg-1.log", line("12:58:35", 200, 400)).parent
    folders = detector.anr_folders(world.scan())
    assert alone in folders and inside in folders and detector.anr_live(folders) == 3
    older = world.write(world.install / EXE / "OptiScaler/custom/Apex Neural Rendering FG/nr_fg-2.log", "").parent  # until V.B20
    assert older in detector.anr_folders(world.scan())


# ---------------------------------------------------------------- together


@pytest.fixture
def log(game):  # noqa: F811
    """ANR in the running game. ``log(200, 400)`` is its next line."""
    world = game.rig.world
    folder = anr(world).parent
    world.launch_options(ANR_ON)

    def write(*numbers):
        world.write(folder / "nr_fg-1.log", START + (line("12:58:35", *numbers) if numbers else ""))

    return write


def session(game, log, *looks):  # noqa: F811
    async def go():
        game.rig.running.add(APPID)
        await game.rig.engine.watch_fps()  # starts measuring
        await asyncio.sleep(0)
        for numbers in looks:
            log(*numbers)
            await game.rig.engine.watch_fps()
            await asyncio.sleep(0)
        game.rig.running.clear()
        await game.rig.engine.watch_fps()

    asyncio.run(go())
    return record(game)["anr"], game.rig.engine._multiplier(record(game))


def test_real_frames_are_counted_with_anrs_own_number(game, log):  # noqa: F811
    assert session(game, log, (), (200, 400), (200, 400)) == (3, 3)  # first the game's menu
    assert game.rig.engine._generated(record(game))
    assert session(game, log, (200, 0), (200, 0)) == (1, 1)  # set up, but switched off
    assert not game.rig.engine._generated(record(game))


def test_the_players_choice_and_other_tools_go_first(game, log):  # noqa: F811
    session(game, log, (200, 400), (200, 400))
    record(game)["framegen"] = 2
    assert game.rig.engine._multiplier(record(game)) == 2
    record(game)["framegen"] = 0
    record(game)["stack"] = [*record(game)["stack"], LSFG]  # its frames come on top, and ANR cannot know them
    assert game.rig.engine._multiplier(record(game)) != 3


@pytest.mark.parametrize("numbers, fps, text", [
    ((200, 400), "90 FPS, about 30 of them real", "Frame generation found: Apex Neural Rendering, 3x."),
    ((200, 0), "90 FPS", "adds no frames right now")])
def test_live_check(now, log, numbers, fps, text):  # noqa: F811
    asyncio.run(now.rig.engine._check_picture(APPID, record(now)))
    now.frames = [(90, 260)]
    log(*numbers)
    found = now.look()
    assert found["fps"] == fps and text in found["text"]
