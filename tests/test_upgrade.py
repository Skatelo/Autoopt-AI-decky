"""The newer upscaler: offered where it fits, tried with speed to spare, measured, and taken back when it does not work out."""
import asyncio

import pytest
from conftest import APPID
from test_engine import play, rig  # noqa: F401

from autoopt import drivers, fps, patcher, prompt

FSR = ["PROTON_FSR4_UPGRADE=1", "FSR4_UPGRADE=1"]
RTX = {"gpu": "NVIDIA GeForce RTX 3060", "drivers": {"NVIDIA driver": "580"}}


def gc(root, card, major, minor):
    folder = root / f"class/drm/card{card}/device/ip_discovery/die/0/GC/0"
    folder.mkdir(parents=True)
    (folder / "major").write_text(f"{major}\n")
    (folder / "minor").write_text(f"{minor}\n")


# ---------------------------------------------------------------- where it fits


@pytest.mark.parametrize("major, minor, expected", [(10, 1, []), (10, 3, ["fsr4"]), (11, 0, ["fsr4"]), (12, 0, ["fsr4"]), (9, 4, []), ("x", 3, [])])
def test_radeon_needs_rdna_2(tmp_path, major, minor, expected):
    gc(tmp_path, 0, major, minor)
    assert drivers.upgrades({"gpu": "AMD"}, tmp_path) == expected


def test_other_cards(tmp_path):
    assert drivers.upgrades({}, tmp_path) == []
    assert drivers.upgrades({"model": "deck_lcd"}, tmp_path) == ["fsr4"]
    assert drivers.upgrades(RTX, tmp_path) == ["dlss"]
    assert drivers.upgrades({**RTX, "gpu": "NVIDIA GeForce GTX 1060"}, tmp_path) == []
    gc(tmp_path, 1, 10, 3)
    assert drivers.upgrades(RTX, tmp_path) == ["dlss"]  # next to a Radeon in the processor


def test_only_games_with_a_fitting_upscaler():
    swap, idle = {"active": True, "swaps": True}, {"active": False, "swaps": True}
    fits = lambda features, anticheat=False, stack=(), kinds=("fsr4",): drivers.upgrade_for(set(features), anticheat, list(stack), list(kinds))  # noqa: E731
    assert fits(["FSR 3.1 or newer"]) == "fsr4" and fits(["DLSS"], kinds=["dlss"]) == "dlss"
    assert fits(["FSR"]) == fits(["DLSS"]) == fits(["FSR 3.1 for Vulkan"]) == fits(["FSR 3.1 or newer"], kinds=[]) == ""
    assert fits(["FSR 3.1 or newer"], anticheat=True) == fits(["FSR 3.1 or newer"], stack=[swap]) == ""
    assert fits(["FSR 3.1 or newer"], stack=[idle, {"active": True}]) == "fsr4"


@pytest.mark.parametrize("name, feature", [
    ("amd_fidelityfx_dx12.dll", "FSR 3.1 or newer"), ("amd_fidelityfx_upscaler_dx12.dll", "FSR 3.1 or newer"), ("amd_fidelityfx_vk.dll", "FSR 3.1 for Vulkan")])
def test_the_game_files_tell_the_version(world, name, feature):
    world.write(world.install / name, "MZ")
    assert {f for f in world.scan().features if f.startswith("FSR 3.1")} == {feature}


# ---------------------------------------------------------------- trying it


@pytest.fixture
def deck(rig, play, world):  # noqa: F811
    """An optimized game with FSR 3.1 on a Steam Deck. One session was played before."""
    world.write(world.install / "amd_fidelityfx_dx12.dll", "MZ")
    asyncio.run(play.session(25))
    play.rig = rig
    return play


def steam(rig, options=""):  # noqa: F811
    """What the frontend does after every update."""
    for appid in rig.engine.driver_jobs():
        options = rig.engine.driver_options(appid, options)
        asyncio.run(rig.engine.driver_written(appid, options))
    return options


