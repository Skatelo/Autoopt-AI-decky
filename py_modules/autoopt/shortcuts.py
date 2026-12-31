"""PC games added to Steam from elsewhere: Epic, GOG and Amazon through Heroic, Lutris, or a plain .exe.

Everything here only reads. Emulators and launchers without a Windows folder are left out.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path

from .detector import Game

_PC_BINARY = re.compile(r"\.(exe|x86_64|x86)$", re.I)
_HEROIC = re.compile(r"heroic://launch(?:/\w+)?/([\w.\-]+)|heroic://launch\S*?[?&]appName=([\w.\-]+)")
_LUTRIS = re.compile(r"lutris:rungameid/(\d+)")
_LAUNCHERS = re.compile(
    r"^(epic games( store| launcher)?|ea app|ea desktop|ubisoft connect|uplay|battle\.net|gog galaxy|amazon games|itch(\.io)?|"
    r"rockstar games launcher|heroic.*|lutris|bottles|nonsteamlaunchers)$", re.I
)
_PREFIX_OPTION = re.compile(r"\b(?:STEAM_COMPAT_DATA_PATH|WINEPREFIX)=(?:\"([^\"]+)\"|'([^']+)'|(\S+))")


def parse(data: bytes) -> dict:
    """Read Valve's binary KeyValues. Raises ValueError if the file is damaged."""
    position = 0

    def text() -> str:
        nonlocal position
        end = data.index(b"\0", position)
        value, position = data[position:end].decode("utf-8", "replace"), end + 1
        return value

    def table(depth: int) -> dict:
        nonlocal position
        result: dict = {}
        while depth < 8 and position < len(data):
            kind, position = data[position], position + 1
            if kind == 8:
                return result
            key = text().lower()
            if kind == 0:
                result[key] = table(depth + 1)
            elif kind == 1:
                result[key] = text()
            elif kind in (2, 3, 7, 10):  # int, float, two 64-bit types
                size = 4 if kind in (2, 3) else 8
                if position + size > len(data):
                    break
                result[key] = int.from_bytes(data[position : position + size], "little")
                position += size
            else:
                break
        raise ValueError("damaged shortcuts file")

    return table(0)


