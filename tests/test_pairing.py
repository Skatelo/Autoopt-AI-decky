"""Apex Neural Rendering makes the picture, MAKO makes the frames: one value in ANR's settings, and back again."""
import asyncio
import os
import stat

import pytest
from conftest import APPID
from test_any_tool import ANR_ON, EXE, anr
from test_clarity import MAKO, MAKO_FILE, _profile, _tips
from test_engine import play, rig  # noqa: F401

from autoopt import detector, pairing

OPTI = (
    "; mine\r\n[Upscalers]\r\nDx12Upscaler=Apex Neural Rendering\r\n\r\n[FrameGen]\r\nEnabled=auto\r\n; FGInput=x\r\nFGInput = nvngxfg ; kept\r\n"
    "FGNvngxReplacement=Apex Neural Rendering\r\n\r\n[Other]\r\nFGInput=nvngxfg\r\n"
)


def mako(world, text=""):
    return world.write(world.home / MAKO_FILE, _profile(text))


def standalone(world, *tasks):
    path = anr(world, *tasks)
    world.launch_options(ANR_ON)
    return path


def optiscaler(world, text=OPTI):
    return world.write(world.install / EXE / "OptiScaler.ini", text)


def start(rig, appid=APPID):  # noqa: F811
    asyncio.run(rig.engine.game_starting(appid))
    return rig.engine.store.games.get(appid, {})


# ---------------------------------------------------------------- the rule


def test_anr_keeps_the_picture_and_mako_makes_the_frames(rig, world):  # noqa: F811
    path, conf = standalone(world), mako(world)
    path.chmod(0o640)
    before, settings = path.read_bytes(), conf.read_bytes()
    record = start(rig)
    assert path.read_bytes() == before.replace(b"fg = 1", b"fg = 0") != before
    assert stat.S_IMODE(path.stat().st_mode) == 0o640 and conf.read_bytes() == settings
    stack = world.stack()
    assert (stack["anr"]["active"], stack["anr"]["upscaler"], stack["anr"]["swaps"], stack["anr"]["frame_gen"]) == (True, True, True, False)
    assert stack["mako"]["active"] and stack["mako"]["frame_gen"]
    assert record["paired"] == [{"file": f"{EXE}/anr/anr.ini", "section": "", "key": "fg", "old": "1", "new": "0"}]
    assert rig.toasts == ["Test Game: Apex Neural Rendering keeps the picture, and MAKO makes the frames"]
    assert start(rig) == record and len(rig.toasts) == 1  # nothing left to do


def test_inside_optiscaler_only_the_source_of_the_frames_changes(rig, world):  # noqa: F811
    path = optiscaler(world)
    mako(world)
    start(rig)
    assert path.read_bytes() == OPTI.replace("FGInput = nvngxfg ;", "FGInput = NoFG ;").encode()
    tool = world.stack()["optiscaler"]
    assert (tool["uses"], tool["frame_gen"], tool["upscaler"]) == ("Apex Neural Rendering", False, True)


def test_without_mako_anr_makes_its_frames_again(rig, world):  # noqa: F811
    path, conf = standalone(world), mako(world)
    before = path.read_bytes()
    start(rig)
    conf.write_text(_profile("frame_generation_enabled = false"))  # MAKO only scales now
    assert start(rig)["paired"] == [] and path.read_bytes() == before
    assert rig.toasts[-1] == "Test Game: Apex Neural Rendering makes the frames again"


@pytest.mark.parametrize("tasks, profile, options", [
    ((1, 1, 1), None, ANR_ON),  # no MAKO
    ((1, 1, 1), '"Other.exe"', ANR_ON),  # MAKO for another game
    ((0, 0, 1), '"Game-Shipping.exe"', ANR_ON),  # nothing of ANR would be left
    ((1, 1, 0), '"Game-Shipping.exe"', ANR_ON),  # off already
    ((1, 1, 1), '"Game-Shipping.exe"', "%command%"),  # ANR is there, but not in use
])
def test_otherwise_nothing_is_touched(rig, world, tasks, profile, options):  # noqa: F811
    path = anr(world, *tasks)
    world.launch_options(options)
    if profile:
        world.write(world.home / MAKO_FILE, _profile("", profile))
    before = path.read_bytes()
    assert start(rig) == {} and path.read_bytes() == before and not rig.toasts


@pytest.mark.parametrize("old, new", [
    ("Enabled=auto", "Enabled=false"), ("Dx12Upscaler=Apex", "Dx12Upscaler=fsr31 ;"), ("FGNvngxReplacement=Apex", "FGNvngxReplacement=Other"), ("FGInput = nvngxfg", "FGInput = upscaler")])