def record(deck):
    return deck.rig.engine.store.games[APPID]


def session(deck, ms, options=""):
    asyncio.run(deck.session(ms))
    return steam(deck.rig, options)


def test_spare_speed_is_spent_on_the_newer_upscaler_and_it_stays(deck):
    assert record(deck)["upgradable"] == "fsr4"
    asked = len(deck.rig.asked)
    options = session(deck, 12)
    assert options == " ".join(FSR) + " %command%" and record(deck)["upgrade"]["mode"] == "new"
    assert "after" not in record(deck)["fps"] and len(deck.rig.asked) == asked  # measured before the AI spends the spare speed
    options = session(deck, 16, options)
    assert options.startswith(FSR[0]) and record(deck)["upgrade"]["mode"] == "kept"
    assert "83 FPS before, 62 with it" in record(deck)["upgrade"]["text"]
    assert deck.rig.engine.state()["games"][0]["has_backup"]


def test_it_goes_when_it_costs_too_much_and_the_old_measurement_comes_back(deck):
    options = session(deck, 12)
    before = record(deck)["upgrade"]["fps"]
    options = session(deck, 22, options)
    assert options == "" and record(deck)["upgrade"]["mode"] == "off" and record(deck)["fps"] == before
    assert "83 FPS before, 45 with it" in record(deck)["upgrade"]["text"]
    assert session(deck, 12) == ""  # not tried again by itself


@pytest.mark.parametrize("ms, tried", [(13.9, True), (14.4, False), (17, False), (25, False)])
def test_no_try_without_room(deck, ms, tried):
    assert bool(session(deck, ms)) == tried


@pytest.mark.parametrize("load, tried", [(50, True), (90, False), (None, False)])
def test_at_the_screens_limit_the_load_shows_the_room(deck, monkeypatch, load, tried):
    deck.even = True
    engine = deck.rig.engine
    monkeypatch.setattr(fps.Meter, "load", property(lambda self: load))
    monkeypatch.setattr(engine, "enqueue", lambda *a: asyncio.sleep(0))
    session(deck, 1000 / 60)
    assert ((record(deck).get("upgrade") or {}).get("mode") == "new") == tried


def test_a_game_that_is_too_slow_gets_no_upgrade_however_idle_the_card(deck, monkeypatch):
    monkeypatch.setattr(fps.Meter, "load", property(lambda self: 40))
    session(deck, 25)
    assert not record(deck).get("upgrade")


def test_the_players_own_launch_option_wins(deck):
    own = "PROTON_FSR4_UPGRADE=0 FSR4_UPGRADE=0 %command%"
    assert session(deck, 12, own) == own
    assert session(deck, 12, own) == own and "Your own launch options" in record(deck)["upgrade"]["text"]


def test_a_session_before_steam_had_it_does_not_count(deck):
    asyncio.run(deck.session(12))
    asyncio.run(deck.session(22))  # the frontend was not there
    assert record(deck)["upgrade"]["mode"] == "new" and "after" not in record(deck)["fps"]
    steam(deck.rig)
    session(deck, 16, " ".join(FSR) + " %command%")
    assert record(deck)["upgrade"]["mode"] == "kept"


@pytest.mark.parametrize("change", ["driver", "shortcut", "auto"])
def test_switches_are_respected(deck, change):
    engine = deck.rig.engine
    if change == "driver":
        engine.settings.set_toggle("driver", False) if hasattr(engine.settings, "set_toggle") else setattr(engine.settings, "driver", False)
    elif change == "auto":
        engine._allowed = lambda record: False
    else:
        engine._upgrade_env = lambda record: []
    session(deck, 12)
    assert not record(deck).get("upgrade")


# ---------------------------------------------------------------- cards on which Proton uses FSR 4 by itself


