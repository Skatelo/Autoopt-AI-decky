"""Choosing closed games, predicting settings for new ones, and correcting them after play tests."""
import asyncio
import json
import shutil
import types

import pytest
from conftest import APPID
from test_any_game import TIP, advice
from test_engine import CONFIG, GOOD, Play, Rig, edit, gemini, play, rig  # noqa: F401

from autoopt import ai_client, detector, engine as engine_module, fps, patcher, prompt, search

LOWER = [edit("sg.ShadowQuality", "0", "ScalabilityGroups")]


@pytest.fixture
def load(monkeypatch):
    """How busy the graphics card is."""
    box = {"value": 97}
    monkeypatch.setattr(detector, "gpu_busy", lambda *_: box["value"])
    return box


async def watched(play, ms):  # noqa: F811
    """A session in which the graphics card load is sampled too."""
    engine, play.ms = play.rig.engine, ms
    play.rig.running.add(APPID)
    await engine._refresh()
    await engine.watch_fps()
    await asyncio.sleep(0)
    await engine.watch_fps()
    play.rig.running.clear()
    await engine.game_closed(APPID)
    await play.rig.drain()
    await engine.watch_fps()
    await play.rig.drain()
    return engine.store.games[APPID]


async def optimized(rig):  # noqa: F811
    await rig.engine._refresh()
    await rig.engine.enqueue(APPID, "manual")
    await rig.drain()
    assert rig.engine.store.games[APPID]["status"] == "optimized"


# ---------------------------------------------------------------- choosing games


def test_only_the_chosen_closed_games_are_optimized(rig, world):  # noqa: F811
    world.add_game("77", "Other", world.card)
    rig.engine.settings.auto_optimize = False

    async def go():
        assert (await rig.engine.pick([APPID, APPID, "999"])) == {
            "ok": True, "message": "1 game queued. You can keep using the device."}
        assert not (await rig.engine.pick([APPID]))["ok"]  # already queued
        await rig.drain()

    asyncio.run(go())
    assert rig.close("77").get("status") != "optimized"  # not chosen
    assert rig.engine.store.games[APPID]["status"] == "optimized" and len(rig.asked) == 1
    assert b"sg.ShadowQuality=1" in world.config.read_bytes()


def test_choosing_needs_a_key(rig):  # noqa: F811
    rig.engine.settings.api_keys.clear()
    assert "API key" in asyncio.run(rig.engine.pick([APPID]))["message"]
    assert rig.engine._queue.empty()


def test_a_provider_at_its_limit_is_not_asked_for_every_other_game(rig, world, monkeypatch):  # noqa: F811
    for appid in ("77", "78"):
        world.add_game(appid, f"Other {appid}", world.card)

    async def busy(*_, **__):
        asked.append(1)
        raise ai_client.Unavailable("busy")

    asked = []
    monkeypatch.setattr(ai_client, "complete", busy)

    async def go():
        await rig.engine.pick([APPID, "77", "78"])
        await rig.drain()
        games = rig.engine.store.games
        assert [games[a]["status"] for a in (APPID, "77", "78")] == ["error", "postponed", "postponed"] and len(asked) == 1
        assert games["77"]["retry_at"] == games[APPID]["retry_at"] > 0
        for record in games.values():
            record["retry_at"] = 1
        await rig.engine.tick()
        assert rig.engine._queue.qsize() == 3

    asyncio.run(go())


@pytest.mark.parametrize("text, wait", [("Please retry in 16h4m33s or upgrade.", 57873), ("Please retry in 12.5s.", 12.5), ("Slow down.", 0)])
def test_the_providers_waiting_time_is_understood(text, wait):
    from autoopt import net

    error = net.HttpError(429, json.dumps({"error": {"message": text}}), None)
    settings = types.SimpleNamespace(redact=lambda value: value)
    assert ai_client._explain(error, settings).wait == wait


def test_a_daily_limit_does_not_use_up_the_attempts(rig, world, monkeypatch):  # noqa: F811
    world.add_game("77", "Other", world.card)
    problem = ai_client.Unavailable("limit")
    problem.wait = 57873

    async def limited(*_, **__):
        raise problem

    monkeypatch.setattr(ai_client, "complete", limited)

    async def go():
        await rig.engine.pick([APPID, "77"])
        await rig.drain()
        games = rig.engine.store.games
        for _ in range(6):
            games[APPID]["retry_at"] = games["77"]["retry_at"] = 1
            await rig.engine.tick()
            await rig.drain()
            assert games[APPID]["retry_at"] > patcher.now() + 57000 and not games[APPID]["attempts"]
        assert games["77"]["status"] == "postponed" and "in about 16 hours" in games["77"]["message"]

    asyncio.run(go())


# ---------------------------------------------------------------- games that were never started