def _json(path: Path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _wine_prefix(settings, home: Path) -> str:
    value = settings.get("winePrefix") if isinstance(settings, dict) else None
    return value.replace("~", str(home), 1) if isinstance(value, str) else ""


def _script(exe: str) -> str:
    """Some launchers add a small script to Steam. The real command is inside it."""
    try:
        with open(exe, "rb") as file:
            start = file.read(4096)
    except (OSError, ValueError):
        return ""
    return start.decode("utf-8", "replace") if start.startswith(b"#!") else ""


def _pfx(folder: Path) -> Path | None:
    """Proton keeps the Windows folder in ``pfx``, plain Wine uses the folder itself."""
    return next((path for path in (folder / "pfx", folder) if (path / "drive_c").is_dir()), None)


_PROGRAM_FOLDER = re.compile(r"^(bin(aries)?|bin(32|64)|x(86|64)|win(32|64|dows)?|wingdk|build|release|shipping)$", re.I)
_COLLECTION = re.compile(r"^(games?|downloads?|desktop|documents|program files.*|common)$", re.I)


def _own_folder(folder: Path, home: Path) -> Path | None:
    """The game's folder, unless it is a place like ~/Downloads that holds more than this game."""
    while _PROGRAM_FOLDER.match(folder.name):  # Game/Binaries/Win64 says nothing about which game it is
        folder = folder.parent
    if _COLLECTION.match(folder.name):
        return None
    shared = folder == home or folder in home.parents or folder.parent == home or os.path.ismount(folder)
    return folder if folder.is_absolute() and not shared and folder.is_dir() else None


def _installed_at(node, app: str) -> str:
    """Heroic keeps one list per store, each in its own shape. Find this game's folder in any of them."""
    if isinstance(node, dict):
        named = node.get(app)
        entry = named if isinstance(named, dict) else node
        if entry is not node or app in (node.get("appName"), node.get("app_name"), node.get("id")):
            for key in ("install_path", "path", "folder_name"):
                if isinstance(entry.get(key), str):
                    return entry[key]
        node = list(node.values())
    for child in node if isinstance(node, list) else ():
        found = _installed_at(child, app)
        if found:
            return found
    return ""


def _heroic(app: str, home: Path) -> tuple[Path | None, Path | None, bool]:
    for base in (home / ".var/app/com.heroicgameslauncher.hgl/config/heroic", home / ".config/heroic"):
        config = _json(base / "config.json")
        default = _wine_prefix(config.get("defaultSettings") if isinstance(config, dict) else None, home)
        prefixes = {}
        for path in (base / "GamesConfig").glob("*.json"):
            settings = _json(path)
            prefixes[path.stem] = _wine_prefix(settings.get(path.stem) if isinstance(settings, dict) else None, home)
        folder = next(
            filter(None, (_installed_at(_json(base / name), app) for name in (
                "legendaryConfig/legendary/installed.json", "gog_store/installed.json",
                "nile_config/nile/installed.json", "sideload_apps/library.json",
            ))), "",
        )
        if app in prefixes or folder:
            prefix = prefixes.get(app) or default
            shared = prefix == default or list(prefixes.values()).count(prefix) > 1
            return _own_folder(Path(folder), home), _pfx(Path(prefix)) if prefix else None, shared
    return None, None, False


def _lutris(ident: str, home: Path) -> tuple[Path | None, Path | None, bool]:
    flatpak = home / ".var/app/net.lutris.Lutris"
    for data, config in ((home / ".local/share/lutris", home / ".config/lutris"),
                         (flatpak / "data/lutris", flatpak / "config/lutris")):
        if not (data / "pga.db").is_file():
            continue
        try:
            database = sqlite3.connect(f"{(data / 'pga.db').as_uri()}?mode=ro", uri=True, timeout=1)
            try:
                row = database.execute("SELECT configpath FROM games WHERE id = ?", (int(ident),)).fetchone()
            finally:
                database.close()
        except sqlite3.Error:
            continue
        for folder in (config, data):
            try:
                text = (folder / "games" / f"{row[0]}.yml").read_text("utf-8")
            except (OSError, TypeError):
                continue
            values = {key: value.strip("'\" ") for key, value in re.findall(r"^\s+(exe|prefix):[ \t]*(.+)$", text, re.M)}
            prefix = Path(values["prefix"]) if values.get("prefix") else None
            exe = (prefix or Path()) / values.get("exe", "")
            return _own_folder(exe.parent, home) if values.get("exe") else None, _pfx(prefix) if prefix else None, False
    return None, None, False


def _locate(exe: str, options: str, home: Path) -> tuple[Path | None, Path | None, bool]:
    """Install folder, Windows folder, and whether other games use that Windows folder too."""
    command = f"{exe} {options} {_script(exe)}"
    if match := _HEROIC.search(command):
        return _heroic(match[1] or match[2], home)
    if match := _LUTRIS.search(command):
        return _lutris(match[1], home)
    install = _own_folder(Path(exe).parent, home) if _PC_BINARY.search(exe) else None
    if match := _PREFIX_OPTION.search(options):
        return install, _pfx(Path(match[1] or match[2] or match[3])), True
    return install, None, False


def games(root: Path, home: Path) -> dict[str, Game]:
    found = {}
    for path in sorted(root.glob("userdata/*/config/shortcuts.vdf")):
        try:
            items = parse(path.read_bytes()).get("shortcuts", {})
        except (OSError, ValueError):
            continue
        for item in items.values() if isinstance(items, dict) else ():
            if not isinstance(item, dict) or not isinstance(item.get("appid"), int):
                continue
            exe, options, name = (str(item.get(key, "")) for key in ("exe", "launchoptions", "appname"))
            quoted = re.match(r'"([^"]+)"', exe)
            exe, appid = quoted[1] if quoted else exe, str(item["appid"])
            install, prefix, shared = _locate(exe, options, home)
            own = (root / "steamapps/compatdata" / appid / "pfx").is_dir()
            if name and not _LAUNCHERS.match(name.strip()) and (install or prefix or own or _PC_BINARY.search(exe)):
                found[appid] = Game(
                    appid=appid, name=name, library=root, install_dir=install, installed=True,
                    prefix=prefix, shared=shared, options=options, shortcut=True,
                )
    return found