@pytest.mark.parametrize("vendor, device, expected", [
    ("0x1002", "0x7480", ["FSR4_UPGRADE=0"]), ("0x1002", "0x744c", ["FSR4_UPGRADE=0"]), ("0x1002", "0x73f0", ["FSR4_UPGRADE=0"]),
    ("0x1002", "0x7440", ["FSR4_UPGRADE=0"]), ("0x1002", "0x749f", ["FSR4_UPGRADE=0"]), ("0x1002", "0x743f", []), ("0x1002", "0x74a0", []),
    ("0x1002", "0x163f", []), ("0x10de", "0x7480", []), ("0x1002", "", [])])
def test_which_cards_need_to_be_told(tmp_path, vendor, device, expected):
    folder = tmp_path / "class/drm/card0/device"
    folder.mkdir(parents=True)
    (folder / "vendor").write_text(f"{vendor}\n")
    (folder / "device").write_text(f"{device}\n")
    assert drivers.without("fsr4", tmp_path) == expected and drivers.without("dlss", tmp_path) == []


@pytest.fixture
def rdna3(deck, monkeypatch):
    monkeypatch.setattr(drivers, "without", lambda kind: ["FSR4_UPGRADE=0"] if kind == "fsr4" else [])
    return deck


def test_off_really_means_off(rdna3):
    engine = rdna3.rig.engine
    assert steam(rdna3.rig) == ""  # nothing decided yet: Proton does what it does
    asyncio.run(engine.set_upgrade(APPID, 2))
    options = steam(rdna3.rig)
    assert options == "FSR4_UPGRADE=0 %command%"
    assert engine._driver_changed({"upgrade_choice": 2}) and not engine._driver_changed({})  # can be restored without any changed file
    asyncio.run(engine.set_upgrade(APPID, 1))
    options = steam(rdna3.rig, options)
    assert options == " ".join(FSR) + " %command%"
    asyncio.run(engine.set_upgrade(APPID, 0))
    assert steam(rdna3.rig, options) == ""


def test_too_slow_really_switches_it_off_and_that_is_no_trial(rdna3):
    options = session(rdna3, 22, session(rdna3, 12))
    assert options == "FSR4_UPGRADE=0 %command%" and record(rdna3)["upgrade"]["mode"] == "off"
    text, toasts = record(rdna3)["upgrade"]["text"], len(rdna3.rig.toasts)
    quick(rdna3, True)  # closed at once: has nothing to do with an upgrade that is off
    assert record(rdna3)["upgrade"]["text"] == text and len(rdna3.rig.toasts) == toasts


def test_the_players_own_option_is_not_contradicted(rdna3):
    own = "PROTON_FSR4_UPGRADE=1 FSR4_UPGRADE=1 %command%"
    assert session(rdna3, 12, own) == own
    assert session(rdna3, 12, own) == own and "Your own launch options" in record(rdna3)["upgrade"]["text"]


# ---------------------------------------------------------------- a game that does not start


def quick(deck, seen, problem=None):
    """A session that ends before any gameplay."""
    engine = deck.rig.engine
    deck.problem = problem

    async def go():
        engine.launch_finished(APPID)
        if seen:
            deck.rig.running.add(APPID)

            async def nothing(appid, meter, limit):
                if problem:
                    raise problem
                await asyncio.Event().wait()

            fps.measure = nothing
            await engine.watch_fps()
            await asyncio.sleep(0)
            deck.rig.running.clear()
            await engine.watch_fps()
        await engine.game_closed(APPID)

    asyncio.run(go())


@pytest.mark.parametrize("seen", [True, False])
@pytest.mark.parametrize("chosen", [True, False])
def test_a_game_that_closes_at_once_loses_the_upgrade(deck, seen, chosen):
    options = session(deck, 12)
    if chosen:
        asyncio.run(deck.rig.engine.set_upgrade(APPID, 1))
        options = steam(deck.rig, options)
    quick(deck, seen)
    assert record(deck)["upgrade"]["mode"] == "off" and record(deck)["upgrade_choice"] == 0
    assert "closed right after its start" in deck.rig.toasts[-1] and steam(deck.rig, options) == ""


