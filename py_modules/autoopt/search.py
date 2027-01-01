"""Web research for providers without native search. Results are untrusted text."""
from __future__ import annotations

import asyncio
import html
import re
import urllib.parse
from dataclasses import dataclass

from . import net
from .store import KEYED_SEARCH

SITES = ("pcgamingwiki.com", "protondb.com", "steamdeckhq.com", "reddit.com")
_BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0 Safari/537.36"


class SearchError(Exception):
    pass


@dataclass
class Result:
    title: str
    url: str
    snippet: str

    @property
    def domain(self) -> str:
        return domain_of(self.url)


def domain_of(url: str) -> str:
    host = urllib.parse.urlsplit(url if "//" in url else f"//{url}").hostname or ""
    return host.removeprefix("www.").lower()


def device(hardware: dict) -> str:
    """What to search for besides the game: the console, or the graphics card of any other PC."""
    model = hardware.get("model", "")
    if model.startswith("deck"):
        return "Steam Deck"
    if model == "steam_machine":
        return "Steam Machine"
    cards = [name for name in hardware.get("gpu", "").split(" + ") if name and not re.search(r"\bGPU \w{4}:\w{4}$", name)]
    card = next((name for name in cards if "NVIDIA" in name), cards[0] if cards else "")
    return re.split(r" / |/| \[", card)[0]


def queries(game: str, machine: str = "Steam Deck", smooth: bool = False) -> list[str]:
    name = re.sub(r"[\u2122\u00ae\u00a9\"]", "", game).strip()
    pacing = [f'"{name}" {machine or "PC"} frame pacing stutter input lag V-Sync frame limit fix'] if smooth else []
    return pacing + [
        f'"{name}" Steam Deck SteamOS optimized settings (site:steamdeckhq.com OR site:protondb.com '
        "OR site:reddit.com/r/SteamDeck OR site:reddit.com/r/SteamOS)"
        if machine == "Steam Deck"
        else f'"{name}" {machine or "PC"} best settings benchmark FPS performance review',
        f'"{name}" config file ini tweaks stutter fix PCGamingWiki',
    ]


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", text))).strip()


async def tinyfish(query: str, key: str) -> list[Result]:
    # Site filters are a separate parameter here, not part of the query.
    text, _, sites = query.partition(" (site:")
    data = await net.request_json(
        "GET", "https://api.search.tinyfish.ai/",
        headers={"X-API-Key": key},
        params={"query": text, "language": "en", **({"include_domains": ",".join(SITES)} if sites else {})},
    )
    return [
        Result(_clean(str(r.get("title", ""))), str(r.get("url", "")), _clean(str(r.get("snippet", ""))))
        for r in data.get("results", [])
    ][:6]


async def tavily(query: str, key: str) -> list[Result]:
    data = await net.request_json(
        "POST", "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {key}"},
        json_body={"query": query, "search_depth": "basic", "max_results": 6},
    )
    return [
        Result(str(r.get("title", "")), str(r.get("url", "")), _clean(str(r.get("content", ""))))
        for r in data.get("results", [])
    ]


async def brave(query: str, key: str) -> list[Result]:
    data = await net.request_json(
        "GET", "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": key, "Accept": "application/json"},
        params={"q": query, "count": 6, "extra_snippets": "true"},
    )
    return [
        Result(
            _clean(str(r.get("title", ""))),
            str(r.get("url", "")),
            _clean(" ".join([str(r.get("description", "")), *map(str, r.get("extra_snippets") or [])])),
        )
        for r in (data.get("web") or {}).get("results", [])
    ]


