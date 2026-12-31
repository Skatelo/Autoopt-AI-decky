"""Graphics driver options and the clock test."""
import asyncio
import json
import os

import pytest
from conftest import APPID
from test_engine import GOOD, gemini, rig  # noqa: F401

from autoopt import drivers, fps, patcher

NVIDIA = {"gpu": "NVIDIA GeForce RTX 4070", "drivers": {"NVIDIA driver": "580.95.05"}}
KEEP = "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1"
GL = "__GL_THREADED_OPTIMIZATIONS=1"


# ---------------------------------------------------------------- which options


def test_options_depend_on_the_graphics_card(tmp_path):
    assert drivers.available(NVIDIA, tmp_path) == ["nvidia_keep_shaders", "nvidia_gl_threads"]
    amd = {"gpu": "AMD Custom GPU"}
    assert drivers.available(amd, tmp_path) == []
    major = tmp_path / "class/drm/card0/device/ip_discovery/die/0/GC/0/major"
    major.parent.mkdir(parents=True)
    for generation, expected in (("10", []), ("11", ["amd_ngg_culling"]), ("x", [])):
        major.write_text(generation + "\n")
        assert drivers.available(amd, tmp_path) == expected


def test_only_offered_options_are_taken():
    plan = {"driver": [{"name": n, "reason": "r"} for n in ("nvidia_keep_shaders", "nvidia_keep_shaders", "amd_ngg_culling", "LD_PRELOAD=x")]}
    assert drivers.choose(plan, ["nvidia_keep_shaders"]) == [{"env": KEEP, "name": "Keep compiled shaders", "reason": "r"}]
    assert drivers.choose({}, ["nvidia_keep_shaders"]) == []


def test_damaged_answers_are_ignored():
    text = json.dumps({"edits": [], "summary": "", "sources": [], "driver": ["x", {"name": 3}, {"reason": "r"}, {"name": "ok"}]})
    assert patcher.parse_plan(text)["driver"] == [{"name": "ok", "reason": ""}]
    assert patcher.parse_plan(json.dumps({"edits": [], "driver": "no"}))["driver"] == []


# ---------------------------------------------------------------- launch options


@pytest.mark.parametrize("before, after", [
    ("", f"{KEEP} %command%"),
    ("-novid -dx11", f"{KEEP} %command% -novid -dx11"),
    ("%command%", f"{KEEP} %command%"),
    ("DXVK_HUD=fps mangohud %command% -novid", f"{KEEP} DXVK_HUD=fps mangohud %command% -novid"),
    ("~/.local/bin/mako-run %command%", f"{KEEP} ~/.local/bin/mako-run %command%"),
])
def test_options_go_in_front_and_come_out_without_a_trace(before, after):
    value, added = drivers.add(before, [KEEP])
    assert value == after and added == [KEEP]
    assert drivers.remove(value, added, "%command%" not in before) == before


@pytest.mark.parametrize("current", [
    "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=0 %command%",
    "sleep 1; %command%",
    "a && %command%",
    "X=$(y) %command%",
])
def test_the_players_own_options_win(current):
    assert drivers.add(current, [KEEP]) == (current, [])


def test_removal_keeps_what_the_player_added_later():
    assert drivers.remove(f"{KEEP} PROTON_LOG=1 %command% -x", [KEEP], True) == "PROTON_LOG=1 %command% -x"
    assert drivers.remove(f"{KEEP}0 %command%", [KEEP], False) == f"{KEEP}0 %command%"  # changed by the player


# ---------------------------------------------------------------- in the pipeline


@pytest.fixture
def nvidia(rig):
    rig.engine.hardware.update(NVIDIA)
    rig.hardware.update(NVIDIA)
    rig.versions = NVIDIA["drivers"]
    answer(rig, "nvidia_keep_shaders")
    return rig


def answer(rig, *names):
    reply = gemini(GOOD)
    content = reply["steps"][0]["content"][0]
    content["text"] = json.dumps({**json.loads(content["text"]), "driver": [{"name": name, "reason": "r"} for name in names]})
    rig.web.routes["googleapis"] = reply


def steam(rig, options, takes=True):
    """What src/drivers.ts does."""
    for appid in rig.engine.driver_jobs():
        wanted = rig.engine.driver_options(appid, options)
        options = wanted if takes else options
        asyncio.run(rig.engine.driver_written(appid, options))
    return options


