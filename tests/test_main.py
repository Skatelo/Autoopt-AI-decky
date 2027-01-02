import asyncio
import inspect
import logging
import re
from pathlib import Path

import pytest
from conftest import APPID

from test_pairing import mako, standalone

from autoopt import ai_client, drivers, net, pace
from autoopt.engine import Engine
from autoopt.store import Settings
from main import Plugin

KEY = "AIza-secret-1234567890"


@pytest.fixture
def plugin(world, monkeypatch):
    async def emit(*_):
        pass

    monkeypatch.setattr(ai_client, "_newest", {})
    plugin = Plugin()
    plugin.engine = Engine(home=world.home, decky_home=world.decky, settings_dir=world.settings, emit=emit,
                           log=logging.getLogger("decky"))
    return plugin


def test_saving_nothing_is_not_reported_as_saved(plugin):
    result = asyncio.run(plugin.save_keys({"provider": "gemini", "api_key": ""}))
    assert not result["ok"] and "No API key" in result["message"]


def test_save_then_test(plugin, web):
    web.routes["interactions"] = {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "OK"}]}]}
    assert asyncio.run(plugin.save_keys({"provider": "gemini", "api_key": f"{KEY}\n"}))["ok"]
    result = asyncio.run(plugin.test_connection())
    assert result["ok"] and "gemini-helium" in result["message"]
    assert all(call["headers"]["x-goog-api-key"] == KEY for call in web.calls)
    web.routes["interactions"] = net.HttpError(400, '{"error": {"message": "bad", "details": "API_KEY_INVALID"}}')
    result = asyncio.run(plugin.test_connection())
    assert not result["ok"] and "API key rejected" in result["message"] and KEY not in result["message"]


def test_wrong_search_key_is_reported(plugin, web):
    web.routes["interactions"] = {"status": "completed", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "OK"}]}]}
    web.routes["api.search.tinyfish.ai"] = net.HttpError(401, "")
    asyncio.run(plugin.save_keys({"provider": "gemini", "api_key": KEY, "search_provider": "tinyfish", "search_key": "tf-1"}))
    result = asyncio.run(plugin.test_connection())
    assert not result["ok"] and "The key works" in result["message"] and "TinyFish rejected the search key" in result["message"]
    plugin.engine.settings.web_search = False
    assert asyncio.run(plugin.test_connection())["ok"]


def test_driver_calls_from_the_ui(plugin, tmp_path):
    engine = plugin.engine
    env = drivers.OPTIONS["nvidia_gl_threads"]["env"]
    engine.store.update("5", name="x", driver=[{"env": env, "name": "a", "reason": "r"}])
    assert asyncio.run(plugin.driver_jobs()) == []  # the hardware is not known yet
    engine.hardware = {"gpu": "NVIDIA", "drivers": {"NVIDIA driver": "1"}}
    assert asyncio.run(plugin.driver_jobs()) == ["5"]
    options = asyncio.run(plugin.driver_options(5, "-novid"))  # Steam's UI has the AppID as a number
    assert options == f"{env} %command% -novid"
    asyncio.run(plugin.driver_written(5, options))
    assert asyncio.run(plugin.driver_jobs()) == []
    engine.hardware = {}  # after a restart, before the drivers were looked up: do not take the option out
    assert asyncio.run(plugin.driver_jobs()) == []


def test_the_frame_generation_choice_of_the_ui_is_kept(plugin):
    engine = plugin.engine
    assert not asyncio.run(plugin.set_framegen(5, 3))["ok"]  # never optimized
    engine.store.update("5", name="x", status="optimized")
    assert asyncio.run(plugin.set_framegen(5, 3))["ok"]  # the AppID can be a number here
    again = Engine(home=engine.home, decky_home=engine.decky_home, settings_dir=engine.settings_dir, emit=None, log=logging.getLogger("decky"))
    assert again.store.games["5"]["framegen"] == 3  # after a restart
    assert not asyncio.run(plugin.set_framegen(5, 9))["ok"] and engine.store.games["5"]["framegen"] == 3


def test_the_choice_of_the_upscaler_reaches_the_engine(plugin):
    plugin.engine.store.update("5", name="x", status="optimized", upgradable="fsr4")
    assert asyncio.run(plugin.set_upgrade(5, 2))["ok"] and plugin.engine.store.games["5"]["upgrade_choice"] == 2
    assert not asyncio.run(plugin.set_upgrade(5, 7))["ok"]