def parse_duckduckgo(page: str) -> list[Result]:
    results = []
    for block in re.split(r'<div[^>]+class="[^"]*\bresult__body\b', page)[1:]:
        link = re.search(r'<a\b(?=[^>]*class="[^"]*\bresult__a\b)[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        snippet = re.search(r'class="[^"]*\bresult__snippet\b[^>]*>(.*?)</(?:a|div|td)>', block, re.S)
        if not link:
            continue
        url = html.unescape(link.group(1))
        target = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("uddg")
        url = target[0] if target else url
        if url.startswith(("http://", "https://")) and domain_of(url) != "duckduckgo.com":
            results.append(Result(_clean(link.group(2)), url, _clean(snippet.group(1)) if snippet else ""))
    return results


async def duckduckgo(query: str, key: str = "") -> list[Result]:
    try:
        page = await net.request(
            "POST", "https://html.duckduckgo.com/html/", headers={"User-Agent": _BROWSER}, form={"q": query}
        )
    except net.HttpError as error:
        if error.status in (202, 403, 429):
            raise SearchError("DuckDuckGo asked for a bot check") from None
        raise
    results = parse_duckduckgo(page)
    if not results and "anomaly" in page:
        raise SearchError("DuckDuckGo asked for a bot check")
    return results[:6]


_WIKI_SECTIONS = re.compile(r"^(essential improvements|video|issues fixed|issues unresolved|other information)$", re.I)


def wiki_excerpt(wikitext: str, limit: int = 6000) -> str:
    """Keep the tweak-related sections of a PCGamingWiki page as plain text."""
    parts = re.split(r"^==([^=].*?)==\s*$", wikitext, flags=re.M)
    text = "\n".join(
        f"{title}:\n{body}" for title, body in zip(parts[1::2], parts[2::2]) if _WIKI_SECTIONS.match(title.strip())
    )
    text = re.sub(r"<ref[^>/]*/>|<ref.*?</ref>|<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+ ([^\]]*)\]", r"\1", text)
    lines = []
    for line in text.splitlines():
        if re.match(r"^\s*\{\{(Image|DLC|Video|Audio|Input)\b", line, re.I):
            continue
        if re.match(r"^\s*\|[^=]*=\s*(unknown|n/a|hackable|)\s*$", line, re.I):
            continue
        line = re.sub(r"\{\{|\}\}|'{2,}|</?[a-z][^>]*>", "", line).strip(" |*:")
        if line:
            lines.append(line)
    return "\n".join(lines)[:limit]


def _same_title(left: str, right: str) -> bool:
    def plain(text):
        return re.sub(r"[^a-z0-9]", "", text.lower())

    return plain(left) == plain(right)


async def pcgamingwiki(game: str) -> list[Result]:
    api = "https://www.pcgamingwiki.com/w/api.php"
    found = await net.request_json(
        "GET", api,
        params={"action": "query", "list": "search", "srsearch": game, "srlimit": 5, "format": "json"},
    )
    titles = [str(item["title"]) for item in found.get("query", {}).get("search", [])]
    # Tweaks for a similarly named game would be worse than none.
    title = next((t for t in titles if _same_title(t, game)), None)
    if not title:
        return []
    page = await net.request_json(
        "GET", api,
        params={"action": "parse", "page": title, "prop": "wikitext", "format": "json", "redirects": 1},
    )
    excerpt = wiki_excerpt(page.get("parse", {}).get("wikitext", {}).get("*", ""))
    url = "https://www.pcgamingwiki.com/wiki/" + urllib.parse.quote(title.replace(" ", "_"))
    return [Result(f"{title} - PCGamingWiki", url, excerpt)] if excerpt else []


_EDITION = re.compile(r"\b(edition|remaster(ed)?|definitive|director'?s cut|goty)\b", re.I)


