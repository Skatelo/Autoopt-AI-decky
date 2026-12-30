import asyncio
import json

import pytest

from autoopt import ai_client, net
from autoopt.patcher import PLAN_SCHEMA
from autoopt.store import Settings

KEY = "sk-secret-1234567890"
CHAT = {"choices": [{"finish_reason": "stop", "message": {"content": "OK"}}]}
GEMINI = {
    "status": "completed",
    "steps": [
        {"type": "google_search_call"},
        {"type": "model_output", "content": [{"type": "text", "text": "OK", "annotations": [
            {"type": "url_citation", "title": "steamdeckhq.com", "url": "https://vertexaisearch.cloud.google.com/r"},
            {"type": "url_citation", "title": "A Guide", "url": "https://www.reddit.com/r/SteamDeck/1"}]}]},
    ],
}
CASES = {
    "gemini": ("generativelanguage.googleapis.com/v1beta/interactions", GEMINI),
    "openai": ("api.openai.com/v1/responses", {"status": "completed", "output": [
        {"type": "reasoning"}, {"type": "message", "content": [{"type": "output_text", "text": "OK"}]}]}),
    "claude": ("api.anthropic.com/v1/messages", {"stop_reason": "end_turn", "content": [{"type": "text", "text": "OK"}]}),
    "deepseek": ("api.deepseek.com/chat/completions", CHAT),
    "openrouter": ("openrouter.ai/api/v1/chat/completions", CHAT),
}


@pytest.fixture
def settings(tmp_path):
    settings = Settings(tmp_path)
    settings.api_keys = {provider: KEY for provider in CASES}
    return settings


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    async def instant(_):
        return None

    monkeypatch.setattr(ai_client.asyncio, "sleep", instant)
    monkeypatch.setattr(ai_client, "_newest", {})


def ask(settings, **kwargs):
    return asyncio.run(ai_client.complete(settings, "sys", "user", **kwargs))


@pytest.mark.parametrize("provider", CASES)
def test_every_provider(web, settings, provider):
    url, payload = CASES[provider]
    web.routes[url] = payload
    settings.provider = provider
    settings.models[provider] = "my-model"
    assert ask(settings, schema=PLAN_SCHEMA).text == "OK"
    (call,) = web.calls  # a chosen model needs no lookup
    assert call["json_body"]["model"] == "my-model"
    assert any(KEY in value for value in call["headers"].values())
    assert KEY not in call["url"] + json.dumps(call["json_body"])


def test_gemini_uses_native_google_search_and_returns_cited_domains(web, settings):
    web.routes["googleapis"] = GEMINI
    answer = ask(settings, search=True)
    posts = [c for c in web.calls if c["method"] == "POST"]
    assert posts[0]["json_body"]["tools"] == [{"type": "google_search"}]
    assert answer.sources == ["steamdeckhq.com", "reddit.com"] and answer.searched
    ask(settings, search=False)
    assert "tools" not in web.calls[-1]["json_body"]


FREE_TIER = net.HttpError(429, json.dumps({"error": {"message": "You exceeded your current quota"}}), 30.0)


def test_free_tier_is_tested_without_google_search(web, settings):
    web.routes["interactions"] = lambda k: FREE_TIER if "tools" in k["json_body"] else GEMINI
    message = asyncio.run(ai_client.test(settings))
    assert "The key works. Connected to gemini-helium." in message and "free game guides" in message
    with pytest.raises(ai_client.SearchUnavailable):
        ask(settings, search=True)
    web.routes["interactions"] = GEMINI
    assert asyncio.run(ai_client.test(settings)) == "The key works. Connected to gemini-helium."
    web.routes["interactions"] = FREE_TIER  # the quota itself is used up
    with pytest.raises(ai_client.Unavailable) as caught:
        asyncio.run(ai_client.test(settings))
    assert type(caught.value) is ai_client.Unavailable


def test_custom_endpoint_without_key(web, settings):
    settings.provider, settings.base_url = "openrouter", "http://192.168.1.5:11434/v1"
    settings.api_keys.clear()
    web.routes["192.168.1.5:11434/v1/chat/completions"] = CHAT
    assert ask(settings).text == "OK"
    assert web.calls[0]["headers"] == {}


@pytest.mark.parametrize("status, kind", [
    (401, ai_client.KeyProblem), (402, ai_client.KeyProblem), (404, ai_client.AIError), (429, ai_client.Unavailable),
    (503, ai_client.Unavailable),
])
def test_errors_are_classified_and_never_show_the_key(web, settings, status, kind):
    settings.provider, settings.models["openai"] = "openai", "m"
    web.routes["openai"] = net.HttpError(status, json.dumps({"error": {"message": f"bad key {KEY}"}}))
    with pytest.raises(kind) as caught:
        ask(settings)
    assert KEY not in str(caught.value) and type(caught.value) is kind
    assert len(web.calls) == (3 if kind is ai_client.Unavailable else 1)


