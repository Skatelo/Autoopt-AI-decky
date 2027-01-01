import asyncio
import json

import pytest

from autoopt import net, search

DDG = """
<div class="links_main links_deep result__body">
 <h2><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fsteamdeckhq.com%2Fgame%2F&amp;rut=x">Best &amp; settings</a></h2>
 <a class="result__snippet" href="x">Set <b>shadows</b> to low</a>
</div>
<div class="result__body"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a></div>
"""
WIKI = """Intro
==Availability==
Buy it
==Video==
{{Image|x.png|y}}
|vsync = true
|hdr = unknown
'''Fog''' see [[Glossary:Fog|fog page]]<ref>junk</ref>
===Sub===
Tweak [https://x.y Engine.ini]
==Audio==
Loud
"""


def run(coroutine):
    return asyncio.run(coroutine)


def wiki_routes(web, title="Test Game"):
    def answer(kwargs):
        if kwargs["params"]["action"] == "query":
            return {"query": {"search": [{"title": title}]}}
        return {"parse": {"wikitext": {"*": WIKI}}}

    web.routes["pcgamingwiki.com"] = answer


def test_queries_target_the_high_signal_sites():
    text = " ".join(search.queries("Test Game\u2122"))
    for part in ("Test Game", "steamdeckhq.com", "protondb.com", "r/SteamDeck", "r/SteamOS", "PCGamingWiki",
                 "optimized settings", "stutter fix", "config file"):
        assert part in text
    assert "\u2122" not in text


def test_duckduckgo_parser():
    (result,) = search.parse_duckduckgo(DDG)
    assert (result.title, result.url, result.snippet) == ("Best & settings", "https://steamdeckhq.com/game/", "Set shadows to low")


def test_wiki_excerpt_keeps_useful_sections_only():
    text = search.wiki_excerpt(WIKI)
    assert "Fog see fog page" in text and "Tweak Engine.ini" in text and "vsync = true" in text
    for junk in ("Buy it", "Loud", "junk", "x.png", "hdr"):
        assert junk not in text


def test_wiki_ignores_similarly_named_games(web):
    wiki_routes(web, "Test Game 2")
    assert run(search.pcgamingwiki("Test Game")) == []


def deckhq(title):
    settings = {"device": "Steam Deck", "title": "OLED", "fps_cap": 45, "fps_refresh_rate": 90,
                "game_settings": "<p>Shadows: Low<br />\nFog: Off</p>"}
    return [{"title": {"rendered": title}, "link": "https://steamdeckhq.com/g/", "acf": {"steamos_settings": [{"steamos_setting": settings}]}}]


def test_steamdeckhq_structured_settings(web):
    for title, wanted in (("Test Game", 1), ("Test Game: Ultimate Edition", 1), ("Test Game: The Sequel", 0), ("Other", 0)):
        web.routes["wp-json"] = json.dumps(deckhq(title))
        assert len(run(search.steamdeckhq("Test Game"))) == wanted
    web.routes["wp-json"] = json.dumps(deckhq("Test Game"))
    (result,) = run(search.steamdeckhq("Test Game"))
    assert result.snippet == "Steam Deck OLED: Shadows: Low; Fog: Off (FPS cap 45, 90 Hz)"


def test_one_blocked_query_keeps_the_other_results(web):
    answers = iter([DDG, net.HttpError(202, "")])
    web.routes["duckduckgo.com"] = lambda _: next(answers)
    results, notes = run(search.research("Test Game", "1", "duckduckgo", {}))
    assert [r.domain for r in results] == ["steamdeckhq.com"]
    assert any("bot check" in note for note in notes)


def test_free_fallback_without_any_key(web):
    wiki_routes(web)
    web.routes["duckduckgo.com"] = DDG
    web.routes["protondb.com"] = {"tier": "gold", "trendingTier": "platinum", "total": 5}
    results, notes = run(search.research("Test Game", "1", "auto", {}))
    assert [r.domain for r in results] == ["protondb.com", "pcgamingwiki.com", "steamdeckhq.com"]
    assert not any("duckduckgo" in note for note in notes)


