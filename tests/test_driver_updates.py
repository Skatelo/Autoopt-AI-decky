"""What happens when a SteamOS update brings other graphics drivers."""
import asyncio
import json

import pytest
from conftest import APPID
from test_drivers import KEEP, NVIDIA, answer, level, session, steam, tool  # noqa: F401
from test_engine import rig  # noqa: F401

from autoopt import drivers, fps

NEW = {"AMD Vulkan driver": "26.3.0-1", "Mesa": "26.1.2-1", "Linux kernel": "7.2"}


# ---------------------------------------------------------------- reading the versions


def card(root, driver, name="card0"):
    target = root / "sys/bus/pci/drivers" / driver
    target.mkdir(parents=True, exist_ok=True)
    device = root / "sys/class/drm" / name / "device"
    device.mkdir(parents=True)
    (device / "driver").symlink_to(target)


def package(root, name, place="usr/lib/holo/pacmandb/local"):
    (root / place / name).mkdir(parents=True)


def test_versions_on_steamos(tmp_path):
    card(tmp_path, "amdgpu")
    (tmp_path / "sys/class/drm/card0-eDP-1").mkdir()
    # Names from a real SteamOS 3.9.5 package list
    for name in ("mesa-26.1.2.221562.radeonsi_26.1.2-2.1", "mesa-utils-9.0.0-7", "vulkan-radeon-26.2.0_devel.222147.steamos_26.05.19-1",
                 "lib32-vulkan-radeon-1-1", "vulkan-intel-26.1.2-2.1"):
        package(tmp_path, name)
    package(tmp_path, "mesa-20.0-1", "var/lib/pacman/local")  # left over from an old SteamOS
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc/os-release").write_text('NAME="SteamOS"\nPRETTY_NAME="SteamOS"\nVERSION_ID=3.9.5\nBUILD_ID=20261020.1\n')
    assert drivers.versions(tmp_path, "7.2.7-valve2-2-neptune-72") == {
        "AMD Vulkan driver": "26.2.0_devel.222147.steamos_26.05.19-1", "Mesa": "26.1.2.221562.radeonsi_26.1.2-2.1", "Linux kernel": "7.2"}
    assert drivers.system(tmp_path) == "SteamOS 3.9.5"


def test_versions_on_other_systems(tmp_path):
    assert drivers.versions(tmp_path) == {} and drivers.system(tmp_path) == ""
    card(tmp_path, "nvidia")
    (tmp_path / "sys/module/nvidia").mkdir(parents=True)
    (tmp_path / "sys/module/nvidia/version").write_text("580.95.05\n")
    assert drivers.versions(tmp_path) == {"NVIDIA driver": "580.95.05"}
    card(tmp_path, "xe", "card1")
    (tmp_path / "usr/lib64").mkdir(parents=True)
    (tmp_path / "usr/lib64/libgallium-26.0.8.so").touch()  # no package list this plugin can read
    assert drivers.versions(tmp_path, "7.0.0-43-generic") == {"NVIDIA driver": "580.95.05", "Mesa": "26.0.8", "Linux kernel": "7.0"}


def test_a_similar_package_is_not_the_driver(tmp_path):
    card(tmp_path, "amdgpu")
    package(tmp_path, "mesa-utils-9.0.0-7")
    assert drivers.versions(tmp_path, "7.2.7") == {"Linux kernel": "7.2"}


def test_changes_in_words():
    assert drivers.compare({"A": "1", "B": "1", "C": "1"}, {"A": "2", "C": "1", "D": "3"}) == "A 1 → 2, B 1 removed, D 3 added"
    assert drivers.compare(NEW, dict(NEW)) == ""


# ---------------------------------------------------------------- at the start of the plugin


def boot(rig):
    """Restart the plugin, as after a SteamOS update. Returns the news for the player."""
    rig.engine = rig.new_engine()

    async def go():
        await rig.engine.start()
        news = await rig.engine.driver_news()
        await rig.engine.stop()
        return news

    return asyncio.run(go())