def test_servers_without_json_mode_still_work(web, settings):
    settings.provider = "openrouter"
    web.routes["openrouter"] = lambda k: net.HttpError(400, "") if "response_format" in k["json_body"] else CHAT
    assert ask(settings, schema=PLAN_SCHEMA).text == "OK"


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [{"finish_reason": "length", "message": {"content": "x"}}]},
                                     {"choices": [{"message": {"content": ""}}]}])
def test_unusable_answers_raise(web, settings, payload):
    settings.provider = "deepseek"
    web.routes["deepseek"] = payload
    with pytest.raises(ai_client.AIError):
        ask(settings)


def test_missing_key(settings):
    settings.api_keys.clear()
    with pytest.raises(ai_client.KeyProblem):
        ask(settings)


LISTS = {
    "gemini": ("v1beta/models", "models", "name", "models/gemini-helium", ["models/gemini-4-helium", "models/gemini-3.8-flash"],
               "models/gemini-4.5-helium", ["models/gemini-5-helium-preview", "models/gemini-9-live"]),
    "openai": ("v1/models", "data", "id", "gpt-6.2-sol", ["gpt-6-sol", "gpt-5.9-sol"],
               "gpt-6.10-sol", ["gpt-6.3-astra", "gpt-7-sol-pro", "gpt-7-luna"]),
    "claude": ("v1/models", "data", "id", "claude-sonnet-5-6", ["claude-sonnet-4-5-20250929", "claude-3-7-sonnet-20250219"],
               "claude-sonnet-6-20270301", ["claude-opus-7", "claude-haiku-9-1"]),
}


@pytest.mark.parametrize("provider", LISTS)
def test_newest_release_is_used_but_never_an_older_or_different_one(web, settings, provider):
    part, field, name, default, older, newer, other = LISTS[provider]
    url, payload = CASES[provider]
    settings.provider = provider
    web.routes[url] = payload
    listing = [{name: model} for model in [*older, default, *other]]
    web.routes[part] = {field: listing}
    assert ask(settings).model == default.removeprefix("models/")
    ai_client._newest.clear()
    web.routes[part] = {field: [*listing, {name: newer}, *listing]}
    assert ask(settings).model == newer.removeprefix("models/") == ai_client.current_models()[provider]
    assert web.calls[-1]["json_body"]["model"] == newer.removeprefix("models/")
    assert not any(KEY in call["url"] for call in web.calls)


def test_model_list_is_read_once_a_day(web, settings, monkeypatch):
    web.routes.update({"v1beta/models": {"models": []}, "interactions": GEMINI})
    clock = [1000.0]
    monkeypatch.setattr(ai_client.time, "time", lambda: clock[0])
    lookups = lambda: sum(call["method"] == "GET" for call in web.calls)  # noqa: E731
    ask(settings), ask(settings)
    assert lookups() == 1
    clock[0] += 25 * 3600
    ask(settings)
    assert lookups() == 2


@pytest.mark.parametrize("listing", [net.HttpError(403, ""), net.NetworkError("down"), [], {"error": 1}, {"models": [None]}])
def test_unreadable_model_list_falls_back_to_the_default(web, settings, listing):
    web.routes.update({"v1beta/models": listing, "interactions": GEMINI})
    assert ask(settings).model == ai_client.DEFAULT_MODELS["gemini"]
    assert not ai_client._newest


def test_new_model_the_account_cannot_use_falls_back(web, settings):
    settings.provider = "openai"
    web.routes["v1/models"] = {"data": [{"id": "gpt-7-sol"}]}
    web.routes["v1/responses"] = lambda k: net.HttpError(404, "") if k["json_body"]["model"] == "gpt-7-sol" else CASES["openai"][1]
    assert ask(settings).model == ask(settings).model == "gpt-6.2-sol"
    assert [c["json_body"]["model"] for c in web.calls if c["method"] == "POST"] == ["gpt-7-sol", "gpt-6.2-sol", "gpt-6.2-sol"]


def test_a_chosen_model_is_never_replaced(web, settings):
    settings.provider, settings.models["openai"] = "openai", "gpt-5"
    web.routes["openai"] = net.HttpError(404, "")
    with pytest.raises(ai_client.AIError):
        ask(settings)
    assert [c["json_body"]["model"] for c in web.calls] == ["gpt-5"]