def test_other_setups_of_optiscaler_are_left_alone(rig, world, old, new):  # noqa: F811
    path = optiscaler(world, OPTI.replace(old, new))
    mako(world)
    assert start(rig) == {} and path.read_bytes() == OPTI.replace(old, new).encode()


def test_ray_reconstruction_alone_is_enough_to_keep(world):
    standalone(world, 0, 1, 1)
    assert [switch.key for switch in pairing.switches(world.scan())] == ["fg"]
    standalone(world, 0, 0, 1)
    assert pairing.switches(world.scan()) == []


def test_what_an_uninstalled_anr_left_behind_is_ignored(world):
    standalone(world)
    (world.install / EXE / "_nvngx.dll").unlink()
    assert pairing.switches(world.scan()) == []


def test_anr_beside_optiscaler_is_not_loaded(world):
    standalone(world)
    optiscaler(world, "[Upscalers]\nDx12Upscaler=auto\n")
    assert pairing.switches(world.scan()) == []


# ---------------------------------------------------------------- care with the file


def test_the_last_value_counts_and_a_changed_one_stays():
    assert pairing.replace(b"fg=1\nFG = 1\n", "", "fg", "1", "0") == b"fg=1\nFG = 0\n"
    for data in (b"fg=1\nfg=0", b"[a]\nfg=1", b";fg=1", b""):
        assert pairing.replace(data, "", "fg", "1", "0") == data
    assert pairing.replace(b"\xff=\xfe\r\nfg = 1", "", "fg", "1", "0") == b"\xff=\xfe\r\nfg = 0"


def test_only_the_settings_file_of_optiscaler_is_read(world):
    optiscaler(world)
    world.write(world.install / EXE / "OptiScaler.dll", OPTI)
    assert [switch.path.name for switch in pairing.switches(world.scan())] == ["OptiScaler.ini"]


def test_a_value_that_changed_meanwhile_is_not_written(world):
    path = standalone(world)
    before = path.stat()
    assert not pairing.write(world.install, path, "", "fg", "7", "0")
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_links_out_of_the_game_are_not_followed(world, tmp_path):
    path = standalone(world)
    outside = tmp_path / "anr.ini"
    path.rename(outside)
    path.symlink_to(outside)
    before = outside.read_bytes()
    assert not pairing.write(world.install, path, "", "fg", "1", "0") and outside.read_bytes() == before


def test_a_file_that_cannot_be_written(rig, world, monkeypatch):  # noqa: F811
    path = standalone(world)
    conf = mako(world)
    writable = os.access
    monkeypatch.setattr(pairing.os, "access", lambda *_: False)
    assert start(rig) == {} and b"fg = 1" in path.read_bytes()
    monkeypatch.setattr(pairing.os, "access", writable)
    assert start(rig)["paired"]
    conf.unlink()
    monkeypatch.setattr(pairing.os, "access", lambda *_: False)
    assert start(rig)["paired"] and b"fg = 0" in path.read_bytes()  # remembered, for the next try
    monkeypatch.setattr(pairing.os, "access", writable)
    assert start(rig)["paired"] == [] and b"fg = 1" in path.read_bytes()


def test_the_uninstaller_of_anr_has_the_last_word(rig, world):  # noqa: F811
    path, conf = optiscaler(world), mako(world)
    start(rig)
    clean = "[Upscalers]\nDx12Upscaler=auto\n[FrameGen]\nFGInput=NoFG\nFGNvngxReplacement=auto\n"
    path.write_text(clean)
    conf.unlink()
    assert start(rig)["paired"] == [] and path.read_text() == clean and len(rig.toasts) == 1


@pytest.mark.parametrize("remove", [True, False])
def test_mako_stays_but_anr_goes(rig, world, remove):  # noqa: F811
    path = standalone(world)
    mako(world)
    start(rig)
    if remove:
        path.unlink()
    world.launch_options("%command%")  # not loaded any more
    assert start(rig)["paired"] == [] and len(rig.toasts) == 2 - remove
    assert remove or b"fg = 1" in path.read_bytes()


def test_settings_without_a_word_about_frames(world):
    path = standalone(world)
    path.write_text("sr = 1\n")
    assert pairing.switches(world.scan()) == []


def test_after_a_reinstall_the_player_is_asked_again_but_the_old_value_is_known(rig, world):  # noqa: F811
    path, conf = standalone(world), mako(world)

    async def go():
        await rig.engine.watch_installs()
        await rig.engine.game_starting(APPID)
        rig.engine.store.games[APPID]["pair"] = False
        manifest = world.card / f"steamapps/appmanifest_{APPID}.acf"
        text = manifest.read_text()
        manifest.unlink()
        for _ in range(3):
            await rig.engine.watch_installs()
        record = rig.engine.store.games[APPID]
        assert (record["status"], record["pair"]) == ("uninstalled", True)
        manifest.write_text(text)  # Steam leaves files behind that it did not bring
        conf.unlink()
        await rig.engine._refresh()
        await rig.engine.game_starting(APPID)

    asyncio.run(go())
    assert b"fg = 1" in path.read_bytes()