def test_a_new_game_gets_a_prediction_and_real_edits_after_the_first_session(rig, world):  # noqa: F811
    hidden = world.user.parents[3]
    shutil.move(hidden, world.home / "later")
    rig.web.routes["googleapis"] = advice([TIP])
    rig.engine.settings.auto_optimize = False

    async def predict():
        await rig.engine.pick([APPID])
        await rig.drain()

    asyncio.run(predict())
    record = rig.engine.store.games[APPID]
    assert record["status"] == "advice" and record["message"].startswith("Not started yet") and record["advice"]
    assert not hidden.exists()  # creating the Windows folder is Proton's job
    shutil.move(world.home / "later", hidden)
    rig.web.routes["googleapis"] = gemini(GOOD)
    record = rig.close()
    assert record["status"] == "optimized" and record["advice"] == [] and b"sg.ShadowQuality=1" in world.config.read_bytes()


@pytest.mark.parametrize("sources, tested, predicted", [
    ([], True, True), (["store.steampowered.com", "protondb.com"], True, True), (["steamdeckhq.com"], True, False),
    (["the-games-own-site.com"], False, True)])
def test_a_prediction_is_labelled(rig, sources, tested, predicted):  # noqa: F811
    rig.web.routes["googleapis"] = gemini(GOOD, sources, tested)
    assert rig.close()["predicted"] is predicted


def test_the_ai_gets_what_the_machine_knows(rig, world, play, load):  # noqa: F811
    world.write(world.install / "Engine/Binaries/ThirdParty/AMD/ffx_fsr2_x64.dll", "MZ")
    world.write(world.install / "Game/Binaries/Win64/Game-Win64-Shipping.exe", "MZ")

    async def go():
        await rig.engine._refresh()
        rig.engine.store.update("5", name="Heavy Game", status="optimized", engine="Unity",
                                fps={"before": _meter(20, 97).saved()})
        await watched(play, 25)

    asyncio.run(go())
    text = rig.asked[0]["json_body"]["input"]
    assert "GOAL: at least 60 FPS" in text and "engine: Unreal Engine, built-in upscalers: FSR" in text
    assert "- Heavy Game (Unity): 20 FPS average" in text and "graphics card 97% busy" in text
    assert "PLAY TEST of this game" in text and "the graphics card is probably the limit" in text


# ---------------------------------------------------------------- play tests


def _meter(average, load=None, seconds=300, held=False):
    meter = fps.Meter()
    while meter.seconds < seconds:
        meter.add(1000 / average * (1 if held else 0.7 + 0.3 * (meter.frames % 3)))
    meter.add_load(load)
    return meter


@pytest.mark.parametrize("meter, deck, pc", [
    (_meter(30, 98), "slow", "slow"), (_meter(30, 40), "cpu", "cpu"), (_meter(30), "slow", "slow"),
    (_meter(40, 97), "slow", "slow"), (_meter(58, 95), "good", "good"), (_meter(70, 97), "good", "good"),
    (_meter(90, 97), "fast", "good"), (_meter(110, 97), "fast", "fast"), (_meter(110), "fast", "fast"),
    (_meter(60, 40), "good", "good"), (_meter(144, 97, held=True), "fast", "fast"),
    (_meter(60, 40, held=True), "fast", "capped"), (_meter(60, held=True), "good", "capped"),
    (_meter(60, 97, held=True), "good", "good"),
    (_meter(30, 40, held=True), "capped", "capped"), (_meter(30, held=True), "capped", "capped"),
    (_meter(30, 98, held=True), "slow", "slow"), (_meter(30, 98, seconds=60), "", "")])
def test_judging_a_play_test(meter, deck, pc):
    for saved in (meter, fps.Meter(meter.saved())):
        assert (fps.judge(saved, 60, 60), fps.judge(saved, 60, 102)) == (deck, pc)


@pytest.mark.parametrize("hardware, wanted", [
    ({"model": "deck_oled", "refresh_hz": 90}, (60, 60)), ({"model": "deck_lcd", "refresh_hz": 60}, (60, 60)),
    ({"model": "", "refresh_hz": 144}, (60, 102)), ({"refresh_hz": 30}, (30, 30)), ({}, (60, 60))])
def test_the_goal_fits_the_device(hardware, wanted):
    assert fps.goal(hardware) == wanted
    text, deck = prompt.goal(*wanted, hardware), hardware.get("model", "").startswith("deck")
    assert ("every FPS limit off" in text) is not deck and ("BALANCE" in text) is (wanted[1] > wanted[0])


@pytest.fixture
def fast_screen(rig):  # noqa: F811
    rig.hardware.update(model="generic", name="PC", refresh_hz=144)


