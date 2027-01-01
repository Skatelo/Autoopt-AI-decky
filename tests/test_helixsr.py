"""HelixSR 3.4: an upscaler with its own frame generation, 2x to 6x. The log lines follow the format strings in its DLL."""
import asyncio
import os
import time

import pytest
from conftest import APPID
from test_any_tool import EXE
from test_clarity import LSFG
from test_engine import play, rig  # noqa: F401
from test_live import now  # noqa: F401
from test_pace import game, record  # noqa: F401

from autoopt import detector, patcher
from autoopt.patcher import Context

START = "[20:01:02.003] ngx: frame generation reports up to 5 generated frames per real frame\n"
PAUSE, GO_ON = "[20:03:00.000] menu: real frames shown\n", "[20:03:09.000] menu closed: frame generation\n"
INI = "[HelixSR]\nQuickFlow=auto\n[Upscalers]\nDx12Upscaler=auto\n[FrameGen]\nEnabled=auto\nFGInput={}\nFGNvngxReplacement=HelixSR-FG\n"
INSIDE = f"{EXE}/OptiScaler/custom/HelixSR-FG/dlssg"


def frames(count, number=600):
    return "".join(f"[20:02:00.000] fg: HelixSR FG frame {number}: generated frame {one} of {count} (t = {one / (count + 1):.3f})\n" for one in range(1, count + 1))


@pytest.mark.parametrize("text, shown", [
    *((START + frames(count), count + 1) for count in range(1, 6)),
    (START + frames(1) + frames(3, 1200), 4),  # the newest line counts
    (START + frames(3) + frames(1, 1200), 2),
    (START, 1),
    (START + frames(2) + PAUSE, 1),
    (START + frames(2) + PAUSE + GO_ON, 3),
    (START + PAUSE + frames(1), 2),
    ("[20:02:00.000] fg: HelixSR FG frame 1: colour 1280x800 fmt 24 (1 of 4 ), depth\n", 1)])
def test_what_the_log_says(tmp_path, text, shown):
    (tmp_path / "helixsr_fg.log").write_text(text)
    assert detector.helixsr_live([tmp_path]) == shown


def test_the_newest_log_counts_and_an_old_one_says_nothing(tmp_path):
    old, new = tmp_path / "a", tmp_path / "b"
    old.mkdir(), new.mkdir()
    assert detector.helixsr_live([]) == detector.helixsr_live([old, new]) == 0
    (old / "helixsr_fg.log").write_text(frames(4))
    os.utime(old / "helixsr_fg.log", (time.time() - 40,) * 2)  # at 24 FPS it writes every 25 seconds
    (new / "helixsr_fg.log").write_text(frames(1))
    assert detector.helixsr_live([old, new]) == detector.helixsr_live([new, old]) == 2
    (new / "helixsr_fg.log").unlink()
    assert detector.helixsr_live([old, new]) == 5
    os.utime(old / "helixsr_fg.log", (time.time() - 90,) * 2)
    assert detector.helixsr_live([old, new]) == 1


def test_a_long_log_is_read_from_its_end(tmp_path):
    (tmp_path / "helixsr_fg.log").write_text(frames(5) + "[20:02:00.000] sr: x\n" * 20_000 + frames(1) + "[20:02:00.000] sr: x\n" * 1000)
    assert detector.helixsr_live([tmp_path]) == 2


@pytest.mark.parametrize("source, generates", [("auto", False), ("nofg", False), ("nvngxfg", True)])
def test_helixsr_scaler(world, source, generates):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format(source))
    world.write(world.install / EXE / "dxgi.dll", "MZ")
    folder = world.write(world.install / INSIDE / "nvngx_dlssg.dll", "MZ").parent
    stack = world.stack()
    tool = stack["optiscaler"]
    assert set(stack) == {"optiscaler"} and tool["name"] == "HelixSR Scaler (OptiScaler)" and tool["active"] and tool["upscaler"]
    assert (tool["frame_gen"], tool["uses"]) == (generates, "HelixSR frame generation" if generates else "")
    assert folder in detector.helixsr_folders(world.scan())
    context = Context(stack=[tool])
    assert bool(context.framegen_is_input) is generates and not context.external_framegen