def update(rig, versions=NEW, system="SteamOS 3.10"):
    rig.versions, rig.system = dict(versions), system
    return boot(rig)


def played(average, seconds=600):
    meter = fps.Meter()
    for _ in range(round(seconds * average / 2)):
        meter.add(1000 / average * 0.7)  # uneven, so that it does not look like a frame limit
        meter.add(1000 / average * 1.3)
    return meter


def measured(rig, average=50, **fields):
    return rig.engine.store.update(
        APPID, name="Test Game", status="optimized", tuned=True,
        fps={"before": played(30).saved(), "after": played(average).saved()}, **fields)


def play(rig, average, seconds=600):
    """One session, measured like in Engine.watch_fps."""

    async def go():
        meter = drivers.SplitMeter()
        meter.merge(played(average, seconds))
        rig.engine._meters[APPID] = asyncio.create_task(asyncio.sleep(3600)), meter, "after"
        await rig.engine._stop_measuring(APPID)
        await rig.engine._after_play(APPID)

    asyncio.run(go())
    return rig.engine.store.games[APPID]


def test_first_start_and_unchanged_drivers_are_no_news(rig):
    assert boot(rig) == ""
    before = json.dumps(measured(rig, clock={"mode": "high", "text": "x"}))
    assert boot(rig) == "" and json.dumps(rig.engine.store.games[APPID]) == before
    assert update(rig, rig.versions) == ""  # a SteamOS update with the same drivers
    assert json.dumps(rig.engine.store.games[APPID]) == before
    assert rig.engine.state()["drivers"]["system"] == "SteamOS 3.10" and "change" not in rig.engine.state()["drivers"]


def test_new_driver_is_told_once_and_old_results_are_dropped(rig):
    boot(rig)
    measured(rig, tunes=3, clock={"mode": "high", "text": "x"})
    news = update(rig)
    assert "SteamOS 3.9.5 → SteamOS 3.10: AMD Vulkan driver 26.1.2-1 → 26.3.0-1" in news
    record = rig.engine.store.games[APPID]
    assert record["fps"] == {} and record["clock"] is None and record["tunes"] == 1 and "warms it up" in record["driver_test"]
    assert record["status"] == "optimized"  # the settings themselves stay
    assert "26.3.0-1" in rig.engine.state()["drivers"]["change"]
    assert boot(rig) == "" and "26.3.0-1" in rig.engine.state()["drivers"]["change"]


def test_news_survive_a_restart_before_the_ui_was_there(rig):
    boot(rig)
    rig.versions, rig.engine = dict(NEW), rig.new_engine()

    async def go():
        await rig.engine.start()
        await rig.engine.stop()

    asyncio.run(go())
    assert "26.3.0-1" in boot(rig)


def test_the_ui_can_ask_before_the_drivers_were_looked_up(rig):
    boot(rig)
    rig.versions, rig.engine = dict(NEW), rig.new_engine()

    async def go():
        question = asyncio.create_task(rig.engine.driver_news())
        await asyncio.sleep(0)
        await rig.engine.start()
        news = await question
        await rig.engine.stop()
        return news

    assert "26.3.0-1" in asyncio.run(go())


def test_drivers_that_cannot_be_read_are_not_a_change(rig):
    boot(rig)
    measured(rig)
    versions = rig.versions
    assert update(rig, {}) == "" and rig.engine.store.games[APPID]["fps"]
    assert update(rig, versions) == "" and rig.engine.store.games[APPID]["fps"]


def test_first_session_is_warm_up_and_the_next_one_is_compared(rig):
    boot(rig)
    measured(rig, 58)
    update(rig)
    record = play(rig, 35)  # stutters while the shaders are built again
    assert record["fps"] == {} and rig.engine._queue.empty() and not record.get("test")
    record = play(rig, 62, seconds=60)
    assert "warms it up" in record["driver_test"]  # too short to tell
    record = play(rig, 62)
    assert record["driver_test"] == "New graphics driver: 58 FPS before it, 62 now."
    assert rig.engine.state()["games"][0]["fps"]["before"] is None  # not mixed up with the effect of the settings


