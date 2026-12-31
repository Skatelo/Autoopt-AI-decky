"""The whole pipeline on a synthetic Steam tree, with only the network faked."""
import asyncio
import json
import logging
import stat
import time

import pytest
from conftest import APPID, UE_DIR, USER_SETTINGS

from autoopt import ai_client, detector, drivers, engine as engine_module, fps, net
from autoopt.engine import Engine

KEY = "AIza-secret-1234567890"
CONFIG = f"prefix/{UE_DIR}/GameUserSettings.ini"
ENGINE_INI = f"prefix/{UE_DIR}/Engine.ini"


def gemini(edits, sources=("steamdeckhq.com",), tested=True):
    text = json.dumps({"edits": edits, "summary": "Tuned.", "tested": tested, "sources": list(sources)})
    notes = [{"type": "url_citation", "title": s, "url": f"https://{s}"} for s in sources]
    return {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": text, "annotations": notes}]}]}


def edit(key, value, section, file=CONFIG):
    return {"file": file, "section": section, "key": key, "value": value, "reason": "r"}


GOOD = [
    edit("sg.ShadowQuality", "1", "ScalabilityGroups"),
    edit("sg.TextureQuality", "3", "ScalabilityGroups"),
    edit("r.VolumetricFog", "0", "SystemSettings", ENGINE_INI),
]


class Rig:
    def __init__(self, world, monkeypatch):
        self.world, self.events, self.running = world, [], set()
        monkeypatch.setattr(engine_module, "SETTLE_SECONDS", 0)
        # The model lookup has its own tests; here every request is one paid AI call.
        monkeypatch.setattr(ai_client, "_newest", {"gemini": ("gemini-helium", time.time())})
        monkeypatch.setattr(detector, "running_games", lambda *_: set(self.running))
        self.hardware = {"model": "deck_oled", "name": "Steam Deck OLED", "cpu": "", "gpu": "AMD Custom GPU 0932", "ram_mb": 14000, "vram_mb": 1024, "resolution": "1280x800",
                         "refresh_hz": 90, "external_display": False}
        monkeypatch.setattr(detector, "detect_hardware", lambda: self.hardware)
        self.versions, self.system = {"AMD Vulkan driver": "26.1.2-1", "Mesa": "26.1.2-1", "Linux kernel": "7.2"}, "SteamOS 3.9.5"
        monkeypatch.setattr(drivers, "versions", lambda: dict(self.versions))
        monkeypatch.setattr(drivers, "system", lambda: self.system)
        self.engine = self.new_engine()
        self.engine.settings.update({"provider": "gemini", "api_key": KEY})

    def new_engine(self):
        async def emit(event, record, toast):
            json.dumps(record)
            self.events.append((record["status"], toast))

        return Engine(home=self.world.home, decky_home=self.world.decky, settings_dir=self.world.settings, emit=emit,
                      log=logging.getLogger("decky"))

    async def drain(self):
        while not self.engine._queue.empty():
            await self.engine._work_once()

    def close(self, appid=APPID):
        async def go():
            await self.engine.game_closed(appid)
            await self.drain()

        asyncio.run(go())
        return self.engine.store.games.get(appid, {})

    @property
    def asked(self):
        """Requests to the AI, which are the ones that cost something."""
        return [call for call in self.web.calls if "json_body" in call]

    @property
    def toasts(self):
        return [toast for _, toast in self.events if toast]


@pytest.fixture
def rig(world, monkeypatch, web):
    web.routes["googleapis"] = gemini(GOOD)
    rig = Rig(world, monkeypatch)
    rig.web = web
    return rig


def test_state_carries_the_hidden_cores_report(rig, monkeypatch):
    report = {"findings": [{"state": "possible", "label": "x", "detail": "y", "url": "u"}]}
    monkeypatch.setattr(engine_module.cores, "report", lambda *args, **kwargs: report)
    assert rig.engine.state()["cores"] == report


def test_first_close_optimizes_once_and_only_once(rig, caplog):
    caplog.set_level(logging.DEBUG)
    record = rig.close()
    assert record["status"] == "optimized" and record["sources"] == ["steamdeckhq.com"]
    assert rig.world.config.read_bytes().decode() == USER_SETTINGS.replace("ShadowQuality=3", "ShadowQuality=1").replace("TextureQuality=2", "TextureQuality=3")
    assert "[SystemSettings]\nr.VolumetricFog=0\n" in rig.world.engine_ini.read_text()
    assert rig.toasts == ["Auto-Optimized Test Game (Max Visuals + FPS)"]
    assert (rig.world.settings / "backups" / APPID / CONFIG).read_bytes() == USER_SETTINGS.encode()

    rig.close()
    assert len(rig.asked) == 1
    rig.engine = rig.new_engine()  # still remembered after a restart
    rig.close()
    assert len(rig.asked) == 1

    assert KEY not in caplog.text
    assert KEY not in json.dumps(rig.engine.state())
    for path in rig.world.settings.glob("*.json"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_prompt_has_context_but_no_private_data(rig):
    rig.world.launch_options("~/.local/bin/mako-run %command%")
    rig.close()
    body = rig.asked[0]["json_body"]
    assert body["tools"] == [{"type": "google_search"}]
    for part in ("Test Game", "Steam Deck OLED", '"refresh_hz": 90', "MAKO", "sg.ShadowQuality = 3", "UNREAL_ENGINE_INI"):
        assert part in body["input"]
    assert "SecretName" not in body["input"] and str(rig.world.home) not in body["input"]


def test_free_gemini_key_falls_back_to_free_sources(rig):
    refused = net.HttpError(429, "{}", 30.0)
    rig.web.routes["googleapis"] = lambda k: refused if "tools" in k["json_body"] else gemini(GOOD, ["protondb.com"])
    rig.web.routes["protondb.com/api"] = {"tier": "gold", "trendingTier": "gold", "total": 9}
    record = rig.close()
    assert record["status"] == "optimized" and record["sources"] == ["protondb.com"]
    asked = [call["json_body"] for call in rig.web.calls if "googleapis" in call["url"]]
    assert len(asked) == 2 and "ProtonDB tier gold" in asked[1]["input"]


def test_stack_rules_are_enforced_and_neighbours_untouched(rig):
    rig.world.config.write_bytes(USER_SETTINGS.replace("Generation=False", "Generation=True").encode())
    options = rig.world.launch_options("~/.local/bin/mako-run %command%")
    opti = rig.world.write(rig.world.install / "OptiScaler.ini", "[FrameGen]\nFGInput=auto\n")
    before = options.read_bytes(), opti.read_bytes()
    rig.web.routes["googleapis"] = gemini([edit("bMotionBlur", "True", "/Script/Game.GameUserSettings"),
                                           edit("FGInput", "dlssg", "FrameGen", "install/OptiScaler.ini")])
    record = rig.close()
    text = rig.world.config.read_text()
    assert "bUseVSync=False" in text and "bMotionBlur=False" in text and "bFrameGeneration=False" in text
    assert (options.read_bytes(), opti.read_bytes()) == before
    assert record["rejected"] == 2 and {item["id"] for item in record["stack"]} == {"mako", "optiscaler"}


def test_restore_and_no_automatic_rerun(rig):
    rig.close()
    result = asyncio.run(rig.engine.restore(APPID))
    assert result["ok"] and rig.world.config.read_bytes() == USER_SETTINGS.encode()
    assert rig.close()["status"] == "restored" and len(rig.asked) == 1

    async def manual():
        assert await rig.engine.enqueue(APPID, "manual")
        await rig.drain()

    asyncio.run(manual())
    assert rig.engine.store.games[APPID]["status"] == "optimized" and len(rig.asked) == 2


def test_install_watcher_takes_a_baseline_then_queues_new_games(rig):
    async def go():
        await rig.engine.watch_installs()
        assert rig.engine._queue.empty()
        rig.world.add_game("77", "Fresh", rig.world.steam, flags=1026)
        await rig.engine.watch_installs()
        assert rig.engine._queue.empty()  # still downloading
        rig.world.add_game("77", "Fresh", rig.world.steam)
        await rig.engine.watch_installs()
        assert rig.engine._queue.qsize() == 1
        await rig.drain()

    asyncio.run(go())
    assert rig.engine.store.games["77"]["status"] == "no_config" and not rig.web.calls


def test_running_game_is_never_written(rig):
    async def go():
        rig.running.add(APPID)
        await rig.engine._refresh()
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        assert rig.engine.store.games[APPID]["status"] == "waiting" and not rig.web.calls
        await rig.engine.tick()
        rig.running.clear()
        await rig.engine.tick()
        await rig.drain()

    asyncio.run(go())
    assert rig.engine.store.games[APPID]["status"] == "optimized"


def test_game_started_during_the_ai_call(rig):
    def answer(_):
        rig.running.add(APPID)
        return gemini(GOOD)

    rig.web.routes["googleapis"] = answer
    assert rig.close()["status"] == "waiting"
    assert rig.world.config.read_bytes() == USER_SETTINGS.encode()


def test_launch_end_event_alone_is_enough(rig):
    async def go():
        rig.engine.launch_finished(APPID)
        rig.running.add(APPID)
        await rig.engine.tick()
        rig.running.clear()
        await rig.engine.tick()
        await rig.drain()

    asyncio.run(go())
    assert rig.engine.store.games[APPID]["status"] == "optimized"


def test_auto_off_only_allows_manual_runs(rig):
    rig.engine.settings.auto_optimize = False
    assert rig.close() == {} and not rig.web.calls
    assert asyncio.run(rig.engine.enqueue(APPID, "manual"))


def test_missing_key_waits_and_continues_after_saving_one(rig):
    rig.engine.settings.api_keys.clear()
    assert rig.close()["status"] == "needs_key"

    async def go():
        rig.engine.settings.update({"api_key": KEY})
        await rig.engine.keys_changed()
        await rig.drain()

    asyncio.run(go())
    assert rig.engine.store.games[APPID]["status"] == "optimized"


def test_offline_is_retried_later(rig, monkeypatch):
    async def instant(_):
        return None

    monkeypatch.setattr(ai_client.asyncio, "sleep", instant)
    rig.web.routes["googleapis"] = net.NetworkError("offline")
    record = rig.close()
    assert record["status"] == "error" and record["retry_at"] > 0
    assert rig.world.config.read_bytes() == USER_SETTINGS.encode()
    rig.web.routes["googleapis"] = gemini(GOOD)
    record["retry_at"] = 1

    async def go():
        await rig.engine.tick()
        await rig.drain()

    asyncio.run(go())
    assert rig.engine.store.games[APPID]["status"] == "optimized"


def test_prose_instead_of_json_never_touches_files(rig):
    rig.web.routes["googleapis"] = {"status": "completed", "steps": [
        {"type": "model_output", "content": [{"type": "text", "text": "I would lower shadows."}]}]}
    assert rig.close()["status"] == "error"
    assert len(rig.asked) == 2  # asked once more, then gave up
    assert rig.world.config.read_bytes() == USER_SETTINGS.encode()


def test_a_game_that_keeps_failing_stops_costing_credit(rig):
    rig.web.routes["googleapis"] = gemini([{"bad": 1}])
    for _ in range(8):
        rig.close()
    assert len(rig.asked) == 2 * engine_module.MAX_FAILURES
    assert asyncio.run(rig.engine.enqueue(APPID, "manual"))


def test_partly_failed_restore_is_not_reoptimized_automatically(rig):
    rig.close()
    (rig.world.settings / "backups" / APPID / CONFIG).write_bytes(b"rot")
    result = asyncio.run(rig.engine.restore(APPID))
    assert not result["ok"] and "damaged" in result["message"]
    rig.close()
    assert len(rig.asked) == 1


def test_restore_wins_over_a_run_that_was_already_queued(rig):
    async def scenario():
        engine = rig.engine
        await engine._refresh()
        engine.backups.add(APPID, CONFIG, rig.world.config.read_bytes())
        await engine._lock.acquire()  # a restore is in progress...
        await engine.enqueue(APPID, "close")
        worker = asyncio.create_task(engine._work_once())  # ...while the worker picks the game up
        await asyncio.sleep(0.05)
        engine._lock.release()
        engine.store.games[APPID].update(rolled_back=True, status="restored")
        await asyncio.wait_for(worker, 10)

    asyncio.run(scenario())
    assert not rig.web.calls
    assert rig.engine.store.games[APPID]["status"] == "restored"


def test_other_providers_get_presearched_snippets(rig):
    rig.engine.settings.update({"provider": "deepseek", "api_key": KEY, "search_provider": "tavily", "search_key": "tvly"})
    rig.web.routes["api.tavily.com"] = {"results": [{"title": "Guide", "url": "https://steamdeckhq.com/x", "content": "Use low shadows"}]}
    content = json.dumps({"edits": GOOD, "summary": "", "sources": ["https://www.steamdeckhq.com/x", "invented.com"]})
    rig.web.routes["deepseek"] = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
    record = rig.close()
    body = next(c for c in rig.web.calls if "deepseek" in c["url"])["json_body"]
    assert "Use low shadows" in body["messages"][1]["content"]
    assert record["sources"] == ["steamdeckhq.com"]  # only sites that were really retrieved


def test_web_search_off_means_no_search(rig):
    rig.engine.settings.web_search = False
    rig.close()
    assert "tools" not in rig.asked[0]["json_body"]


def test_ejected_card_is_not_an_uninstall_but_a_reinstall_is_new(rig):
    async def go():
        await rig.engine.watch_installs()
        await rig.engine.game_closed(APPID)
        await rig.drain()
        steamapps = rig.world.card / "steamapps"
        steamapps.rename(rig.world.card / "gone")
        for _ in range(3):
            await rig.engine.watch_installs()
        assert rig.engine.store.games[APPID]["status"] == "optimized"
        (rig.world.card / "gone").rename(steamapps)
        manifest = steamapps / f"appmanifest_{APPID}.acf"
        text = manifest.read_text()
        manifest.unlink()
        for _ in range(3):
            await rig.engine.watch_installs()
        assert rig.engine.store.games[APPID]["status"] == "uninstalled"
        manifest.write_text(text)
        await rig.engine.watch_installs()
        assert rig.engine._queue.qsize() == 1

    asyncio.run(go())


def test_real_background_tasks_start_and_stop(rig):
    async def go():
        await rig.engine.start()
        await rig.engine.game_closed(APPID)
        for _ in range(200):
            if rig.engine.store.games.get(APPID, {}).get("status") == "optimized":
                break
            await asyncio.sleep(0.02)
        await rig.engine.stop()

    asyncio.run(go())
    assert rig.engine.store.games[APPID]["status"] == "optimized"


# ---------------------------------------------------------------- FPS before and after


class Play:
    """Sessions with a faked gamescope that shows frames of a fixed length."""

    def __init__(self, rig, monkeypatch):
        self.rig, self.ms, self.problem, self.even = rig, 25, None, False

        async def measure(appid, meter, limit):
            if self.problem:
                raise self.problem
            while meter.seconds < min(300, limit):
                meter.add(self.ms * (1 if self.even else 0.7 + 0.3 * (meter.frames % 3)))
            await asyncio.Event().wait()

        monkeypatch.setattr(fps, "measure", measure)

    async def session(self, ms, close=True):
        engine, self.ms = self.rig.engine, ms
        self.rig.running.add(APPID)
        await engine._refresh()
        await engine.watch_fps()
        await asyncio.sleep(0)
        assert engine.state()["measuring"] == ([] if self.problem else [APPID])
        self.rig.running.clear()
        if close:
            await engine.game_closed(APPID)
            await self.rig.drain()
        await engine.watch_fps()
        return self.shown()

    def shown(self):
        return next(g for g in self.rig.engine.state()["games"] if g["appid"] == APPID).get("fps")


@pytest.fixture
def play(rig, monkeypatch):
    return Play(rig, monkeypatch)


def test_first_session_is_before_and_the_next_is_after(rig, play):
    async def go():
        shown = await play.session(25)
        # Optimizing started before the watcher noticed the exit, and still the session counts as "before".
        assert rig.engine.store.games[APPID]["status"] == "optimized"
        assert shown["before"]["average"] == 40 and shown["after"] is None and not shown["verdict"]
        shown = await play.session(20)
        assert (shown["before"]["average"], shown["after"]["average"], shown["verdict"]) == (40, 50, "better")
        await play.session(20)  # a second session adds up, without a second toast
        assert play.shown()["after"]["minutes"] == 10

    asyncio.run(go())
    assert rig.toasts[1:] == ["Test Game: 40 → 50 FPS after optimizing"]
    assert "bins" not in json.dumps(rig.engine.state())
    rig.engine = rig.new_engine()  # remembered after a restart
    assert rig.engine.state()["games"][0]["fps"]["verdict"] == "better"


def test_restore_measures_the_original_again_and_new_changes_start_over(rig, play):
    async def go():
        await rig.engine._refresh()
        await rig.engine.enqueue(APPID, "manual")  # optimized before it was ever played
        await rig.drain()
        shown = await play.session(20)
        assert shown["before"] is None and "restore the backup" in shown["text"]
        assert (await rig.engine.restore(APPID))["ok"]
        shown = await play.session(25)
        assert (shown["before"]["average"], shown["after"]["average"]) == (40, 50)
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        assert play.shown()["before"]["average"] == 40 and play.shown()["after"] is None
        assert (await play.session(30))["verdict"] == "worse"

    asyncio.run(go())


def test_measuring_stops_at_the_limit_and_survives_unload(rig, play):
    async def go():
        for _ in range(8):
            await play.session(25, close=False)
        assert play.shown()["before"]["minutes"] == 30
        rig.running.add(APPID)
        rig.engine.store.games[APPID]["fps"] = {}
        await rig.engine.watch_fps()
        await asyncio.sleep(0)
        await rig.engine.stop()
        assert play.shown()["before"]["minutes"] == 5

    asyncio.run(go())


def test_games_still_get_optimized_when_fps_cannot_be_measured(rig, play):
    play.problem = fps.Unavailable("Update SteamOS")
    assert asyncio.run(play.session(25)) is None
    assert rig.engine.store.games[APPID]["status"] == "optimized"
    assert rig.engine.state()["fps_problem"] == "Update SteamOS"


def test_generated_frames_are_mentioned(rig, play):
    rig.world.launch_options("~/.local/bin/mako-run %command%")

    async def go():
        await play.session(25)
        return await play.session(12)

    assert "Frame generation is on" in asyncio.run(go())["text"]


def test_reopening_right_after_optimizing_starts_the_after_side(rig, play):
    async def go():
        engine = rig.engine
        rig.running.add(APPID)
        await engine._refresh()
        await engine.watch_fps()
        await asyncio.sleep(0)
        rig.running.clear()
        await engine.game_closed(APPID)
        await rig.drain()
        rig.running.add(APPID)  # open again before the watcher ever saw it closed
        play.ms = 20
        await engine.watch_fps()
        await asyncio.sleep(0)
        rig.running.clear()
        await engine.watch_fps()
        shown = play.shown()
        assert (shown["before"]["average"], shown["after"]["average"]) == (40, 50)

    asyncio.run(go())


def test_a_second_run_without_changes_keeps_measuring_after(rig, play, monkeypatch):
    monkeypatch.setattr(engine_module, "MAX_TUNES", 0)

    async def go():
        await play.session(25)
        await play.session(20)
        rig.web.routes["googleapis"] = gemini([])
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        assert rig.engine.store.games[APPID]["changes"] == []
        shown = await play.session(20)
        assert (shown["before"]["minutes"], shown["after"]["minutes"]) == (5, 10)

    asyncio.run(go())


def test_uninstalling_forgets_the_measurement(rig, play):
    async def go():
        await rig.engine.watch_installs()
        await play.session(25)
        await play.session(20)
        (rig.world.card / "steamapps" / f"appmanifest_{APPID}.acf").unlink()
        for _ in range(3):
            await rig.engine.watch_installs()

    asyncio.run(go())
    record = rig.engine.store.games[APPID]
    assert record["status"] == "uninstalled" and record["fps"] == {} and not rig.engine._tuned(record)


@pytest.mark.parametrize("key, value, mentioned", [
    ("bFrameGeneration", "True", True), ("bFrameGeneration", "False", False), ("sg.ShadowQuality", "1", False),
])
def test_only_frame_generation_that_was_turned_on_is_mentioned(rig, play, key, value, mentioned):
    async def go():
        await play.session(25)
        rig.engine.store.games[APPID].update(stack=[], changes=[{"key": key, "new": value}])
        return await play.session(12)

    assert ("Frame generation is on" in asyncio.run(go())["text"]) == mentioned
