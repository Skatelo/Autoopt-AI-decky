"""What MAKO says about itself while a game runs. mako_status.tsv was written by the code of MAKO Renderer 5.9.0."""
import asyncio
import functools
import json
from pathlib import Path

import pytest
from conftest import APPID
from test_clarity import MAKO, MAKO_FILE, _profile, _tips
from test_engine import gemini, play, rig  # noqa: F401
from test_predict import _meter, load, optimized, watched  # noqa: F401

from autoopt import clarity, detector, fps

STATUS = dict(line.split("\t") for line in Path(__file__).with_name("mako_status.tsv").read_text().splitlines())
SHORTCUT = "3000000001"


@pytest.fixture
def live(world, tmp_path, monkeypatch):
    """Puts one of MAKO's records in place, and a game process that belongs to it."""
    proc = tmp_path / "proc"

    def put(case, name="4242-1-frame-generation-1", env=f"SteamAppId={APPID}", **change):
        state = json.loads(STATUS[case])
        for key, value in change.pop("applied", {}).items():
            state["applied"][key] = value
        world.write(proc / "4242/environ", f"HOME=/x\0{env}\0")
        return world.write(world.home / f".config/mako-render/runtime-state/{name}.json", json.dumps({**state, **change}))

    put.read = functools.partial(detector.mako_live, world.home, proc=proc)
    monkeypatch.setattr(detector, "mako_live", lambda home, appid: put.read(appid))
    return put


@pytest.mark.parametrize("case, wanted", [
    ("fixed", {"frame_gen": True, "multiplier": 3, "flow_scale": .8, "ultra": False, "model": "mako-fg"}),
    ("lsfg4", {"multiplier": 3, "light": False, "model": "lsfg-4.0", "hdr_quality": "performance"}),
    ("lsfg3perf", {"light": True, "model": "lsfg-3.1"}), ("adaptive", {"frame_gen": True, "multiplier": 0}),
    ("ultra", {"ultra": True, "light": True}), ("failed", {"frame_gen": False, "problem": 'no "device"'}), ("off", {"frame_gen": False})])
def test_makos_own_words_are_understood(live, case, wanted):
    live(case)
    found = live.read(APPID)
    assert found.items() >= wanted.items() and ("problem" in found) == (case == "failed")
    assert ("light" in found) == (case in ("lsfg4", "lsfg3perf", "ultra"))  # MAKO FG's own mode is not told
    assert "mako_fg_mode" not in found and "fg_motion_boost" not in found  # it does not tell, so nothing is claimed


def test_only_this_games_newest_record_counts(live, world):
    assert live.read(APPID) is None
    live("fixed")
    live("off", "4242-1-frame-generation-2", updated_unix_ms=2000)
    live("fixed", "4242-1-frame-generation-3", updated_unix_ms=1500)
    live("fixed", "4242-1-spatial-scaling-4", updated_unix_ms=9000)
    assert live.read(APPID) == {"frame_gen": False}
    assert live.read("77") is None
    live("fixed", updated_unix_ms=3000, env=f"SteamAppId=0\0SteamGameId={int(SHORTCUT) << 32 | 0x2000000}")
    assert live.read(SHORTCUT)["multiplier"] == 3 and live.read(APPID) is None
    live("fixed", updated_unix_ms=3000, applied={"frame_generation_refresh_threshold": 60})
    assert live.read(APPID)["multiplier"] == 3  # it is active, so it does not pause at this refresh rate


def test_what_counts_as_a_failure(live):
    live("fixed", frame_generation_active=False)  # paused at this refresh rate
    assert live.read(APPID) == {"frame_gen": False}
    live("fixed", phase="failed")  # only the scaling failed
    assert live.read(APPID)["frame_gen"] and "problem" not in live.read(APPID)
    live("off", phase="failed", error="x")  # nobody asked for frames
    assert live.read(APPID) == {"frame_gen": False}


@pytest.mark.parametrize("change", [{"schema_version": 6}, {"pid": 4243}, {"pid": None}, {"applied": {}, "updated_unix_ms": "x"}])
def test_an_unknown_record_is_ignored(live, change):
    path = live("fixed", **change)
    assert live.read(APPID) is None
    for text in ("", "[]", "{", '{"pid": 4242, "applied": 1}'):
        path.write_text(text)
        assert live.read(APPID) is None


# ---------------------------------------------------------------- play tests


def test_the_profile_in_use_decides_not_the_guess(rig, play, live):  # noqa: F811
    file = rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2") + "[profile.handheld]\nmultiplier = 3\n")

    async def go():
        await optimized(rig)
        assert not (await watched(play, 20))["test"]  # which of the two is in use depends on the charger
        live("fixed")
        await watched(play, 20)
        record = await watched(play, 20)
        assert record["test"].startswith("Play test: 17 real FPS") and "Set MAKO to 2x" in record["picture"][0]
        file.with_name("runtime-state").rename(file.with_name("gone"))
        rig.world.write(rig.world.home / ".local/bin/mako-run", "")  # an update of MAKO changes nothing about it
        await optimized(rig)  # remembered while the game is closed
        assert rig.engine.store.games[APPID]["stack"][0]["multiplier"] == 3
        file.write_text(_profile("multiplier = 2"))  # and forgotten when MAKO is set up differently
        await optimized(rig)
        assert rig.engine.store.games[APPID]["stack"][0]["multiplier"] == 2

    asyncio.run(go())