@pytest.mark.parametrize("provider, host, payload", [
    ("tinyfish", "api.search.tinyfish.ai", {"results": [{"title": "t", "url": "https://a.com/x", "snippet": "c"}]}),
    ("tavily", "api.tavily.com", {"results": [{"title": "t", "url": "https://a.com/x", "content": "c"}]}),
    ("brave", "api.search.brave.com", {"web": {"results": [{"title": "t", "url": "https://a.com/x", "description": "c"}]}}),
])
def test_keyed_engines_send_the_key_as_a_header(web, provider, host, payload):
    web.routes[host] = payload
    results, _ = run(search.research("Test Game", "1", provider, {provider: "sk-search"}))
    assert [r.domain for r in results] == ["a.com"]
    calls = [c for c in web.calls if host in c["url"]]
    assert len(calls) == 2
    for call in calls:
        assert any("sk-search" in value for value in call["headers"].values())
        assert "sk-search" not in call["url"] + str(call.get("params")) + str(call.get("json_body"))
    assert not any("duckduckgo" in c["url"] for c in web.calls)


def test_failed_engine_falls_back_to_duckduckgo(web):
    web.routes["api.tavily.com"] = net.HttpError(401, "")
    web.routes["duckduckgo.com"] = DDG
    results, notes = run(search.research("Test Game", "1", "tavily", {"tavily": "bad"}))
    assert [r.domain for r in results] == ["steamdeckhq.com"]
    assert "tavily: HTTP 401" in notes


def test_everything_offline_is_not_an_error(web):
    web.routes[""] = net.NetworkError("offline")
    results, notes = run(search.research("Test Game", "1", "auto", {}))
    assert results == [] and notes


def test_duckduckgo_bot_check_is_reported(web):
    web.routes["duckduckgo.com"] = net.HttpError(202, "")
    with pytest.raises(search.SearchError):
        run(search.duckduckgo("x"))


def test_tinyfish_gets_sites_as_a_filter_and_comes_first(web):
    web.routes["api.search.tinyfish.ai"] = {"results": [{"title": "t", "url": "https://a.com/x", "snippet": "c"}]}
    run(search.research("Test Game", "1", "auto", {"tavily": "k1", "tinyfish": "k2"}))
    first, second = [c["params"] for c in web.calls if "tinyfish" in c["url"]]
    assert "site:" not in first["query"] and "steamdeckhq.com" in first["include_domains"]
    assert "include_domains" not in second
    assert not any("tavily" in c["url"] or "duckduckgo" in c["url"] for c in web.calls)


def test_smoothness_gets_its_own_query_and_room_for_its_results(web, monkeypatch):
    async def facts(game, appid):
        return [search.Result("t", f"https://facts.com/{n}", "c") for n in range(6)], []

    def answer(call):
        query = call["params"]["query"]
        return {"results": [{"title": "t", "url": f"https://a.com/{abs(hash(query))}/{n}", "snippet": "c"} for n in range(10)]}

    monkeypatch.setattr(search, "facts", facts)
    web.routes["api.search.tinyfish.ai"] = answer
    plain, _ = run(search.research("Test Game", "1", "tinyfish", {"tinyfish": "k"}))
    asked = len(web.calls)
    smooth, _ = run(search.research("Test Game", "1", "tinyfish", {"tinyfish": "k"}, smooth=True))
    assert (len(plain), len(smooth)) == (16, 22)
    first = next(c["params"]["query"] for c in web.calls[asked:] if "tinyfish" in c["url"])
    assert "frame pacing" in first and not any("frame pacing" in str(c.get("params")) for c in web.calls[:asked])


def test_tinyfish_limit_falls_back_to_duckduckgo(web):
    web.routes["api.search.tinyfish.ai"] = net.HttpError(429, "")
    web.routes["duckduckgo.com"] = DDG
    results, notes = run(search.research("Test Game", "1", "tinyfish", {"tinyfish": "k"}))
    assert [r.domain for r in results] == ["steamdeckhq.com"] and "tinyfish: HTTP 429" in notes


@pytest.mark.parametrize("answer, ok, text", [
    (lambda: {"results": []}, True, "TinyFish search works"),
    (lambda: net.HttpError(401, ""), False, "rejected the search key"),
    (lambda: net.HttpError(429, ""), True, "at its limit"),
    (lambda: net.HttpError(503, ""), False, "HTTP 503"),
    (lambda: net.NetworkError("offline"), False, "did not answer"),
])
def test_search_key_check(web, answer, ok, text):
    web.routes["api.search.tinyfish.ai"] = answer()  # test_net reloads net, so not at import time
    result = run(search.check("tinyfish", {"tinyfish": "k"}))
    assert result[0] is ok and text in result[1]


def test_search_check_without_a_key_sends_nothing(web):
    assert run(search.check("auto", {})) == (True, "")
    assert "no key yet" in run(search.check("tinyfish", {}))[1]
    assert web.calls == []