async def steamdeckhq(game: str) -> list[Result]:
    """SteamDeckHQ reviews list hand-tested settings per device in structured fields."""
    reviews = await net.request_json(
        "GET", "https://steamdeckhq.com/wp-json/wp/v2/game-reviews",
        params={"search": game, "per_page": 5, "_fields": "title,link,acf"},
    )
    for review in reviews:
        title = _clean(str(review["title"]["rendered"]))
        base, _, rest = title.partition(":")
        if not (_same_title(title, game) or (_same_title(base, game) and _EDITION.search(rest))):
            continue
        lines = []
        for row in (review.get("acf") or {}).get("steamos_settings") or []:
            setup = row.get("steamos_setting") or {}
            name = " ".join(str(setup.get(k) or "") for k in ("device", "title")).strip()
            settings = "; ".join(filter(None, map(_clean, re.split(r"<br\s*/?>|</p>", str(setup.get("game_settings") or "")))))
            if settings:
                lines.append(f"{name}: {settings} (FPS cap {setup.get('fps_cap')}, {setup.get('fps_refresh_rate')} Hz)")
        if lines:
            return [Result(f"{title} - SteamDeckHQ tested settings", str(review["link"]), "\n".join(lines)[:4000])]
    return []


async def protondb(appid: str) -> list[Result]:
    data = await net.request_json("GET", f"https://www.protondb.com/api/v1/reports/summaries/{appid}.json")
    text = f"ProtonDB tier {data.get('tier')}, trending {data.get('trendingTier')}, {data.get('total')} reports"
    return [Result("ProtonDB summary", f"https://www.protondb.com/app/{appid}", text)]


# These know every game, but nothing about its settings: enough for a prediction, not for a tested recommendation.
GENERAL_SITES = {"store.steampowered.com", "steampowered.com", "protondb.com"}
_VALVE_DEVICES = (("", "Steam Deck"), ("steamos_", "other SteamOS devices"), ("machine_", "Steam Machine"))
_VALVE_RATINGS = {1: "unsupported", 2: "playable", 3: "verified"}


async def _steam_id(game: str) -> str:
    """The Steam number of a game bought elsewhere, if Steam sells it too."""
    found = await net.request_json(
        "GET", "https://store.steampowered.com/api/storesearch/", params={"term": game, "cc": "US", "l": "english"}
    )
    return next((str(item["id"]) for item in found.get("items", []) if _same_title(str(item["name"]), game)), "")


async def requirements(appid: str) -> list[Result]:
    """Release date, genres and system requirements: known for every game, even on its first day."""
    data = await net.request_json(
        "GET", "https://store.steampowered.com/api/appdetails",
        params={"appids": appid, "filters": "basic,release_date,genres", "l": "english"},
    )
    data = data[appid]["data"]
    needs = data.get("pc_requirements") or {}  # an empty list when there are none
    lines = [f"Released: {data.get('release_date', {}).get('date') or 'not yet'}"]
    lines.append("Genres: " + ", ".join(str(genre["description"]) for genre in data.get("genres") or []))
    for part in ("minimum", "recommended"):
        text = _clean(re.sub(r"<br\s*/?>|</li>", "; ", str(needs.get(part) or "")))
        lines.append(re.sub(r"(; )+", "; ", text.replace(":;", ":"))[:900])
    return [Result("Steam store: system requirements", f"https://store.steampowered.com/app/{appid}", "\n".join(filter(None, lines)))]


