"""The player says what looks wrong, and AutoOpt does what helps against that."""
import asyncio
import functools

import pytest
from conftest import APPID
from test_clarity import LSFG, MAKO
from test_engine import gemini, play, rig  # noqa: F401
from test_upgrade import steam

from autoopt import clarity, drivers, fps, patcher, prompt
from autoopt.clarity import OUTLINES, SHIMMER, SPECKLES, TEXT, WARPING

OPTI = {"id": "optiscaler", "name": "OptiScaler", "active": True, "frame_gen": False, "upscaler": True, "fg_input": "", "swaps": True}
OPTIFG = {**OPTI, "frame_gen": True, "fg_input": "upscaler", "hudfix": True}


def meter(*blocks):
    """(FPS, seconds) after each other."""
    found = fps.Meter()
    for rate, seconds in blocks:
        for _ in range(rate * seconds):
            found.add(1000 / rate)
    return found


def tips(kind, *stack, multiplier=2, options="", **record):
    return " ".join(clarity.remedies({"artifact": kind, "stack": list(stack), **record}, multiplier, options))


# ---------------------------------------------------------------- tips


def test_nothing_wrong_means_no_tips():
    for stack in ((), (MAKO,), (OPTIFG,), (LSFG,)):
        assert not tips(0, *stack, multiplier=3, has_framegen=True, upgradable="fsr4", upgrade_choice=1)


@pytest.mark.parametrize("uses, told", [("FSR 3/4", True), ("", True), ("XeSS", False), ("DLSS", False)])
def test_flicker_with_optiscaler(uses, told):
    assert ("Non-Linear sRGB" in tips(SHIMMER, {**OPTI, "uses": uses})) == told
    assert not told or "adds ghosting" in tips(SHIMMER, {**OPTI, "uses": uses})  # the price is said
    assert not tips(SHIMMER, {**OPTI, "active": False})


@pytest.mark.parametrize("record, told", [
    ({"upgrade_choice": 1}, True), ({"upgrade_choice": 3}, True), ({"upgrade": {"mode": "kept"}}, True), ({"upgrade": {"mode": "new"}}, True),
    ({"upgrade_choice": 2}, False), ({}, False)])
def test_flicker_that_came_with_fsr_4(record, told):
    assert ("set FSR 4 to Off" in tips(SHIMMER, upgradable="fsr4", **record)) == told
    assert not tips(SHIMMER, upgradable="dlss", **record)


def test_every_place_that_sharpens_is_named():
    both = tips(OUTLINES, OPTI, MAKO)
    assert "OptiScaler" in both and "MAKO" in both and "Performance tab" in both
    assert "MAKO" not in tips(OUTLINES) and "Performance tab" in tips(OUTLINES)


def test_smeared_text():
    assert "its own frame generation" in tips(TEXT, LSFG, has_framegen=True) and "its own" not in tips(TEXT, LSFG)
    assert "HUDFix Limit" in tips(TEXT, OPTIFG) and "HUDFix Limit" not in tips(TEXT, {**OPTIFG, "hudfix": False})  # notes() says: on first
    assert "MAKO FG" in tips(TEXT, {**MAKO, "model": "lsfg-3.1"}) and "MAKO FG" not in tips(TEXT, {**MAKO, "model": "mako-fg"})
    assert "2x guesses" in tips(TEXT, LSFG, multiplier=3) and "2x guesses" not in tips(TEXT, LSFG)
    assert "cleanest without" in tips(TEXT, LSFG) and "found no frame generation" in tips(TEXT, multiplier=1) and "HUDFix" not in tips(TEXT, OPTIFG, multiplier=1)


def test_xess_frames_need_borderless(world):
    ini = world.write(world.install / "OptiScaler.ini", "[FrameGen]\nFGInput=dlssg\nFGOutput=XeFG\n")
    found = world.stack()["optiscaler"]
    assert "Borderless" in tips(WARPING, found) and "Borderless" in tips(TEXT, found) and "Borderless" not in tips(SHIMMER, found)
    for text in ("FGInput=dlssg\nFGOutput=fsrfg", "FGInput=nofg\nFGOutput=xefg"):
        ini.write_text(f"[FrameGen]\n{text}\n")
        assert "Borderless" not in tips(WARPING, world.stack()["optiscaler"])