def test_spare_speed_becomes_graphics_and_the_last_correction_is_kept(rig, play, fast_screen):  # noqa: F811
    async def go():
        await optimized(rig)
        assert "Aim for 60 to 102 FPS" in rig.asked[0]["json_body"]["input"]
        assert (await watched(play, 13))["test"] == "Play test: 77 FPS on average, the goal is 60 to 102. Goal reached."
        rig.engine.store.games[APPID]["fps"].pop("after")
        for number in range(4):  # an NVIDIA or Intel card: its load is unknown
            rig.web.routes["googleapis"] = gemini([edit("sg.TextureQuality", str(number % 2), "ScalabilityGroups")])
            record = await watched(play, 8)
            if not number:
                assert record["test"].endswith("the goal is 60 to 102. There is room for better graphics, so AutoOpt raises some settings.")
        assert record["tunes"] == engine_module.MAX_TUNES - 1 and record["test"].endswith("Goal reached.")
        rig.web.routes["googleapis"] = gemini(LOWER)
        rig.engine.store.games[APPID]["fps"].pop("after", None)
        assert (await watched(play, 25))["tunes"] == engine_module.MAX_TUNES

    asyncio.run(go())


def test_a_frame_limit_is_not_mistaken_for_spare_power(rig, play, load, fast_screen):  # noqa: F811
    async def go():
        await optimized(rig)
        load["value"], play.even = 40, True
        rig.web.routes["googleapis"] = gemini([])
        record = await watched(play, 16.7)
        assert "Switch off every FPS limit" in rig.asked[-1]["json_body"]["input"]
        assert "check Frame Limit in the Performance tab" in record["test"] and record["tunes"] == 0
        await watched(play, 16.7)
        assert len(rig.asked) == 2  # the limit is outside the game, so asking again is useless
        load["value"], play.even = 97, False  # the player lifted it
        record = await watched(play, 25)
        assert len(rig.asked) == 3 and "Play test: 40 FPS" in record["test"]  # not mixed with the limited sessions

    asyncio.run(go())


def test_a_slow_play_test_lowers_settings_and_restore_still_returns_the_original(rig, play, load):  # noqa: F811
    original = rig.world.config.read_bytes()

    async def go():
        await optimized(rig)
        rig.web.routes["googleapis"] = gemini(LOWER)
        record = await watched(play, 33)
        assert record["status"] == "optimized" and record["tunes"] == 1
        assert record["test"] == "Play test: 30 FPS on average, the goal is 60. AutoOpt lowers some settings."
        assert not record["fps"].get("after")  # new settings, new measurement
        change = next(c for c in record["changes"] if c["key"] == "sg.ShadowQuality")
        assert (change["old"], change["new"]) == ("3", "0") and len(record["changes"]) >= 3
        assert b"sg.ShadowQuality=0" in rig.world.config.read_bytes()
        assert "sg.ShadowQuality: 3 -> 1" in rig.asked[-1]["json_body"]["input"]
        assert (await rig.engine.restore(APPID))["ok"]

    asyncio.run(go())
    assert rig.world.config.read_bytes() == original


def test_corrections_end(rig, play, load):  # noqa: F811
    async def go():
        await optimized(rig)
        for number in range(6):
            rig.web.routes["googleapis"] = gemini([edit("sg.TextureQuality", str(number % 2), "ScalabilityGroups")])
            record = await watched(play, 33)
        assert record["tunes"] == engine_module.MAX_TUNES and record["test"].endswith("This is the best AutoOpt could find.")

    asyncio.run(go())
    assert len(rig.asked) == 1 + engine_module.MAX_TUNES


def test_a_correction_that_changes_nothing_says_so_and_is_not_repeated(rig, play, load):  # noqa: F811
    async def go():
        await optimized(rig)
        rig.web.routes["googleapis"] = gemini([])
        record = await watched(play, 33)
        assert record["test"] == "Play test: 30 FPS on average, the goal is 60. AutoOpt found nothing better to change."
        assert record["changes"]
        await watched(play, 33)

    asyncio.run(go())
    assert len(rig.asked) == 2


def test_a_good_play_test_costs_nothing(rig, play, load):  # noqa: F811
    async def go():
        await optimized(rig)
        assert (await watched(play, 16))["test"].endswith("Goal reached.")

    asyncio.run(go())
    assert len(rig.asked) == 1


def test_a_failed_correction_leaves_the_game_as_it_was(rig, play, load):  # noqa: F811
    async def go():
        await optimized(rig)
        before = rig.world.config.read_bytes()
        rig.web.routes["googleapis"] = gemini([{"bad": 1}])
        record = await watched(play, 33)
        assert record["status"] == "optimized" and "did not work" in record["message"] and not record.get("failures")
        assert rig.world.config.read_bytes() == before

    asyncio.run(go())