async def valve_test(appid: str) -> list[Result]:
    """Valve tests games on its own devices, often before they come out."""
    data = await net.request_json(
        "GET", "https://store.steampowered.com/saleaction/ajaxgetdeckappcompatibilityreport", params={"nAppID": appid}
    )
    report, lines = data.get("results") or {}, []
    for prefix, name in _VALVE_DEVICES:
        rating = _VALVE_RATINGS.get(report.get(f"{prefix}resolved_category"))
        if rating:
            tokens = [str(item.get("loc_token", "")).rpartition("_")[2] for item in report.get(f"{prefix}resolved_items") or []]
            notes = [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", token).lower() for token in tokens if "Perform" in token]
            lines.append(f"{name}: {rating}" + (f" ({'; '.join(notes)})" if notes else ""))
    url = f"https://store.steampowered.com/app/{appid}#valve"
    return [Result("Valve's own compatibility test", url, "\n".join(lines))] if lines else []


async def _direct(name: str, call) -> tuple[list[Result], list[str]]:
    try:
        return await call, []
    except (net.HttpError, net.NetworkError, KeyError, TypeError, AttributeError) as error:
        return [], [f"{name}: {type(error).__name__}"]


async def facts(game: str, appid: str) -> tuple[list[Result], list[str]]:
    """What Steam itself knows. ``appid`` is empty for a game that was not bought on Steam."""
    notes: list[str] = []
    if not appid:
        try:
            appid = await _steam_id(game)
        except (net.HttpError, net.NetworkError, KeyError, TypeError, AttributeError) as error:
            notes.append(f"steam: {type(error).__name__}")
        if not appid:
            return [], notes
    outcomes = await asyncio.gather(
        _direct("steam", requirements(appid)), _direct("valve", valve_test(appid)), _direct("protondb", protondb(appid))
    )
    return [r for results, _ in outcomes for r in results], notes + [note for _, more in outcomes for note in more]


_ENGINES = {"tinyfish": tinyfish, "tavily": tavily, "brave": brave, "duckduckgo": duckduckgo}
_LABELS = {"tinyfish": "TinyFish", "tavily": "Tavily", "brave": "Brave Search"}


def _order(provider: str, keys: dict[str, str]) -> list[str]:
    """Engines to try. DuckDuckGo needs no key, so it is always the last resort."""
    wanted = KEYED_SEARCH if provider == "auto" else (provider,)
    return [name for name in wanted if name in KEYED_SEARCH and keys.get(name)] + ["duckduckgo"]


async def check(provider: str, keys: dict[str, str]) -> tuple[bool, str]:
    """Try the saved search key with one real search. Returns success and a message for the user."""
    name = _order(provider, keys)[0]
    if name == "duckduckgo":
        return True, f"{_LABELS[provider]} has no key yet, so DuckDuckGo is used." if provider in KEYED_SEARCH else ""
    label = _LABELS[name]
    try:
        await _ENGINES[name]("Steam Deck", keys[name])
    except net.HttpError as error:
        if error.status == 429:
            return True, f"{label} search is at its limit right now. DuckDuckGo is used until it resets."
        problem = "rejected the search key" if error.status == 401 else f"search failed (HTTP {error.status})"
    except (net.NetworkError, KeyError, TypeError, AttributeError):
        problem = "search did not answer"
    else:
        return True, f"{label} search works."
    return False, f"But {label} {problem}. DuckDuckGo is used instead."


async def research(
    game: str, appid: str, provider: str, keys: dict[str, str], machine: str = "Steam Deck", smooth: bool = False
) -> tuple[list[Result], list[str]]:
    """Search with the best available engine. Returns results and notes on what failed."""
    order = _order(provider, keys)

    async def web() -> tuple[list[Result], list[str]]:
        notes = []
        for name in order:
            results = []
            for query in queries(game, machine, smooth):
                try:
                    results += await _ENGINES[name](query, keys.get(name, ""))
                except net.HttpError as error:
                    notes.append(f"{name}: HTTP {error.status}")
                    break
                except (net.NetworkError, SearchError) as error:
                    notes.append(f"{name}: {error}")
                    break
                except (KeyError, TypeError, AttributeError):
                    notes.append(f"{name}: unexpected answer")
                    break
            if results:
                return results, notes
            notes.append(f"{name}: no results")
        return [], notes

    outcomes = await asyncio.gather(
        facts(game, appid), _direct("steamdeckhq", steamdeckhq(game)), _direct("pcgamingwiki", pcgamingwiki(game)), web()
    )
    unique: dict[str, Result] = {}
    for results, _ in outcomes:
        for result in results:
            if result.url.startswith("http") and result.snippet:
                unique.setdefault(result.url, result)
    return list(unique.values())[:22 if smooth else 16], [note for _, notes in outcomes for note in notes]
