"""Keeps the upscalers and frame generators up to date.

Nearly every tool belongs to a Decky plugin that knows how to install it without losing the player's settings, so the UI
(src/updates.ts) asks that plugin to do it. This module decides when, counts the attempts, and looks for newer versions of
the plugins themselves. Those are installed by Decky, which asks the player. Only Apex Neural Rendering from its own
installer has no plugin, so AutoOpt replaces that one itself (anr_files.py).
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import anr_files, net
from .store import atomic_write, load_json

MULTI, MAKO, FRAMEGEN, LSFG = "Decky MultiFrameGen", "MAKO - Frame Generation", "Decky-Framegen", "Decky LSFG-VK"
HELIX, OWN = "HelixSR Manager", "AutoOpt AI"
# The name in plugin.json: where its releases are, and how their tags start.
PLUGINS = {
    MULTI: ("MWGIH/DeckyMultiFrameGen", "v"),
    MAKO: ("eugeniosegala/MAKO", "plugin-v"),
    FRAMEGEN: ("xXJSONDeruloXx/Decky-Framegen", "v"),
    LSFG: ("xXJSONDeruloXx/decky-lsfg-vk", "v"),
    HELIX: ("PeroTuncay/DeckyHelixSRManager", "v"),
    OWN: ("Skatelo/Autoopt-AI-decky", "v"),  # the last one: Decky restarts AutoOpt when it replaces it
}
ANR = "apex-compute/ANR"
DAY = 24 * 3600
HOUR = 3600  # without an answer from GitHub, for example before Wi-Fi is up
SOON = 600  # between two looks at an update that is still being installed
MAX_TRIES = 3  # per tool and version
_TEST_VERSION = re.compile(r"\d[._-]?(alpha|beta|rc|pre|dev|test)", re.I)


def key(version: object) -> tuple[int, ...]:
    """Comparable. 0.17 and 0.17.0 are the same version."""
    numbers = [int(number) for number in re.findall(r"\d+", str(version or ""))]
    while numbers and not numbers[-1]:
        numbers.pop()
    return tuple(numbers)


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def newest(releases: object, repo: str, prefix: str, ending: str = ".zip") -> dict | None:
    """The newest finished release that has a ZIP, from GitHub's list."""
    found = []
    for release in releases if isinstance(releases, list) else []:
        tag = str(release.get("tag_name") or "")
        if release.get("draft") or release.get("prerelease") or not tag.startswith(prefix) or _TEST_VERSION.search(tag):
            continue
        for asset in release.get("assets") or []:
            url = str(asset.get("browser_download_url") or "")
            # Without a checksum Decky would install whatever arrives.
            checksum = re.fullmatch(r"sha256:([0-9a-f]{64})", str(asset.get("digest") or ""))
            if checksum and url.startswith(f"https://github.com/{repo}/releases/download/") and url.endswith(ending):
                found.append({"latest": tag[len(prefix):], "url": url, "sha256": checksum[1], "published": str(release.get("published_at") or "")})
                break
    return max(found, key=lambda item: key(item["latest"]), default=None)