def test_a_short_session_is_no_warm_up(rig):
    boot(rig)
    measured(rig)
    update(rig)
    assert play(rig, 35, seconds=30)["warmup"] and not play(rig, 35)["warmup"]


@pytest.mark.parametrize("average", [30, 150])
def test_settings_are_corrected_for_the_new_driver(rig, average):
    boot(rig)
    asyncio.run(rig.engine._refresh())
    measured(rig, tunes=3)
    play(rig, average)
    assert rig.engine._queue.empty()  # all corrections were used up with the old driver
    update(rig)
    asyncio.run(rig.engine._refresh())
    play(rig, average)
    assert rig.engine._queue.empty()
    play(rig, average)
    assert rig.engine._queue.get_nowait() == (APPID, "tune")


def test_the_clock_is_tested_again_after_the_warm_up(rig, tool):  # noqa: F811
    boot(rig)
    rig.engine.store.update(APPID, name="x", status="optimized", tuned=True)
    session(rig, tool, 40, 48)
    assert rig.engine.store.games[APPID]["clock"]["mode"] == "high"
    update(rig)
    calls = (tool.parent / "calls").read_text().count("set-")
    session(rig, tool, 40, 38)
    assert (tool.parent / "calls").read_text().count("set-") == calls  # warm-up
    session(rig, tool, 40, 38)
    record = rig.engine.store.games[APPID]
    assert record["clock"]["mode"] == "auto" and level(tool) == "auto"
    assert not record["old_driver"] and record["driver_test"] == ""  # high clock then, automatic now: not the same thing


def test_a_game_without_a_result_gets_no_comparison(rig):
    boot(rig)
    rig.engine.store.update(APPID, name="x", status="optimized", tuned=True, fps={"after": played(50, 60).saved()})
    update(rig)
    play(rig, 50)
    play(rig, 50, seconds=60)
    record = play(rig, 50)
    assert record["driver_test"] == "" and not record.get("old_driver")


def test_two_updates_in_a_row_are_compared_with_the_last_result(rig):
    boot(rig)
    measured(rig, 50)
    update(rig)
    update(rig, {**NEW, "Mesa": "26.4.0-1"})
    play(rig, 55)
    assert play(rig, 55)["driver_test"].startswith("New graphics driver: 50 FPS before it, 55 now")


def test_other_settings_end_the_comparison(rig):
    boot(rig)
    measured(rig)
    update(rig)
    asyncio.run(rig.engine.pick([APPID]))
    asyncio.run(rig.drain())
    record = rig.engine.store.games[APPID]
    assert record["changes"] and not record["old_driver"] and record["driver_test"] == ""


def test_restore_ends_the_comparison(rig):
    rig.close()
    boot(rig)
    measured(rig)
    update(rig)
    assert asyncio.run(rig.engine.restore(APPID))["ok"]
    record = rig.engine.store.games[APPID]
    assert not record["old_driver"] and record["driver_test"] == ""


def test_options_wait_while_their_driver_is_gone(rig):
    rig.engine.hardware.update(NVIDIA)
    rig.hardware.update(NVIDIA)
    rig.versions = NVIDIA["drivers"]
    answer(rig, "nvidia_keep_shaders")
    boot(rig)
    rig.close()
    options = steam(rig, "-novid")
    assert options.startswith(KEEP)
    news = update(rig, {"NVIDIA open-source Vulkan driver": "26.3.0-1"})
    assert "NVIDIA driver 580.95.05 removed" in news and "NVIDIA open-source Vulkan driver 26.3.0-1 added" in news
    assert rig.engine.state()["driver_env"] == [] and rig.engine._options(APPID) == []
    assert steam(rig, options) == "-novid"
    assert "added" in update(rig, NVIDIA["drivers"])  # back, or SteamOS was rolled back
    assert KEEP in rig.engine.state()["driver_env"] and steam(rig, "-novid") == options


def test_the_ai_knows_the_driver(rig):
    boot(rig)
    rig.close()
    assert '"AMD Vulkan driver": "26.1.2-1"' in rig.asked[0]["json_body"]["input"]