def test_plain_optiscaler_keeps_its_name(world):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format("auto").replace("[HelixSR]", "[Other]"))
    assert world.stack()["optiscaler"]["name"] == "OptiScaler"


@pytest.mark.parametrize("marker", ["helixsr-install.json", "HelixSR/helixsr-install.json", "helixsr.dll"])
@pytest.mark.parametrize("generates", [False, True])
def test_helixsr_without_optiscaler(world, marker, generates):
    world.write(world.install / EXE / marker, "{}")
    if generates:
        log = world.write(world.install / EXE / "helixsr-fg/helixsr_fg.log", frames(2)).parent
        assert log in detector.helixsr_folders(world.scan()) and detector.helixsr_live(detector.helixsr_folders(world.scan())) == 3
    stack = world.stack()
    assert set(stack) == {"helixsr"}
    assert (stack["helixsr"]["frame_gen"], stack["helixsr"]["upscaler"], stack["helixsr"]["fg_input"]) == (generates, True, "dlssg" if generates else "")


def test_its_files_are_never_edited(world):
    for name in ("helixsr.ini", "helixsr-install.json", "HelixSR/helixsr.ini", "OptiScaler.ini"):
        world.write(world.install / EXE / name, "[Sharpening]\nSharpener = off\nShadowQuality=1\n")
    assert not any("helixsr" in config.relative.lower() or "optiscaler" in config.relative.lower() for config in world.scan().configs)


# ---------------------------------------------------------------- together


@pytest.fixture
def log(game):  # noqa: F811
    world = game.rig.world
    world.write(world.install / EXE / "OptiScaler.ini", INI.format("nvngxfg"))
    return lambda count: world.write(world.install / INSIDE / "helixsr_fg.log", START + (frames(count) if count else ""))


def test_real_frames_are_counted_with_its_own_number(game, log):  # noqa: F811
    async def go(*looks):
        game.rig.running.add(APPID)
        await game.rig.engine.watch_fps()
        await asyncio.sleep(0)
        for count in looks:
            log(count)
            await game.rig.engine.watch_fps()
            await asyncio.sleep(0)
        game.rig.running.clear()
        await game.rig.engine.watch_fps()

    asyncio.run(go(0, 3, 3))
    assert game.rig.engine._multiplier(record(game)) == 4
    asyncio.run(go(0, 0))
    assert game.rig.engine._multiplier(record(game)) == 1


def test_a_new_session_looks_again(game, log):  # noqa: F811
    """Live Check may have looked before HelixSR was added to the game."""
    game.rig.engine._logs[APPID] = [], [], [6, 6, 6]
    log(1)

    async def go():
        game.rig.running.add(APPID)
        for _ in range(2):
            await game.rig.engine.watch_fps()
            await asyncio.sleep(0)
        game.rig.running.clear()
        await game.rig.engine.watch_fps()

    asyncio.run(go())
    assert game.rig.engine._multiplier(record(game)) == 2


@pytest.mark.parametrize("count, fps, text", [
    (2, "90 FPS, about 30 of them real", "Frame generation found: HelixSR, 3x."), (0, "90 FPS", "adds no frames right now")])
def test_live_check(now, log, count, fps, text):  # noqa: F811
    asyncio.run(now.rig.engine._check_picture(APPID, record(now)))
    now.frames = [(90, 260)]
    log(count)
    found = now.look()
    assert found["fps"] == fps and text in found["text"]


def test_a_second_generator_on_top_is_not_mixed_up(now, log):  # noqa: F811
    asyncio.run(now.rig.engine._check_picture(APPID, record(now)))
    record(now)["stack"] = [*record(now)["stack"], LSFG]
    now.frames = [(90, 260)]
    log(2)
    assert "HelixSR, 3x" not in now.look()["text"]


def test_the_games_frame_generation_stays_on(world):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format("nvngxfg"))
    from test_patcher import edit

    context = Context(stack=list(world.stack().values()), own_framegen=True)
    result = patcher.patch_text("FrameGeneration=1\nMotionBlur=1\n", "a.ini", [edit("FrameGeneration", "0")], context)
    assert "FrameGeneration=1" in result.text and result.rejected
