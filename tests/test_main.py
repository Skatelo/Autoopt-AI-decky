import asyncio
import logging

import pytest

from autoopt import ai_client, net
from autoopt.engine import Engine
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