def test_frames_mako_could_not_make_are_not_subtracted(rig, play, live):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))

    async def go():
        await optimized(rig)
        live("failed")
        rig.web.routes["googleapis"] = gemini([])
        await watched(play, 16)
        record = await watched(play, 16)
        assert record["test"].startswith("Play test: 62 FPS on average")  # not 31 real ones
        assert record["picture"] == ['MAKO is on for this game, but made no frames the last time. It says: no "device"']

    asyncio.run(go())


def test_settings_changed_while_playing_fit_no_single_number(rig, play, live):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))

    async def go():
        await optimized(rig)
        engine, play.ms = rig.engine, 20
        rig.running.add(APPID)
        await engine._refresh()
        await engine.watch_fps()
        await asyncio.sleep(0)
        for case in ("fixed", "off", "off"):
            live(case)
            await engine.watch_fps()
        rig.running.clear()
        await engine.watch_fps()
        record = engine.store.games[APPID]
        assert record["stack"][0]["frame_gen"] and record["stack"][0]["multiplier"] == 0 and not record["test"]

    asyncio.run(go())


def test_only_the_measured_part_of_this_session_counts(rig, play, live, monkeypatch):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2", '"other.exe"'))  # not known to be used here

    async def go():
        await optimized(rig)
        engine, gameplay = rig.engine, asyncio.Event()

        async def measure(appid, meter, limit):
            await gameplay.wait()
            while meter.seconds < 300:
                meter.add(20)
            await asyncio.Event().wait()

        monkeypatch.setattr(fps, "measure", measure)
        engine._live[APPID] = {"frame_gen": False}  # left over from an earlier session
        rig.running.add(APPID)
        await engine._refresh()
        await engine.watch_fps()
        live("off")  # a launcher or logo
        await engine.watch_fps()
        gameplay.set()
        await asyncio.sleep(0)
        live("fixed")
        await engine.watch_fps()
        rig.running.clear()
        await engine.watch_fps()
        mako = engine.store.games[APPID]["stack"][0]
        assert mako["active"] and mako["frame_gen"] and mako["multiplier"] == 3

    asyncio.run(go())


# ---------------------------------------------------------------- tips


FG = {**MAKO, "model": "mako-fg", "mako_fg_mode": "balanced", "fg_camera_input": "off", "fg_motion_boost": "off", "hdr_quality": "performance"}


def _spare(busy, **tool):
    return clarity.notes({"stack": [{**FG, **tool}], "fitted": ["MAKO"]}, 2, _meter(60, busy), 120)


@pytest.mark.parametrize("tool, part", [
    ({}, "only 70% busy, so there is room for a cleaner picture. If you see trails when the view turns quickly, set MAKO FG Mode to Quality"),
    ({"mako_fg_mode": "quality"}, "set Camera Control in MAKO to what turns the camera"),
    ({"model": "lsfg-4.0"}, "set HDR Quality to Balanced in MAKO"),
    ({"ultra": True, "light": True, "flow_scale": .5}, "For less ghosting, switch Ultra Performance off in MAKO."),
    ({"flow_scale": .5}, "raise Flow Scale from 50% to 80%")])
def test_makos_own_remedies(tool, part):
    tips = _spare(70, **tool)
    assert len(tips) == 1 and part in tips[0]


def test_no_remedy_that_costs_what_is_not_there():
    assert _spare(85) and not _spare(86) and not _spare(None)
    assert not _spare(70, mako_fg_mode="quality", fg_camera_input="right-stick") and not _spare(70, model="lsfg-3.1", hdr_quality="balanced")
    assert not _spare(70, mako_fg_mode=None) and not _spare(70, model=None) and not _spare(70, id="lsfg", model="lsfg-4.0")


def test_motion_boost_is_a_stopgap_for_too_few_real_frames():
    assert "Motion Boost on Medium" in _tips([FG], 2, 30)[0] and "Motion Boost" not in _tips([{**FG, "fg_motion_boost": "strong"}], 2, 30)[0]
    assert "Motion Boost" not in _tips([{**FG, "model": "lsfg-3.1"}], 2, 30)[0] and "Motion Boost" not in _tips([MAKO], 2, 30)[0]


def test_lsfg_4_has_no_performance_version(world):
    text = 'frame_generation_model = "lossless-scaling"\nlsfg_model = "{}"\nperformance_mode = true'
    for model, light in (("lsfg-4.0", False), ("lsfg-4", False), ("lsfg-3.1", True)):
        world.write(world.home / MAKO_FILE, _profile(text.format(model)))
        assert world.stack()["mako"]["light"] is light
    world.write(world.home / MAKO_FILE, _profile('flow_scale = 0.699999988\nmako_fg_mode = "quality"'))
    mako = world.stack()["mako"]
    assert (mako["flow_scale"], mako["mako_fg_mode"], mako["fg_camera_input"]) == (.7, "quality", "off")