def test_what_looks_wrong_reaches_the_engine(plugin):
    plugin.engine.store.update("5", name="x", status="optimized")
    assert asyncio.run(plugin.set_artifact(5, 4))["ok"] and plugin.engine.store.games["5"]["artifact"] == 4


def test_what_the_screen_follows_and_steams_limit_reach_the_engine(plugin):
    engine = plugin.engine
    assert not asyncio.run(plugin.set_pace_by(5, pace.GAME))["ok"]  # unknown game
    engine.store.update("5", name="x", status="optimized")
    for by in (pace.GAME, pace.STEAM, pace.BOTH):
        assert asyncio.run(plugin.set_pace_by(5, by))["ok"]
        shown = next(game for game in asyncio.run(plugin.get_state())["games"] if game["appid"] == "5")
        assert shown["pace_by"] == by  # the panel shows it again
    asyncio.run(plugin.set_pace_by(5, pace.STEAM))
    again = Engine(home=engine.home, decky_home=engine.decky_home, settings_dir=engine.settings_dir, emit=None, log=logging.getLogger("decky"))
    assert again.store.games["5"]["pace_by"] == pace.STEAM  # after a restart
    for told, known in (((60, True), (60, True)), ((50, False), (50, False)), ((-1, False), None)):
        asyncio.run(plugin.steam_limit(*told))
        assert engine._steam == known


def test_everything_the_panel_calls_exists():
    names = re.findall(r'callable<.*>\("(\w+)"\)', (Path(__file__).parents[1] / "src/api.ts").read_text())
    assert {"set_pace_by", "steam_limit", "live"} <= set(names) and not [name for name in names if not hasattr(Plugin, name)]


def test_driver_news_reach_the_ui_once(plugin):
    plugin.engine.store.drivers = {"change": "Mesa 1 → 2", "told": False}
    plugin.engine._drivers_checked.set()
    assert "Mesa 1 → 2" in asyncio.run(plugin.driver_news())
    assert asyncio.run(plugin.driver_news()) == ""


def test_switching_driver_tuning_off_is_saved_and_lowers_the_clock(plugin, tmp_path):
    level = tmp_path / "level"
    level.write_text("high")
    tool = tmp_path / "steamosctl"
    tool.write_text(f'#!/bin/sh\ncase "$1" in get-*) echo "level: $(cat "{level}")";; *) echo "$2" > "{level}";; esac\n')
    tool.chmod(0o755)
    engine = plugin.engine
    engine.clock = drivers.Clock(str(tool))
    engine._held.touch()
    assert asyncio.run(plugin.set_toggle("driver", True))["settings"]["driver"] and level.read_text() == "high"
    assert not asyncio.run(plugin.set_toggle("driver", False))["settings"]["driver"]
    assert level.read_text().strip() == "auto" and not engine._held.exists()
    assert Settings(engine.settings_dir).driver is False
    asyncio.run(plugin.set_toggle("api_keys", True))  # only the switches can be set this way
    assert engine.settings.api_keys == {}


def test_the_ui_only_calls_what_is_there():
    source = (Path(__file__).parent.parent / "src/api.ts").read_text()
    names = re.findall(r'= callable<.*>\("(\w+)"\)', source)
    assert len(names) == source.count("= callable<") and {"game_starting", "set_pair"} <= set(names)
    assert [name for name in names if not inspect.iscoroutinefunction(getattr(Plugin, name, None))] == []


def test_anr_and_mako_from_the_ui(plugin, world):
    path = standalone(world)
    mako(world)
    asyncio.run(plugin.game_starting(int(APPID)))  # the AppID can be a number here
    assert b"fg = 0" in path.read_bytes() and plugin.engine.store.games[APPID]["paired"]
    assert asyncio.run(plugin.set_pair(int(APPID), 0))["ok"]
    assert b"fg = 1" in path.read_bytes() and plugin.engine.store.games[APPID]["pair"] is False
    asyncio.run(plugin.game_starting(APPID))
    assert b"fg = 1" in path.read_bytes()  # the player's choice is kept
    assert asyncio.run(plugin.set_pair(APPID, True))["ok"]
    assert b"fg = 0" in path.read_bytes()