def test_chosen_option_reaches_steam_and_restore_takes_it_out(nvidia):
    record = nvidia.close()
    assert "nvidia_keep_shaders" in nvidia.asked[0]["json_body"]["input"]
    assert [item["env"] for item in record["driver"]] == [KEEP]
    options = steam(nvidia, "-novid")
    assert options == f"{KEEP} %command% -novid" and nvidia.engine.driver_jobs() == []
    nvidia.engine = nvidia.new_engine()  # remembered after a restart
    nvidia.engine.hardware = nvidia.engine._detect()
    assert nvidia.engine.driver_jobs() == []
    result = asyncio.run(nvidia.engine.restore(APPID))
    assert result["ok"] and "driver settings reset" in result["message"]
    assert steam(nvidia, options) == "-novid" and nvidia.engine.driver_jobs() == []


def test_change_that_steam_did_not_take_is_tried_again(nvidia):
    nvidia.close()
    assert steam(nvidia, "", takes=False) == ""
    assert nvidia.engine.driver_jobs() == [APPID]
    assert steam(nvidia, "") == f"{KEEP} %command%"


def test_crash_between_writing_and_confirming_does_not_orphan_the_option(nvidia):
    nvidia.close()
    options = nvidia.engine.driver_options(APPID, "-novid")  # Steam took it, and then everything stopped
    nvidia.engine = nvidia.new_engine()
    nvidia.engine.hardware = nvidia.engine._detect()
    assert steam(nvidia, options) == options
    nvidia.engine.settings.driver = False
    assert steam(nvidia, options) == "-novid"


def test_switch_takes_options_out_and_brings_them_back(nvidia):
    nvidia.close()
    options = steam(nvidia, "")
    nvidia.engine.settings.driver = False
    assert steam(nvidia, options) == ""
    nvidia.engine.settings.driver = True
    assert steam(nvidia, "") == options


def test_nothing_is_offered_on_a_deck_or_when_switched_off(rig):
    rig.close()
    assert "DRIVER OPTIONS for" not in rig.asked[0]["json_body"]["input"]
    assert rig.engine.store.games[APPID]["driver"] == [] and rig.engine.driver_jobs() == []
    rig.engine.hardware.update(NVIDIA)
    asyncio.run(rig.engine._refresh())
    assert rig.engine._options(APPID)
    rig.engine.settings.driver = False
    assert rig.engine._options(APPID) == []


# ---------------------------------------------------------------- clock


TOOL = """#!/bin/sh
echo "$@" >> "{folder}/calls"
case "$1" in
get-gpu-performance-level) echo "GPU performance level: $(cat "{folder}/level")" ;;
set-gpu-performance-level) [ -e "{folder}/refuse" ] && exit 1; echo "$2" > "{folder}/level" ;;
*) exit 2 ;;
esac
"""


@pytest.fixture
def tool(tmp_path):
    folder = tmp_path / "steamos"
    folder.mkdir()
    (folder / "level").write_text("auto\n")
    path = folder / "steamosctl"
    path.write_text(TOOL.format(folder=folder))
    path.chmod(0o755)
    return path


def level(tool):
    return (tool.parent / "level").read_text().strip()


def test_clock_talks_to_steamosctl(tool):
    clock = drivers.Clock(str(tool))
    assert asyncio.run(clock.level()) == "auto"
    assert asyncio.run(clock.set("high")) and level(tool) == "high"
    (tool.parent / "refuse").touch()
    assert not asyncio.run(clock.set("auto"))
    assert asyncio.run(drivers.Clock("/nonexistent/steamosctl").level()) == ""


def test_a_hanging_steamosctl_is_killed(tool, monkeypatch):
    tool.write_text(f'#!/bin/sh\necho $$ > "{tool.parent}/pid"\nexec sleep 60\n')
    wait_for = asyncio.wait_for
    monkeypatch.setattr(asyncio, "wait_for", lambda job, seconds: wait_for(job, 0.5))
    assert asyncio.run(drivers.Clock(str(tool)).level()) == ""
    with pytest.raises(ProcessLookupError):
        os.kill(int((tool.parent / "pid").read_text()), 0)