class Updates:
    def __init__(self, home: Path, decky_home: Path, folder: Path, request: Callable[..., Awaitable] = net.request_json):
        self.decky_home, self._request = decky_home, request
        self._fgmod = home / "fgmod"
        self._conf = home / ".config/lsfg-vk/conf.toml"
        self._folder, self._copy = folder, folder / "lsfg-vk.toml"
        self._path = folder / "updates.json"
        saved = load_json(self._path)

        def moment(name: str) -> float:
            return float(saved[name]) if isinstance(saved.get(name), (int, float)) else 0.0

        def items(name: str) -> list[dict]:
            return [item for item in saved[name] if isinstance(item, dict)] if isinstance(saved.get(name), list) else []

        self.checked = moment("checked")
        self.looked = moment("looked")  # the last time GitHub answered for all plugins
        self.next = moment("next")
        self.tools, self.plugins = items("tools"), items("plugins")
        self.tries = _dict(saved.get("tries"))
        self.told = str(saved.get("told") or "")  # the plugin updates the player was told about
        self.lsfg = _dict(saved.get("lsfg"))
        self.builds = _dict(saved.get("builds"))  # which version of ANR has which DLL
        self.problem = str(saved.get("problem") or "")

    def _save(self) -> None:
        names = ("checked", "looked", "next", "tools", "plugins", "tries", "told", "lsfg", "builds", "problem")
        atomic_write(self._path, json.dumps({name: getattr(self, name) for name in names}, indent=2).encode())

    def installed(self) -> dict[str, str]:
        """The known plugins on this device and their versions."""
        found = {}
        for manifest in self.decky_home.glob("plugins/*/plugin.json"):
            try:
                name = json.loads(manifest.read_text("utf-8")).get("name")
                if name in PLUGINS:
                    found[name] = str(json.loads(manifest.with_name("package.json").read_text("utf-8")).get("version") or "")
            except (OSError, ValueError, AttributeError):
                continue
        return found

    def due(self, now: float) -> bool:
        return now >= self.next or self.next - now > DAY  # the second: the clock was set back

    async def plan(self, skip: list[str], force: bool = False, now: float | None = None) -> dict:
        """What can be updated. ``skip``: plugins the player froze in Decky. ``force``: ask GitHub again."""
        now = time.time() if now is None else now
        self.checked, self.next = now, now + SOON  # should the UI go away before it reports
        installed = self.installed()
        self._guard_lsfg(installed)
        self._save()
        installed = {name: version for name, version in installed.items() if name not in skip}
        known = {
            item["name"]: item for item in self.plugins
            if item.get("name") in installed and key(item.get("latest")) > key(installed[item["name"]])
        }
        if force or not 0 <= now - self.looked < DAY:
            failed = []
            for name in [name for name in PLUGINS if key(installed.get(name))]:
                repo, prefix = PLUGINS[name]
                try:
                    url = f"https://api.github.com/repos/{repo}/releases"
                    release = newest(await self._request("GET", url, params={"per_page": 20}), repo, prefix)
                except (net.NetworkError, net.HttpError, AttributeError, TypeError):
                    failed.append(name)
                    continue
                known.pop(name, None)
                if release and key(release["latest"]) > key(installed[name]):
                    known[name] = {"name": name, **release}
            self.looked = now - DAY + HOUR if failed else now
            self.problem = f"Could not look for a new version of {', '.join(failed)}. It is tried again later." if failed else ""
        self.plugins = [{**known[name], "current": installed[name]} for name in PLUGINS if name in known]
        self._save()
        return {
            "installed": installed,
            "optiscaler": self._optiscaler() if FRAMEGEN in installed else None,
            "lsfg": bool(self.lsfg.get("renew")) and LSFG in installed,
        }

    def _optiscaler(self) -> dict | None:
        """The OptiScaler in ~/fgmod, and the one Decky Framegen would put there."""
        try:
            about = _dict(json.loads((self._fgmod / "install-manifest.json").read_text("utf-8")))
        except (OSError, ValueError):
            about = {}
        version = str(_dict(about.get("optiscaler")).get("version") or "")
        try:
            version = version or (self._fgmod / "version.txt").read_text("utf-8").strip()
        except (OSError, ValueError):
            pass
        latest = self._bundled_optiscaler()
        if not version or not latest:  # not installed, or not by this plugin
            return None
        return {"version": version, "latest": latest, "variant": str(about.get("selected_default_variant") or "")}

    def _bundled_optiscaler(self) -> str:
        """The OptiScaler that Decky Framegen brings. Only its own code tells."""
        for manifest in self.decky_home.glob("plugins/*/plugin.json"):
            try:
                if json.loads(manifest.read_text("utf-8")).get("name") == FRAMEGEN:
                    code = manifest.with_name("main.py").read_text("utf-8")
                    found = re.search(r'^OPTISCALER_ARCHIVE_ASSET = \{[^}]*?"version": "([^"\n]+)"', code, re.M)
                    return found[1] if found else ""
            except (OSError, ValueError, AttributeError):
                continue
        return ""

    def _guard_lsfg(self, installed: dict[str, str]) -> None:
        """Decky LSFG-VK deletes LSFG-VK and the player's profiles whenever Decky replaces the plugin. Keep a copy."""
        version, saved = installed.get(LSFG, ""), self.lsfg
        if saved.get("renew"):
            return
        try:
            conf = self._conf.read_bytes()
        except OSError:
            conf = b""
        if version and conf:
            replaced = saved.get("version", version) != version
            if replaced and self._copy.exists() and self._copy.read_bytes() != conf:
                # The player was faster and installed it again, which starts with new profiles.
                atomic_write(self._copy.with_name("lsfg-vk.old.toml"), self._copy.read_bytes())
            atomic_write(self._copy, conf)
            renew = {"renew": True} if replaced else {}
            self.lsfg = {"version": version, **renew}
        elif version and saved.get("version") and saved["version"] != version and self._copy.exists():
            self.lsfg = {"version": version, "renew": True}
        elif version or saved.get("gone"):  # the player removed it
            self.lsfg = {}
            self._copy.unlink(missing_ok=True)
        elif saved:  # Decky may be replacing it right now
            self.lsfg = {**saved, "gone": True}

    def before_plugins(self) -> list[dict]:
        """Decky is about to replace these plugins."""
        self._guard_lsfg(self.installed())
        self.next = 0.0  # a new plugin often brings a new tool
        self._save()
        return self.plugins

    def start(self, tool: str, version: str) -> bool:
        """May this update be tried (again)? LSFG-VK gets its profiles back first, because its installer keeps what it finds."""
        name = f"{tool} {version}"
        if self.tries.get(name, 0) >= MAX_TRIES:
            return False
        self.tries = {other: count for other, count in self.tries.items() if not other.startswith(f"{tool} ")} | {name: self.tries.get(name, 0) + 1}
        if tool == "lsfg" and not self._conf.exists() and self._copy.exists():
            self._conf.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(self._conf, self._copy.read_bytes(), 0o644)
        if tool == "optiscaler" and (self._fgmod / "OptiScaler.ini").is_file():  # the installer writes a new one
            atomic_write(self._folder / "fgmod-OptiScaler.ini", (self._fgmod / "OptiScaler.ini").read_bytes())
        self._save()
        return True

    async def anr(self, folders: list[Path], busy: Callable[[], Awaitable[bool]]) -> dict | None:
        """Update Apex Neural Rendering in these folders. ``busy``: is a game running?"""
        tool = {"id": "anr", "name": "Apex Neural Rendering", "version": "", "latest": "", "state": "current", "note": ""}
        if not folders:
            return None
        here = {folder: await asyncio.to_thread(anr_files.build, folder) for folder in folders}
        versions = {folder: str(self.builds.get(build) or "") for folder, build in here.items()}
        tool["version"] = min(versions.values(), key=key)
        try:
            releases = await self._request("GET", f"https://api.github.com/repos/{ANR}/releases", params={"per_page": 20})
            release = newest(releases, ANR, "v", "-standalone.zip")
        except (net.NetworkError, net.HttpError, AttributeError, TypeError):
            return {**tool, "state": "unknown", "note": "GitHub did not answer. It is tried again later."}

        def outdated(folder: Path) -> bool:
            if versions[folder]:
                return key(versions[folder]) < key(release["latest"])
            # Its files do not tell their version. One that came after the newest release may be newer: leave it.
            since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime((folder / anr_files.DLL).stat().st_mtime))
            return since < release["published"]

        old = [folder for folder in folders if release and outdated(folder)]
        if not old:
            return tool if tool["version"] else {**tool, "note": "You installed it after the newest release came out, so it is left as it is."}
        latest = release["latest"]
        tool["latest"] = latest
        if not self.start("anr", latest):
            return {**tool, "state": "failed", "note": f"Tried {MAX_TRIES} times. Run ANR's own installer again."}
        try:
            with tempfile.TemporaryDirectory(prefix="anr-", dir=self._folder) as temporary:
                path = Path(temporary) / "anr.zip"
                await net.download(release["url"], path, release["sha256"])
                with zipfile.ZipFile(path) as archive:
                    build = await asyncio.to_thread(anr_files.check, archive, latest)
                    self.builds[build] = latest
                    replaced = 0
                    for folder in old:
                        if here[folder] == build:
                            continue
                        if await busy():
                            self.tries.pop(f"anr {latest}", None)
                            return {**tool, "state": "waiting", "note": "Goes on when you have closed the game."}
                        await asyncio.to_thread(anr_files.replace, archive, folder)
                        replaced += 1
        except (net.NetworkError, anr_files.Unusable, zipfile.BadZipFile, OSError) as error:
            return {**tool, "state": "failed", "note": str(error)}
        finally:
            self._save()
        return {**tool, "version": latest, "state": "updated" if replaced else "current"}

    def report(self, tools: list[dict]) -> str:
        """What the tools' own plugins say now. Returns the news for the player."""
        before = {tool.get("id"): tool for tool in self.tools}
        done, failed, shown = [], [], []
        for tool in tools:
            old = before.get(tool["id"], {})
            tool = {name: str(tool.get(name) or "") for name in ("id", "name", "version", "latest", "state", "note")}
            if tool["state"] == "unknown" and old:
                tool = {**old, "note": tool["note"]}  # an unanswered question is no news
            elif tool["state"] == "updated" or (tool["state"] == "current" and old.get("state") == "updating"):
                tool["state"] = "current"
                done.append(f"{tool['name']} {tool['version']}".strip())
            elif tool["state"] == "failed" and old.get("state") != "failed":
                failed.append(tool["name"])
            if tool["id"] == "lsfg" and tool["state"] == "current":
                self.lsfg.pop("renew", None)
            shown.append(tool)
        self.tools = shown
        waits = SOON if any(tool["state"] in ("updating", "waiting") for tool in shown) else DAY
        self.next = min(self.checked + waits, max(self.looked + DAY, self.checked + SOON))
        news = []
        if done:
            news.append(f"Updated: {', '.join(done)}.")
            if any(name.startswith("MAKO") for name in done):
                news.append("Restart your device once before you use MAKO.")
        if failed:
            news.append(f"Could not update {', '.join(failed)}. Open AutoOpt AI to see why.")
        offers = self.plugins + [tool for tool in shown if tool["state"] == "available"]
        offer = ", ".join(f"{item['name']} {item['latest']}".strip() for item in offers)
        if offer and offer != self.told:
            news.append(f"New: {offer}. Open AutoOpt AI to install.")
        self.told = offer
        self._save()
        return " ".join(news)

    def public(self) -> dict:
        return {"checked": self.checked, "tools": self.tools, "plugins": self.plugins, "problem": self.problem}