def test_coloured_dots():
    assert "next start" in tips(SPECKLES, options="on") and "nodisplaydcc" in tips(SPECKLES, options="kept")
    assert "Gamescope WSI" in tips(SPECKLES, MAKO) and "no driver option" not in tips(SPECKLES, MAKO)
    assert "no driver option" in tips(SPECKLES) and "no driver option" not in tips(SPECKLES, options="on")


def noted(real, tool=MAKO, multiplier=2, screen=90, **record):
    return " ".join(clarity.notes({"stack": [tool], "fitted": [tool["name"]], **record}, multiplier, real, screen))


def test_uneven_real_frames_get_a_limit():
    uneven, even = meter((42, 100), (50, 100), (60, 100), (15, 40)), meter((42, 100), (50, 100), (60, 100))
    assert "unevenly" in noted(uneven) and "Real FPS Limit in MAKO to 40" in noted(uneven)
    assert "unevenly" not in noted(even) and "unevenly" not in noted(uneven, multiplier=1)
    assert "Steam menu to 80" in noted(uneven, LSFG)  # Steam counts the generated frames too
    assert "to 30" in noted(uneven, screen=60) and "to 30" in noted(meter((28, 100), (34, 100), (42, 100), (9, 60)))  # room for 30, and never below
    assert "unevenly" not in noted(meter((50, 1000), (10, 60)))  # already held: a limit is there


def test_warped_edges_ask_for_more_than_usual():
    fg = {**MAKO, "model": "mako-fg", "mako_fg_mode": "balanced", "fg_camera_input": "off"}
    real = meter((45, 300))
    assert "set 3x to 2x" in noted(real, fg, 3, artifact=WARPING) and "set 3x" not in noted(real, fg, 3)
    assert "set 3x" not in noted(meter((60, 300)), fg, 3, screen=180, artifact=WARPING)  # enough real frames for it
    assert "Mode to Quality" in noted(real, fg, artifact=WARPING) and "Mode to Quality" not in noted(real, fg)
    assert "Mode to Quality" not in noted(real, {**fg, "mako_fg_mode": "quality"}, artifact=WARPING)


# ---------------------------------------------------------------- the game's settings


@pytest.mark.parametrize("key", ["DLSSSharpness", "r.FidelityFX.FSR.Sharpness", "r.NGX.DLSS.DilateMotionVectors"])
def test_a_part_of_the_upscaler_may_go_off_but_not_the_upscaler(key):
    context = patcher.Context(stack=[OPTI])
    patcher.check(key, "1", "0", context)
    for switch in ("bEnableDLSS", "DLSSMode", "UpscalerType"):
        with pytest.raises(patcher.Reject):
            patcher.check(switch, "1", "0", context)


def test_the_goal_rises_only_as_far_as_the_screen_has_room():
    deck, tv = {"model": "deck_oled", "refresh_hz": 90}, {"refresh_hz": 120}
    assert fps.goal(deck, 2, fps.CLEAN_FPS) == (45, 45) and fps.goal(tv, 2, fps.CLEAN_FPS) == (60, 60) and fps.goal(tv, 2) == (45, 45)
    assert fps.goal(deck, 1, fps.CLEAN_FPS) == fps.goal(deck)


def test_what_the_ai_is_told():
    opti, plain = patcher.Context(stack=[OPTI]), patcher.Context(stack=[{**OPTI, "active": False}])
    for kind in clarity.IN_GAME:
        assert "Dilate" not in prompt.complaint(kind, plain)
    assert "DilateMotionVectors=0" in prompt.complaint(SHIMMER, opti) and "DilateMotionVectors=0" in prompt.complaint(WARPING, opti)
    assert "Dilate" not in prompt.complaint(OUTLINES, opti)


# ---------------------------------------------------------------- together


def tell(rig, kind):  # noqa: F811
    async def go():
        answer = await rig.engine.set_artifact(APPID, kind)
        while not rig.engine._queue.empty():
            await rig.engine._work_once()
        return answer

    return asyncio.run(go())


def test_the_answer_reaches_the_ai_at_once(rig, play):  # noqa: F811
    assert not tell(rig, SHIMMER)["ok"]  # never optimized
    asyncio.run(play.session(25))
    asked = len(rig.asked)
    assert "THE PLAYER SEES" not in str(rig.asked)
    assert tell(rig, SHIMMER)["ok"] and len(rig.asked) == asked + 1
    assert "THE PLAYER SEES shimmering" in rig.asked[-1]["json_body"]["input"]
    tell(rig, SHIMMER)
    for kind in (TEXT, SPECKLES, 0):  # nothing in the game's settings helps there
        assert tell(rig, kind)["ok"]
    assert len(rig.asked) == asked + 1
    assert not tell(rig, 6)["ok"] and not tell(rig, -1)["ok"]
    assert rig.engine.store.games[APPID]["artifact"] == 0