def test_graphics_card_load_goes_where_the_frames_go():
    meter = drivers.SplitMeter()
    meter.add(10)
    meter.add_load(50)
    trial = drivers.Trial(meter)
    meter.add(10)
    meter.add_load(90)
    assert meter.load == 50 and trial.meter.sink.load == 90


def session(rig, tool, auto, high, ticks=200, hook=None, scene=5, phase="after", uneven=0.3):
    """Play the optimized game: 5 seconds per tick at the FPS that belongs to the current clock."""
    engine = rig.engine
    engine.clock = drivers.Clock(str(tool))
    engine.store.games.setdefault(APPID, {"appid": APPID, "name": "x", "status": "optimized"})

    async def go():
        meter = drivers.SplitMeter()
        idle = asyncio.create_task(asyncio.sleep(3600))
        engine._meters[APPID] = idle, meter, phase
        for tick in range(ticks):
            rate = (high if level(tool) == "high" else auto) * (1 + 0.2 * (tick // scene % 2))  # the scene changes too
            left, number = 5000.0, 0
            while left > 0:
                ms = 1000 / rate * (1 - uneven if number % 2 else 1 + uneven)
                meter.add(ms)
                left, number = left - ms, number + 1
            if hook:
                hook(tick)
            await engine._tune_clock(APPID)
        during = level(tool)
        await engine._stop_measuring(APPID)
        return during, meter

    return asyncio.run(go())


def test_faster_clock_is_kept_only_while_the_game_runs(rig, tool):
    during, meter = session(rig, tool, 40, 48)
    record = rig.engine.store.games[APPID]
    assert record["clock"]["mode"] == "high" and "45 FPS" in record["clock"]["text"] and "53" in record["clock"]["text"]
    assert during == "high" and level(tool) == "auto"
    assert meter.average > 50 and meter.seconds < 560  # the measurement now describes only the clock that is used
    assert rig.engine._driver_changed(record)
    calls = (tool.parent / "calls").read_text().count("set-")
    assert session(rig, tool, 40, 48, ticks=3)[0] == "high"  # next time at once, without a test
    assert (tool.parent / "calls").read_text().count("set-") == calls + 2


@pytest.mark.parametrize("high", [30, 40, 41])
def test_clock_that_does_not_clearly_help_is_dropped(rig, tool, high):
    during, meter = session(rig, tool, 40, high)
    record = rig.engine.store.games[APPID]
    assert record["clock"]["mode"] == "auto" and during == level(tool) == "auto"
    assert 42 < meter.average < 46 and not rig.engine._driver_changed(record)


@pytest.mark.parametrize("length", [4, 8, 12, 16, 20, 24, 32, 40, 64])
def test_changing_scenes_are_not_mistaken_for_a_faster_clock(length):
    for start in range(0, 2 * length, 2):
        trial = drivers.Trial(meter := drivers.SplitMeter())
        tick = start
        while not trial.done:
            ms = 1000 / (40 * (1.4 if tick // length % 2 else 1))
            for _ in range(round(5000 / ms)):
                meter.add(ms)
            trial.tick()
            tick += 1
        assert trial.result() is False, start


@pytest.mark.parametrize("auto", [70, 0])
def test_no_test_at_the_goal_or_with_a_clock_set_by_hand(rig, tool, auto):
    if not auto:
        (tool.parent / "level").write_text("manual\n")
    session(rig, tool, auto or 40, 80)
    assert not rig.engine.store.games[APPID].get("clock")
    assert level(tool) == ("auto" if auto else "manual")


def test_player_changing_the_clock_stops_the_test_and_keeps_their_choice(rig, tool):
    def hook(tick):
        if tick == 45:
            (tool.parent / "level").write_text("manual\n")

    session(rig, tool, 40, 48, hook=hook)
    assert level(tool) == "manual" and not rig.engine.store.games[APPID].get("clock")


def test_steamos_refusing_the_high_clock_ends_the_test(rig, tool):
    (tool.parent / "refuse").touch()

    def hook(tick):
        if "set-" in ((tool.parent / "calls").read_text() if (tool.parent / "calls").exists() else ""):
            assert rig.engine._trial is None  # at once, not a block later

    session(rig, tool, 40, 48, hook=hook)
    assert level(tool) == "auto" and (tool.parent / "calls").read_text().count("set-") == 1
    assert not rig.engine.store.games[APPID].get("clock") and not rig.engine._held.exists()


def test_steamos_refusing_a_clock_that_was_kept_leaves_nothing_behind(rig, tool):
    rig.engine.store.update(APPID, name="x", status="optimized", clock={"mode": "high", "text": ""})
    (tool.parent / "refuse").touch()
    held = []
    session(rig, tool, 40, 48, ticks=3, hook=lambda tick: held.append(rig.engine._held.exists()))
    assert level(tool) == "auto" and held == [False] * 3


def test_steamos_refusing_to_go_back_is_tried_again_at_the_next_chance(rig, tool):
    def hook(tick):
        if level(tool) == "high":
            (tool.parent / "refuse").touch()

    session(rig, tool, 40, 48, hook=hook)
    assert level(tool) == "high" and rig.engine._held.exists()  # stuck, but not forgotten
    (tool.parent / "refuse").unlink()
    asyncio.run(rig.engine.release_clock())
    assert level(tool) == "auto" and not rig.engine._held.exists()


def test_a_test_full_of_pauses_decides_nothing(rig, tool, monkeypatch):
    monkeypatch.setattr(drivers, "MIN_BLOCK_SECONDS", 1000)
    during, _ = session(rig, tool, 40, 48)
    assert during == level(tool) == "auto" and not rig.engine.store.games[APPID].get("clock")


def test_closing_the_game_during_the_test_resets_the_clock(rig, tool):
    for ticks in range(26, 60, 3):
        session(rig, tool, 40, 48, ticks=ticks)
        assert level(tool) == "auto" and rig.engine._trial is None and not rig.engine._held.exists()


def test_crash_with_a_raised_clock_is_cleaned_up_at_the_next_start(rig, tool):
    rig.engine.clock = drivers.Clock(str(tool))
    assert asyncio.run(rig.engine._raise_clock())
    rig.engine = rig.new_engine()
    rig.engine.clock = drivers.Clock("/nonexistent/steamosctl")
    asyncio.run(rig.engine.release_clock())
    assert rig.engine._held.exists()  # not reachable yet: do not forget it
    rig.engine.clock = drivers.Clock(str(tool))
    asyncio.run(rig.engine.release_clock())
    assert level(tool) == "auto" and not rig.engine._held.exists()


def test_a_high_clock_of_the_player_is_never_reset(rig, tool):
    (tool.parent / "level").write_text("high\n")
    session(rig, tool, 40, 48)
    assert level(tool) == "high" and "set-" not in (tool.parent / "calls").read_text()


def test_the_players_clock_beats_an_earlier_result(rig, tool):
    session(rig, tool, 40, 48)
    (tool.parent / "level").write_text("manual\n")
    assert session(rig, tool, 40, 48, ticks=3)[0] == level(tool) == "manual"


def test_no_test_before_optimizing_or_at_a_frame_limit(rig, tool):
    session(rig, tool, 40, 48, phase="before")
    session(rig, tool, 40, 48, uneven=0, scene=1000)
    assert "set-" not in ((tool.parent / "calls").read_text() if (tool.parent / "calls").exists() else "")


def test_a_kept_clock_can_be_restored_without_any_backup(rig):
    rig.engine.store.update(APPID, name="x", status="optimized", clock={"mode": "high", "text": ""})
    asyncio.run(rig.engine._refresh())
    game = lambda: next(item for item in rig.engine.state()["games"] if item["appid"] == APPID)  # noqa: E731
    assert game()["has_backup"]
    assert asyncio.run(rig.engine.restore(APPID)) == {"ok": True, "message": "Driver settings reset"}
    assert not game()["has_backup"]


def run_trial(auto, high):
    """Blocks made of the given frame times in ms."""
    trial = drivers.Trial(meter := drivers.SplitMeter())
    while not trial.done:
        for ms in (high if trial.wanted == "high" else auto) * 3:
            meter.add(ms)
        trial.tick()
    return trial.result()


def test_a_small_gain_or_more_stutter_is_not_worth_it():
    steady = [25] * 200
    assert run_trial(steady, [22] * 200) is True
    assert run_trial(steady, [24.3] * 200) is False  # 3 % faster
    assert run_trial(steady, [20] * 194 + [60] * 6) is False  # faster on average, but it stutters


def test_too_many_pauses_give_no_result():
    trial = drivers.Trial(drivers.SplitMeter())
    while not trial.done:
        trial.tick()
    assert trial.result() is None