# ---------------------------------------------------------------- when


def test_a_running_game_is_left_alone(rig, world):  # noqa: F811
    path = standalone(world)
    mako(world)

    async def go():
        await rig.engine._refresh()
        rig.running.add(APPID)
        rig_in_use = detector.in_use
        detector.in_use = lambda *_: True
        try:
            await rig.engine._pair(APPID)
            rig.engine.store.games[APPID] = {"appid": APPID, "status": "new"}
            assert (await rig.engine.set_pair(APPID, False)) == {"ok": False, "message": "Close the game first"}
        finally:
            detector.in_use = rig_in_use

    asyncio.run(go())
    assert b"fg = 1" in path.read_bytes() and "pair" not in rig.engine.store.games[APPID]


def test_it_happens_after_a_session_too(rig, play, world):  # noqa: F811
    path = standalone(world)
    mako(world)
    rig.engine.settings.auto_optimize = False
    asyncio.run(play.session(20))
    assert b"fg = 0" in path.read_bytes()


def test_optimizing_sets_it_up_first(rig, world):  # noqa: F811
    path = standalone(world)
    mako(world)
    rig.close()
    record = rig.engine.store.games[APPID]
    assert b"fg = 0" in path.read_bytes() and record["status"] == "optimized"
    assert {item["id"]: item["frame_gen"] for item in record["stack"]} == {"mako": True, "anr": False}
    assert rig.engine._multiplier(record) == 2  # one generator, so real frames can be counted


def test_a_finished_game_gets_new_tips_at_once(rig, world):  # noqa: F811
    path = standalone(world)
    rig.close()
    mako(world)
    record = start(rig)
    assert b"fg = 0" in path.read_bytes() and {item["id"] for item in record["stack"]} == {"mako", "anr"}


def test_a_game_of_which_only_a_switch_is_known(rig, world):  # noqa: F811
    path = standalone(world)
    mako(world)
    asyncio.run(rig.engine._refresh())
    assert asyncio.run(rig.engine.set_pace(APPID, True))["ok"]
    record = start(rig)
    assert b"fg = 0" in path.read_bytes() and record["paired"] and record["library"] == str(world.card)


def test_an_unknown_game_is_no_problem(rig):  # noqa: F811
    assert start(rig, "404") == {}


# ---------------------------------------------------------------- the player decides


def test_the_player_can_switch_it_off_and_on(rig, world):  # noqa: F811
    path = standalone(world)
    mako(world)
    start(rig)

    async def choose(on):
        return await rig.engine.set_pair(APPID, on)

    answer = asyncio.run(choose(False))
    assert answer["ok"] and "Switch MAKO's off" in answer["message"] and b"fg = 1" in path.read_bytes()
    assert start(rig)["paired"] == [] and b"fg = 1" in path.read_bytes()  # and it stays so
    answer = asyncio.run(choose(True))
    assert answer["ok"] and "from the next start" in answer["message"] and b"fg = 0" in path.read_bytes()
    assert len(rig.toasts) == 1  # the panel has shown the answer already
    asyncio.run(choose(False))
    (world.home / MAKO_FILE).unlink()
    assert not asyncio.run(choose(True))["ok"]
    assert not asyncio.run(rig.engine.set_pair("404", True))["ok"]


def test_restore_gives_everything_back(rig, world):  # noqa: F811
    path = standalone(world)
    mako(world)
    before = path.read_bytes()
    start(rig)
    assert next(game for game in rig.engine.state()["games"] if game["appid"] == APPID)["has_backup"]
    answer = asyncio.run(rig.engine.restore(APPID))
    assert answer == {"ok": True, "message": "Frame generation given back to Apex Neural Rendering"} and path.read_bytes() == before
    assert start(rig)["paired"] == [] and path.read_bytes() == before


def test_the_game_must_not_add_frames_itself():
    tip = _tips([MAKO], 0, 0, own_framegen=True, paired=[{"file": "x"}], fitted=["MAKO", "The game's frame generation"])
    assert len(tip) == 1 and "still on in the game's menu" in tip[0]
    assert not _tips([MAKO], 0, 0, own_framegen=False, paired=[{"file": "x"}])
    other = _tips([MAKO], 0, 0, own_framegen=True, fitted=["MAKO", "The game's frame generation"])
    assert len(other) == 1 and "keep one of them" in other[0]