def test_warped_edges_raise_the_goal_of_the_play_test(rig, play):  # noqa: F811
    asyncio.run(play.session(25))
    rig.engine.hardware["refresh_hz"] = 120
    record = rig.engine.store.games[APPID]
    assert rig.engine._goal(record, 2) == (45, 45)
    tell(rig, WARPING)
    rig.engine.hardware["refresh_hz"] = 120  # optimizing looked at the hardware again
    assert rig.engine._goal(record, 2) == (60, 60)


def test_original_files_stay_until_the_player_wants_changes(rig, play):  # noqa: F811
    asyncio.run(play.session(25))
    asyncio.run(rig.engine.restore(APPID))
    asked = len(rig.asked)
    assert "next time" in tell(rig, WARPING)["message"] and len(rig.asked) == asked
    assert rig.engine.store.games[APPID]["status"] == "restored"


@pytest.fixture
def radeon(rig, play, tmp_path, monkeypatch):  # noqa: F811
    asyncio.run(play.session(25))
    card = tmp_path / "sys/class/drm/card1/device"
    for name in ("amdgpu", "i915"):
        (tmp_path / "sys/drivers" / name).mkdir(parents=True)
    card.mkdir(parents=True)
    (card / "driver").symlink_to(tmp_path / "sys/drivers/amdgpu")
    monkeypatch.setattr(drivers, "plain_display", functools.partial(drivers.plain_display, sys=tmp_path / "sys"))
    rig.link = card / "driver"
    return rig


def test_the_driver_option_comes_and_goes(radeon):
    before = steam(radeon, "gamemoderun %command%")
    tell(radeon, SPECKLES)
    assert "next start" in " ".join(radeon.engine.store.games[APPID]["picture"])
    assert steam(radeon, before) == f"{drivers.PLAIN_DISPLAY} {before}"
    assert radeon.engine._driver_changed({"appid": APPID, "artifact": SPECKLES}) and not radeon.engine._driver_changed({"appid": APPID})
    assert next(g for g in radeon.engine.state()["games"] if g["appid"] == APPID)["has_backup"]
    tell(radeon, 0)
    assert steam(radeon, f"{drivers.PLAIN_DISPLAY} {before}") == before


def test_restore_takes_the_driver_option_back(radeon):
    tell(radeon, SPECKLES)
    text = steam(radeon, "%command%")
    assert drivers.PLAIN_DISPLAY in text and asyncio.run(radeon.engine.restore(APPID))["ok"]
    assert steam(radeon, text) == "%command%" and radeon.engine.store.games[APPID]["artifact"] == 0


def test_the_players_own_option_wins(radeon):
    own = "RADV_DEBUG=nohiz %command%"
    tell(radeon, SPECKLES)
    assert steam(radeon, own) == own
    asyncio.run(radeon.engine._check_picture(APPID, radeon.engine.store.games[APPID]))
    assert "already set RADV_DEBUG" in " ".join(radeon.engine.store.games[APPID]["picture"])


@pytest.mark.parametrize("change", ["off", "nvidia", "intel"])
def test_no_driver_option_where_it_does_nothing(radeon, change):
    if change == "off":
        radeon.engine.settings.driver = False
    elif change == "nvidia":
        radeon.engine.hardware["drivers"] = {"NVIDIA driver": "580"}
    else:
        radeon.link.unlink()
        radeon.link.symlink_to("../../../../drivers/i915")
    tell(radeon, SPECKLES)
    assert radeon.engine._driver_env(APPID) == [] and "no driver option" in " ".join(radeon.engine.store.games[APPID]["picture"])


def test_the_games_own_frame_generation_is_found(rig, play, world):  # noqa: F811
    asyncio.run(play.session(25))
    tell(rig, TEXT)
    assert rig.engine.store.games[APPID]["has_framegen"] is False
    world.write(world.install / "nvngx_dlssg.dll", "MZ")  # needs an RTX card
    tell(rig, 0)
    assert rig.engine.store.games[APPID]["has_framegen"] is False
    world.write(world.install / "amd_fidelityfx_framegeneration_dx12.dll", "MZ")
    tell(rig, TEXT)
    assert rig.engine.store.games[APPID]["has_framegen"] is True