def test_a_restore_wins_over_a_queued_correction(rig, play, load):  # noqa: F811
    async def go():
        await optimized(rig)
        await rig.engine.enqueue(APPID, "tune")
        assert (await rig.engine.restore(APPID))["ok"]
        await rig.drain()
        assert rig.engine.store.games[APPID]["status"] == "restored"

    asyncio.run(go())
    assert len(rig.asked) == 1


def test_a_correction_waits_for_the_game_and_stays_a_correction(rig):  # noqa: F811
    async def go():
        await optimized(rig)
        rig.running.add(APPID)
        rig.web.routes["googleapis"] = gemini(LOWER)
        await rig.engine.enqueue(APPID, "tune")
        await rig.drain()
        assert rig.engine.store.games[APPID]["status"] == "waiting"
        rig.running.clear()
        await rig.engine.game_closed(APPID)
        await rig.drain()
        assert rig.engine.store.games[APPID]["tunes"] == 1

    asyncio.run(go())


@pytest.mark.parametrize("name, value, allowed", [
    ("Framerate Limit", "40 FPS", False), ("Frame Rate Limit", "60", False), ("Max FPS", "60 Hz", False),
    ("Framerate Limit", "90 FPS", True), ("Framerate Limit", "Unlimited", True), ("Framerate Limit", "Off", True)])
def test_no_fps_cap_below_the_refresh_rate_in_a_recommendation(name, value, allowed):
    context = patcher.Context(refresh_hz=90)
    if allowed:
        patcher.check(name, "", value, context)
    else:
        with pytest.raises(patcher.Reject):
            patcher.check(name, "", value, context)


def test_menu_settings_are_corrected_once_until_they_are_used(rig, world, play, load):  # noqa: F811
    for path in (world.config, world.engine_ini):
        path.unlink()
    rig.web.routes["googleapis"] = advice([TIP])

    async def go():
        await rig.engine._refresh()
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        rig.engine.store.update(APPID, tuned=True)  # the AI chose them in the game's menu
        record = await watched(play, 33)
        assert record["status"] == "advice" and record["tunes"] == 1 and "choose in the menu" in record["test"]
        await watched(play, 33)
        await watched(play, 33)
        assert record["tunes"] == 1

    asyncio.run(go())
    assert len(rig.asked) == 2


# ---------------------------------------------------------------- facts


def test_graphics_card_load(tmp_path):
    def card(name, vendor, busy=None):
        device = tmp_path / "class/drm" / name / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
        if busy is not None:
            (device / "gpu_busy_percent").write_text(f"{busy}\n")

    assert detector.gpu_busy(tmp_path) is None
    card("card0", "0x1002", 12)
    card("card1", "0x1002", 91)
    assert detector.gpu_busy(tmp_path) == 91
    card("card2", "0x10de")
    assert detector.gpu_busy(tmp_path) is None


@pytest.mark.parametrize("hardware, name", [
    ({"model": "deck_lcd"}, "Steam Deck"), ({"model": "steam_machine"}, "Steam Machine"), ({}, ""),
    ({"gpu": "AMD Raphael + NVIDIA GeForce RTX 4070"}, "NVIDIA GeForce RTX 4070"),
    ({"gpu": "AMD Radeon RX 7800 XT / 7700 XT"}, "AMD Radeon RX 7800 XT")])
def test_what_to_search_for(hardware, name):
    assert search.device(hardware) == name
    assert (name or "PC") in search.queries("Game", name)[0]


def test_steam_facts_for_a_game_bought_elsewhere(web):
    web.routes.update({
        "storesearch": {"items": [{"id": 9, "name": "New Game 2"}, {"id": 5, "name": "New Game"}]},
        "appdetails": {"5": {"data": {"release_date": {"date": "Dec 30, 2026"}, "genres": [{"description": "Action"}],
                                      "pc_requirements": {"minimum": "<ul><li><strong>Graphics:</strong> GTX 1070<br></li></ul>"}}}},
        "compatibilityreport": {"results": {"resolved_category": 2, "resolved_items": [
            {"loc_token": "#SteamDeckVerified_TestResult_DefaultConfigurationIsNotPerformant"}]}}})
    results, notes = asyncio.run(search.facts("New Game", ""))
    text = "\n".join(result.snippet for result in results)
    assert "Dec 30, 2026" in text and "GTX 1070" in text and "Steam Deck: playable (default configuration is not performant)" in text
    assert notes == ["protondb: HttpError"]


def test_steam_facts_survive_strange_answers(web):
    web.routes.update({"storesearch": {"items": []}, "appdetails": {"5": {"success": False}}, "compatibilityreport": {"results": []}})
    assert asyncio.run(search.facts("Unknown", "")) == ([], [])
    assert asyncio.run(search.facts("Unknown", "5"))[0] == []