def test_the_end_of_the_session_before_does_not_count(deck):
    options = session(deck, 12)
    asyncio.run(deck.rig.engine.game_closed(APPID))  # Steam reports it late, when the upgrade is already set
    assert record(deck)["upgrade"]["mode"] == "new" and options


def test_without_gamescope_nobody_can_tell(deck):
    session(deck, 12)
    quick(deck, True, fps.Unavailable("no Game Mode"))
    assert record(deck)["upgrade"]["mode"] == "new"


def test_once_it_ran_a_short_session_is_fine(deck):
    options = session(deck, 12)
    session(deck, 16, options)
    quick(deck, True)
    quick(deck, False)
    assert record(deck)["upgrade"]["mode"] == "kept"


def test_unloading_the_plugin_is_not_a_failed_start(deck):
    session(deck, 12)

    async def go():
        deck.rig.engine.launch_finished(APPID)
        deck.rig.running.add(APPID)
        await deck.rig.engine.watch_fps()
        await deck.rig.engine.stop()

    asyncio.run(go())
    assert record(deck)["upgrade"]["mode"] == "new"


def test_the_failed_start_is_noticed_without_word_from_steam(deck):
    session(deck, 12)
    deck.rig.engine.game_closed = lambda appid: asyncio.sleep(0)
    quick(deck, True)
    assert record(deck)["upgrade"]["mode"] == "off"


# ---------------------------------------------------------------- the player's choice


def choose(deck, choice):
    return asyncio.run(deck.rig.engine.set_upgrade(APPID, choice))


def test_choices(deck):
    session(deck, 25)
    assert choose(deck, 1)["ok"] and record(deck)["fps"] == {}
    options = steam(deck.rig, "-novid")
    assert options == " ".join(FSR) + " %command% -novid"
    options = session(deck, 40, options)
    assert options.startswith(FSR[0]) and record(deck)["upgrade"]["mode"] == "chosen"  # even if it is slow
    measured = record(deck)["fps"]
    assert measured and choose(deck, 3)["ok"] and record(deck)["fps"] == measured
    options = steam(deck.rig, options)
    assert "FSR_WATERMARK=1" in options
    deck.rig.close()
    asyncio.run(deck.rig.engine.enqueue(APPID, "manual"))
    asyncio.run(deck.rig.drain())
    assert "you chose it" in record(deck)["upgrade"]["text"]  # still so after optimizing again
    assert choose(deck, 2)["ok"] and steam(deck.rig, options) == "-novid"
    assert session(deck, 10) == ""  # Off means off, whatever room there is


def test_a_chosen_upgrade_still_follows_the_driver_switch_and_leaves_non_steam_games_alone(deck):
    engine = deck.rig.engine
    choose(deck, 1)
    assert engine._upgrade_env(record(deck)) == FSR
    game = engine.installed[APPID]
    engine.installed[APPID] = type("Shortcut", (), {"shortcut": True})()
    assert engine._upgrade_env(record(deck)) == []
    engine.installed[APPID] = game
    engine.settings.driver = False
    assert engine._upgrade_env(record(deck)) == []


def test_a_game_that_gets_fsr_with_an_update(rig, play, world):  # noqa: F811
    asyncio.run(play.session(25))
    play.rig = rig
    assert record(play)["upgradable"] == ""
    world.write(world.install / "amd_fidelityfx_dx12.dll", "MZ")
    asyncio.run(play.session(16))
    assert record(play)["upgradable"] == "fsr4"


def test_the_same_choice_again_keeps_the_measurement(deck):
    session(deck, 25)
    measured = record(deck)["fps"]
    assert measured and choose(deck, 0)["ok"] and record(deck)["fps"] == measured


def test_wrong_choices(deck):
    assert not choose(deck, 4)["ok"] and not choose(deck, -1)["ok"]
    assert not asyncio.run(deck.rig.engine.set_upgrade("5", 1))["ok"]
    record(deck)["upgradable"] = ""
    assert not choose(deck, 1)["ok"] and not record(deck).get("upgrade_choice")


def test_the_panel_never_claims_more_than_is_true(deck):
    engine = deck.rig.engine
    shown = lambda: engine.state()["games"][0]["upgrade"]  # noqa: E731
    choose(deck, 1)
    assert "is on" in shown()["text"]
    engine.settings.driver = False
    assert shown() == {} and not choose(deck, 3)["ok"] and choose(deck, 2)["ok"]
    engine.settings.driver = True
    choose(deck, 1)
    engine.hardware = {**engine.hardware, "model": "", "gpu": "Intel"}
    assert shown() == {}
    engine.hardware["model"] = "deck_oled"
    session(deck, 22, session(deck, 12))
    record(deck).update(upgrade_choice=0, upgrade={"mode": "off", "text": "cost too much"})
    assert shown()["text"] == "cost too much"


def test_non_steam_games_have_no_choice(deck):
    engine, game = deck.rig.engine, deck.rig.engine.installed[APPID]
    scan, other = deck.rig.world.scan(), type("Other", (), {"shortcut": True})()
    assert engine._upgradable(game, scan, []) == "fsr4" and engine._upgradable(other, scan, []) == ""


def test_restore_takes_it_out(deck):
    options = session(deck, 12)
    result = asyncio.run(deck.rig.engine.restore(APPID))
    assert result["ok"] and "river settings reset" in result["message"] and steam(deck.rig, options) == ""


def test_a_new_attempt_after_optimizing_again(deck):
    session(deck, 22, session(deck, 12))
    assert record(deck)["upgrade"]["mode"] == "off"
    asyncio.run(deck.rig.engine.enqueue(APPID, "manual"))
    asyncio.run(deck.rig.drain())
    assert record(deck)["upgrade"] == {}


def test_a_new_driver_makes_the_old_numbers_worthless(deck):
    session(deck, 12)
    deck.rig.engine._measure_again(record(deck))
    assert "fps" not in record(deck)["upgrade"]


def test_nvidia_gets_the_file_and_the_preset(rig, play, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(drivers, "versions", lambda: RTX["drivers"])
    world.write(world.install / "nvngx_dlss.dll", "MZ")
    rig.hardware.update(RTX, model="")
    asyncio.run(play.session(25))
    play.rig = rig
    assert choose(play, 3)["ok"]
    options = steam(rig)
    for part in ("PROTON_ENABLE_NGX_UPDATER=1", "SR_OVERRIDE=on", "render_preset_latest", "DLSSIndicator=1024"):
        assert part in options
    rig.engine.hardware = {**rig.engine.hardware, "gpu": "AMD", "drivers": {"Mesa": "26"}}
    assert steam(rig, options) == ""  # another graphics card


# ---------------------------------------------------------------- Unreal's own anti-aliasing


@pytest.mark.parametrize("key, value, fine", [
    ("r.TemporalAACurrentFrameWeight", "0.08", True), ("r.TemporalAACurrentFrameWeight", "0.01", False),
    ("r.TemporalAACurrentFrameWeight", "0.5", False), ("r.TSR.Velocity.WeightClampingSampleCount", "2", True),
    ("r.TSR.Velocity.WeightClampingSampleCount", "0", False), ("r.TSR.Velocity.WeightClampingSampleCount", "32", False)])
def test_history_settings_stay_in_a_sane_range(key, value, fine):
    edit = {"section": "SystemSettings", "key": key, "value": value, "reason": ""}
    patch = patcher.patch_text("[Core.System]\nPaths=x\n", "Engine.ini", [edit], patcher.Context(), unreal=True)
    assert bool(patch.applied) == fine and bool(patch.rejected) != fine


def test_the_ai_hears_about_them():
    assert "r.TemporalAACurrentFrameWeight" in "".join(prompt.stack_rules(patcher.Context()))
