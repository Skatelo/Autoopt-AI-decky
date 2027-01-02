"""Read-only discovery: Steam libraries, hardware, config files and the plugin stack.

Every function here blocks on the filesystem; callers run them in a worker thread.
"""
from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import native

MAX_CONFIG_BYTES = 1024 * 1024
MAX_CONFIGS = 6
MAX_WALK_ENTRIES = 60_000

# ---------------------------------------------------------------- Steam files

_VDF_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([{}])|//[^\n]*|([^\s{}"]+)')


def parse_vdf(text: str) -> dict:
    """Parse Valve KeyValues text. Keys are lower-cased because Steam's casing varies."""
    root: dict = {}
    stack = [root]
    key = None
    for match in _VDF_TOKEN.finditer(text):
        quoted, brace, bare = match.groups()
        if brace == "{":
            if key is None:
                raise ValueError("unexpected { in VDF")
            child = stack[-1].get(key)
            if not isinstance(child, dict):
                child = stack[-1][key] = {}
            stack.append(child)
            key = None
        elif brace == "}":
            if len(stack) == 1:
                raise ValueError("unexpected } in VDF")
            stack.pop()
            key = None
        elif quoted is not None or bare is not None:
            token = re.sub(r"\\(.)", r"\1", quoted) if quoted is not None else bare
            if key is None:
                key = token.lower()
            else:
                stack[-1][key] = token
                key = None
    if len(stack) != 1:
        raise ValueError("unterminated VDF block")
    return root


def _read_vdf(path: Path) -> dict:
    try:
        return parse_vdf(path.read_text("utf-8", "replace"))
    except (OSError, ValueError):
        return {}


def steam_root(home: Path) -> Path:
    flatpak = ".var/app/com.valvesoftware.Steam/.local/share/Steam"
    for relative in (".local/share/Steam", ".steam/steam", ".steam/root", flatpak):
        if (home / relative / "steamapps").is_dir():
            return home / relative
    return home / ".local/share/Steam"


def libraries(root: Path) -> list[Path]:
    """All mounted Steam libraries: internal drive and SD cards."""
    found = [root]
    for source in (root / "steamapps/libraryfolders.vdf", root / "config/libraryfolders.vdf"):
        folders = _read_vdf(source).get("libraryfolders", {})
        for entry in folders.values() if isinstance(folders, dict) else ():
            path = entry.get("path") if isinstance(entry, dict) else entry  # old format: plain string
            if isinstance(path, str) and path.startswith("/"):
                found.append(Path(path))
    unique = {}
    for library in found:
        if (library / "steamapps").is_dir():
            unique.setdefault(os.path.realpath(library), library)
    return list(unique.values())


@dataclass
class Game:
    appid: str
    name: str
    library: Path
    install_dir: Path | None  # None: only the Windows folder of a non-Steam game is known
    installed: bool
    buildid: str = ""
    # Only for games added to Steam from elsewhere:
    shortcut: bool = False
    prefix: Path | None = None  # its Windows folder, if that is not Steam's own
    shared: bool = False  # other games live in that Windows folder too
    options: str = ""  # its launch options


_TOOL_NAMES = re.compile(
    r"^(Proton\b|Steam Linux Runtime|Steamworks Common|SteamVR\b|Steam Controller|Lossless Scaling$)", re.I
)


def installed_games(root: Path) -> dict[str, Game]:
    games: dict[str, Game] = {}
    for library in libraries(root):
        for manifest in (library / "steamapps").glob("appmanifest_*.acf"):
            state = _read_vdf(manifest).get("appstate", {})
            appid, name = state.get("appid", ""), state.get("name", "")
            folder = state.get("installdir", "")
            if not (isinstance(appid, str) and appid.isascii() and appid.isdigit() and name and folder):
                continue
            if _TOOL_NAMES.match(name) or folder in (".", "..") or "/" in folder:
                continue
            flags = state.get("stateflags", "0")
            games[appid] = Game(
                appid=appid,
                name=name,
                library=library,
                install_dir=library / "steamapps/common" / folder,
                installed=flags.isdigit() and bool(int(flags) & 4),
                buildid=str(state.get("buildid", "")),
            )
    return games


_PROC = Path("/proc")


def _ask(proc: Path, *question: str) -> str | None:
    """The helper in Rust looks through the processes for much less processor time. None: it cannot, so Python has to."""
    return native.helper.ask(*question) if proc == _PROC else None


def running_games(proc: Path = _PROC) -> set[str]:
    """Steam starts every game through ``reaper SteamLaunch AppId=<id>``."""
    if (told := _ask(proc, "games")) is not None:
        return set(told.split())
    found = set()
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                arguments = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if b"SteamLaunch" in arguments:
                found |= {item[6:].decode() for item in arguments if re.fullmatch(rb"AppId=\d+", item)}
    return found


def _read_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        return b""


def _environment(entry: Path) -> list[str]:
    return _read_bytes(entry / "environ").decode("utf-8", "replace").split("\0")


def game_environment(appid: str, proc: Path = Path("/proc")) -> set[str]:
    """What the running game was really started with. Empty if that cannot be read."""
    found: set[str] = set()
    for entry in proc.iterdir():
        if entry.name.isdigit():
            variables = _environment(entry)
            if f"SteamAppId={appid}" in variables or f"SteamGameId={appid}" in variables:
                found.update(variables)
    return found


_ANR_SILENT = 30  # seconds without news: it stopped
_HELIXSR_SILENT = 60  # it writes every 600 real frames, which is 25 seconds at 24 FPS
# Threads that AMD's and Intel's libraries start when frame generation is switched on, and end when it is off. Linux keeps 15 letters.
# The helper in Rust has the same list.
_GENERATORS = {"AMD FSR Interpo": "FSR", "AMD ML Interpol": "FSR", "XeSS-FG Present": "XeSS"}


def generator(appid: str, proc: Path = _PROC) -> str:
    """Who generates frames inside the running game right now: the game itself, or OptiScaler with the same libraries."""
    if (told := _ask(proc, "generator", appid)) is not None:
        return told
    for entry in proc.iterdir():
        if entry.name.isdigit() and {f"SteamAppId={appid}", f"SteamGameId={appid}"} & set(_environment(entry)):
            for thread in entry.glob("task/*/comm"):
                if name := _GENERATORS.get(_read_bytes(thread).decode("utf-8", "replace").strip()):
                    return name
    return ""


def fps_counter(proc: Path = _PROC) -> tuple[bool, set[str], str]:
    """Is this Game Mode, which processes draw SteamOS's FPS counter, and what Steam told them to draw."""
    if (told := _ask(proc, "counter")) is not None:
        mode, drawing, path = told.split("\t")
        return mode == "1", set(drawing.split()), _read(Path(path)) if path else ""
    game_mode, processes, config = False, set(), ""
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                name = (entry / "comm").read_text().strip()
            except OSError:
                continue
            game_mode |= name.startswith("gamescope")
            if name == "mangoapp" and _read_bytes(entry / "cmdline"):  # empty: it crashed and is only still listed
                processes.add(entry.name)
                path = next((item.partition("=")[2] for item in _environment(entry) if item.startswith("MANGOHUD_CONFIGFILE=")), "")
                config = _read(Path(path)) if path else ""
    return game_mode, processes, config


def is_running(appid: str, proc: Path = Path("/proc")) -> bool:
    return appid in running_games(proc)


def wine_running(prefix: Path, proc: Path = _PROC) -> bool:
    """Is this Windows folder in use? Wine holds the registry in memory and overwrites the file when it exits."""
    try:
        info = prefix.stat()
    except OSError:
        return False
    # Every Wine server works in a folder named after the device and inode of its Windows folder.
    wanted = f"server-{info.st_dev:x}-{info.st_ino:x}"
    if (told := _ask(proc, "wine", wanted)) is not None:
        return told == "1"
    for entry in proc.iterdir():
        if entry.name.isdigit():
            try:
                if (entry / "comm").read_text().startswith("wineserver") and (
                    os.path.basename(os.readlink(entry / "cwd")) == wanted
                ):
                    return True
            except PermissionError:
                return True  # a Wine server that hides what it serves
            except OSError:
                continue
    return False


def launch_options(root: Path, appid: str) -> str:
    """Read (never write) the game's launch options from localconfig.vdf."""
    files = []
    for path in root.glob("userdata/*/config/localconfig.vdf"):
        try:
            files.append((path.stat().st_mtime, path))
        except OSError:
            continue
    for _, path in sorted(files, reverse=True):
        node = _read_vdf(path).get("userlocalconfigstore", {})
        for key in ("software", "valve", "steam", "apps", appid):
            node = node.get(key, {}) if isinstance(node, dict) else {}
        if isinstance(node, dict) and node:
            options = node.get("launchoptions", "")
            return options if isinstance(options, str) else ""
    return ""


# ---------------------------------------------------------------- hardware


def _read(path: Path) -> str:
    try:
        return path.read_text("utf-8", "replace").strip()
    except OSError:
        return ""


def edid_refresh(edid: bytes) -> int:
    """Highest vertical refresh rate that a screen advertises in its EDID, or 0. Fast modes are often only in its extension blocks."""
    if len(edid) < 128 or edid[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return 0
    best, own, offsets = 0, None, [54, 72, 90, 108]
    for start in range(128, len(edid) - 127, 128):
        if edid[start] == 2:  # CTA-861: where its detailed timings begin
            offsets += range(start + edid[start + 2], start + 127 - 17, 18)
    for offset in offsets:
        block = edid[offset : offset + 18]
        clock = int.from_bytes(block[0:2], "little") * 10_000
        if clock:
            width = block[2] + ((block[4] & 0xF0) << 4) + block[3] + ((block[4] & 0x0F) << 8)
            height = block[5] + ((block[7] & 0xF0) << 4) + block[6] + ((block[7] & 0x0F) << 8)
            own = own or block[2:8]
            if width and height and (offset < 128 or block[2:8] == own):  # a 4K TV with 60 Hz often lists 120 Hz for smaller pictures there
                best = max(best, round(clock / (width * height)))
        elif block[3] == 0xFD:  # display range limits; flag bit 1 adds 255 to the maximum rate
            best = max(best, block[6] + (255 if block[4] & 0x02 else 0))
    return best


_GPU_VENDORS = {"1002": "AMD", "10de": "NVIDIA", "8086": "Intel"}


def gpu_name(vendor: str, device: str, revision: str, share: Path) -> str:
    """Marketing name from the ID lists SteamOS ships; the raw PCI ID if they do not know the card."""
    brand = _GPU_VENDORS.get(vendor, "")
    if brand == "AMD":  # one AMD device ID covers several cards; the revision tells them apart
        exact = re.search(
            rf"^{device},\s*{revision},\s*(.+)$", _read(share / "libdrm/amdgpu.ids"), re.I | re.M
        )
        if exact:
            return exact.group(1).strip()
    block = re.search(rf"^{vendor}  .*\n((?:[\t#].*\n)*)", _read(share / "hwdata/pci.ids") + "\n", re.M)
    found = re.search(rf"^\t{device}  (.+)$", block.group(1), re.M) if block else None
    if not found:
        return f"{brand} GPU {vendor}:{device}".strip()
    name = re.search(r"\[(.+)\]", found.group(1))
    return f"{brand} {name.group(1) if name else found.group(1)}".strip()


def detect_gpus(sys: Path, share: Path) -> tuple[str, int]:
    """Names of all graphics cards, and video memory in MB (0 = unknown)."""
    names, vram, vendors = [], 0, set()
    for card in sorted((sys / "class/drm").glob("card*")):
        ids = [_read(card / "device" / part).lower().removeprefix("0x") for part in ("vendor", "device", "revision")]
        if "-" in card.name or not all(re.fullmatch(r"[0-9a-f]{2,4}", part) for part in ids):
            continue
        vendors.add(ids[0])
        names.append(gpu_name(*ids, share))
        value = _read(card / "device/mem_info_vram_total")  # amdgpu only
        vram = max(vram, int(value) // 2**20 if value.isdigit() else 0)
    # Next to an NVIDIA card, the AMD number is the small share of the processor's built-in graphics.
    return " + ".join(names), 0 if "10de" in vendors else vram


def detect_hardware(
    sys: Path = Path("/sys"), proc: Path = Path("/proc"), share: Path = Path("/usr/share")
) -> dict:
    dmi = sys / "class/dmi/id"
    product, board = _read(dmi / "product_name"), _read(dmi / "board_name")
    names = {product.lower(), board.lower()}
    if "galileo" in names:
        model, name, internal = "deck_oled", "Steam Deck OLED", 90
    elif "jupiter" in names:
        model, name, internal = "deck_lcd", "Steam Deck LCD", 60
    elif "fremont" in names:
        model, name, internal = "steam_machine", "Steam Machine", 0
    else:
        vendor = _read(dmi / "sys_vendor")
        model, name, internal = "generic", f"{vendor} {product}".strip() or "SteamOS PC", 0

    displays = []
    for connector in sorted((sys / "class/drm").glob("card*-*")):
        if _read(connector / "status") != "connected":
            continue
        is_internal = any(tag in connector.name for tag in ("eDP", "DSI", "LVDS"))
        try:
            refresh = edid_refresh((connector / "edid").read_bytes())
        except OSError:
            refresh = 0
        size = (_read(connector / "modes").splitlines() or [""])[0]
        width, _, height = size.partition("x")
        if is_internal and width.isdigit() and height.isdigit() and int(width) < int(height):
            size = f"{height}x{width}"  # handhelds with a panel that is built in sideways; gamescope turns the picture
        displays.append(
            {
                "connector": connector.name.split("-", 1)[1],
                "internal": is_internal,
                "resolution": size,
                "refresh_hz": internal if is_internal and internal else refresh or 60,
            }
        )
    external = [d for d in displays if not d["internal"]]
    active = (external or displays or [{"resolution": "", "refresh_hz": internal or 60}])[0]
    if internal and not external:
        active = {**active, "resolution": "1280x800", "refresh_hz": internal}

    gpu, vram = detect_gpus(sys, share)
    memory = re.search(r"MemTotal:\s+(\d+)", _read(proc / "meminfo"))
    cpu = re.search(r"model name\s*:\s*(.+)", _read(proc / "cpuinfo"))
    return {
        "model": model,
        "name": name,
        "cpu": cpu.group(1).strip() if cpu else "",
        "gpu": gpu,
        "ram_mb": int(memory.group(1)) // 1024 if memory else 0,
        "vram_mb": vram,
        "resolution": active["resolution"],
        "refresh_hz": active["refresh_hz"],
        "external_display": bool(external),
        "displays": displays,
    }


def gpu_busy(sys: Path = Path("/sys")) -> int | None:
    """How busy the graphics card is, in percent. Only AMD's driver tells without extra tools."""
    devices = [card / "device" for card in (sys / "class/drm").glob("card*") if "-" not in card.name]
    if any(_read(device / "vendor") == "0x10de" for device in devices):
        return None  # the number would be that of the processor's built-in graphics
    values = [_read(device / "gpu_busy_percent") for device in devices]
    return max((int(value) for value in values if value.isdigit() and int(value) <= 100), default=None)


# ---------------------------------------------------------------- config files

_PLAIN_SUFFIXES = {".ini", ".cfg", ".json", ".settings", ".mxml"}
# Any other ending is also used for save games, notes and shipped game data, so those files need a
# telling name and are only accepted in the player's own folders. Never accepted: programs, logs, archives, media.
_FOREIGN_SUFFIXES = set(
    ".exe .dll .so .sys .bin .bat .cmd .ps1 .vbs .js .mjs .py .pyc .sh .jar .class .lnk .url .desktop .reg .vdf .acf "
    ".log .bak .old .orig .tmp .dmp .pdb .zip .7z .rar .gz .pak .ucas .utoc .cache .html .htm .css .md .pdf .csv "
    ".png .jpg .jpeg .bmp .dds .tga .ico .gif .webp .mp4 .webm .bik .wav .ogg .mp3 .wem .ttf .otf".split()
)
_SETTINGS_NAME = re.compile(r"graphic|video|display|setting|config|option|pref|^attributes\.|^system\.", re.I)
_OTHER_SETTINGS = re.compile(r"graphic|setting|config|option|pref", re.I)  # only named in a message
REGISTRY = "user.reg"
# Files that belong to other tools. Never edited, never even offered to the AI.
_PROTECTED_NAMES = re.compile(
    r"^(optiscaler|_?nvngx|fakenvapi|helixsr|dlsstweaks|dlss-enabler|dlssg_to|anr[._]|nr_fg|fsr4injector|dxvk|vkd3d|vkbasalt|reshade|"
    r"mangohud|mako|lsfg|steam_|localconfig|shortcuts|sharedconfig|libraryfolders|appmanifest|loginusers|"
    r"package|package-lock|tsconfig)",
    re.I,
)
_PROTECTED_PARTS = re.compile(
    r"^(mako.*|lsfg.*|fgmod|anr|apex neural rendering.*|helixsr.*|vkbasalt|mangohud|reshade.*|optiscaler.*|easyanticheat.*|battleye|"
    r"punkbuster|vulkan|implicit_layer\.d)$",
    re.I,
)
_SKIP_DIRS = re.compile(
    r"^(temp|tmp|cache|.*cache|crash.*|logs?|savegames?|saves?|screenshots|microsoft|packages|"
    r"node_modules|_?commonredist|redist.*|directx|dotnet.*|mono|locales?|cef.*|telemetry|"
    r"thirdparty|__pycache__|\.git)$",
    re.I,
)
_NAME_HINT = re.compile(
    r"(graphic|video|render|display|scalab|quality|setting|config|option|user|pref|system|engine|profile)", re.I
)
_GRAPHICS_WORDS = (
    "shadow", "texture", "anisotrop", "vsync", "resolution", "antialias", "motionblur", "bloom",
    "fog", "reflection", "framerate", "fps", "quality", "viewdistance", "foliage", "lod",
    "ambientocclusion", "ssao", "fullscreen", "dlss", "fsr", "upscal", "raytrac", "shader",
    "streaming", "particle", "postprocess", "depthoffield",
)
_UE_ENGINE = re.compile(r"/saved/config/[^/]+/engine\.ini$", re.I)
# What the files of a game tell about it before it was ever started.
_ENGINES = (
    ("Unreal Engine", re.compile(r"-win64-shipping\.exe$|^ue4prereq", re.I)),
    ("Unity", re.compile(r"^unityplayer\.(dll|so)$", re.I)),
    ("Source", re.compile(r"^gameinfo\.(txt|gi)$", re.I)),
    ("RE Engine", re.compile(r"^re_chunk_000\.pak$", re.I)),
    ("CryEngine", re.compile(r"^crysystem\.dll$", re.I)),
)
_FEATURES = (
    ("DLSS", re.compile(r"^nvngx_dlss\.dll$", re.I)),
    ("DLSS frame generation", re.compile(r"^nvngx_dlssg\.dll$", re.I)),
    ("DLSS ray reconstruction", re.compile(r"^nvngx_dlssd\.dll$", re.I)),
    ("FSR", re.compile(r"^ffx_fsr.*\.dll$", re.I)),
    ("FSR 3.1 or newer", re.compile(r"^amd_fidelityfx_(dx12|loader_dx12|upscaler_dx12)\.dll$", re.I)),
    ("FSR 3.1 for Vulkan", re.compile(r"^amd_fidelityfx_vk\.dll$", re.I)),
    ("FSR frame generation", re.compile(r"^(amd_fidelityfx_framegeneration|ffx_frameinterpolation).*\.dll$", re.I)),
    ("XeSS", re.compile(r"^libxess\.dll$", re.I)),
    ("XeSS frame generation", re.compile(r"^libxess_fg\.dll$", re.I)),
)
# Files that tools put next to a game to take the place of its DLSS or FSR.
_SWAP_FILES = re.compile(
    r"^(anr\.ini|_?nvngx\.dll|helixsr\.dll|helixsr-install\.json|amdxcffx64\.dll|dlssg_to_fsr3.*\.dll|dlss-enabler.*\.dll)$", re.I
)
# Names in OptiScaler.ini. A custom upscaler or frame generator is called there what it is called.
_BACKENDS = {
    "ffx": "FSR 3/4", "fsr31": "FSR 3", "fsr22": "FSR 2", "fsr21": "FSR 2", "xess": "XeSS", "dlss": "DLSS",
    "nukems": "FSR 3 frame generation", "arturs": "DLSS Enabler", "combo": "FSR and DLSS Enabler",
    "helixsr": "HelixSR", "helixsr-fg": "HelixSR frame generation",
}
_ANTICHEAT = re.compile(r"^(easyanticheat|eac_|eosac|battleye|beclient|beservice|start_protected_game|punkbuster)", re.I)


def is_protected(path: Path) -> bool:
    """True for anything outside the plain-text game configs this plugin may edit."""
    if path == Path(REGISTRY):
        return False
    return (
        path.suffix.lower() in _FOREIGN_SUFFIXES
        or bool(_PROTECTED_NAMES.match(path.name))
        or any(_PROTECTED_PARTS.match(part) for part in path.parts[:-1])
    )


@dataclass
class ConfigFile:
    label: str  # "prefix", "install", "home", "userdata" or "registry"
    root: Path
    relative: str
    score: int = 0

    @property
    def id(self) -> str:
        return f"{self.label}/{self.relative}"

    @property
    def path(self) -> Path:
        return self.root / self.relative

    @property
    def ue_engine(self) -> bool:
        """Unreal's per-user Engine.ini: the one file that accepts new console variables."""
        return self.label == "prefix" and bool(_UE_ENGINE.search("/" + self.relative))


@dataclass
class Scan:
    configs: list[ConfigFile] = field(default_factory=list)
    exes: set[str] = field(default_factory=set)
    optiscaler: list[Path] = field(default_factory=list)
    swaps: list[Path] = field(default_factory=list)  # files of other tools that replace the game's DLSS or FSR
    anticheat: bool = False
    played: bool = False  # the game has been started at least once
    engine: str = ""
    features: set[str] = field(default_factory=set)  # upscalers the game ships with
    unreadable: list[str] = field(default_factory=list)  # settings files in a format nobody can patch safely


def _plain(name: str) -> str:
    return re.sub(r"[\W_]", "", name).lower()


def _names(game: Game) -> set[str]:
    """What folders of this game may be called: its title, its install folder, or Unreal's project name."""
    names = {game.name}
    if game.install_dir:
        names |= {game.install_dir.name, *(path.parent.name for path in game.install_dir.glob("*/Binaries"))}
    return {_plain(name) for name in names} - {"", "engine"}


def _named_folders(top: Path, bases: tuple[str, ...], names: set[str]) -> list[Path]:
    """Folders called like the game, either directly in a base folder or inside one named after the studio."""
    found = []

    def look(folder: Path, deeper: int) -> None:
        try:
            children = sorted(entry.name for entry in os.scandir(folder) if entry.is_dir(follow_symlinks=False))
        except OSError:
            return
        for name in children:
            if _plain(name) in names:
                found.append(folder / name)
            elif deeper and name not in ("Steam", "unity3d", "godot"):
                look(folder / name, deeper - 1)

    for base in bases:
        look(top / base, 1)
    return found


def native_folders(game: Game, home: Path) -> list[Path]:
    """Where a Linux version keeps its settings: folders in the home directory named after the game."""
    bases = (".config", ".config/unity3d", ".local/share", ".local/share/godot/app_userdata")
    return _named_folders(home, bases, _names(game))


_WORDS = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def words(name: str) -> str:
    return " ".join(_WORDS.findall(name)).lower()


_REGISTRY_LINE = re.compile(r'^(?:\[(?P<section>[^\r\n]*)\][^\]\r\n]*|"(?P<name>[^"\\\r\n]+)"=(?P<value>[^\r\n]*))$', re.M)
_SYSTEM_KEYS = re.compile(r"^software/(wine|microsoft|classes|valve|khronos|policies|wow6432node)(/|$)", re.I)
_REGISTRY_FOLDER = re.compile(r"^(graphics?|video|display|render(ing|er)?)( ?(settings|options|quality))?$")
_REGISTRY_NAME = re.compile(
    r"graphics|quality|shadow|texture|aniso|\bv ?sync|anti ?alias|\b(ms|fx|sm|t)aa\b|motion ?blur|\bbloom\b|\bfog\b|"
    r"volumetric|reflection|frame ?rate|\bfps\b|(view|draw) ?distance|foliage|\bgrass\b|\blod\b|occlusion|\bss(ao|r)\b|"
    r"\bdlss|\bfsr|\bxess|upscal|ray ?trac|shader|particle|post ?process|depth ?of ?field|tessell|render ?scale|"
    r"chromatic|film ?grain|lens ?flare|frame ?gen"
)


def registry_lines(text: str):
    """Every graphics value of a Wine registry file: section, name, and the match of its line."""
    section = ""
    for line in _REGISTRY_LINE.finditer(text):
        if line["section"] is not None:
            section = line["section"].replace("\\\\", "/")
        elif registry_setting(section, line["name"]):
            yield section, line["name"], line


def registry_setting(section: str, name: str) -> bool:
    """Is this registry value about graphics? Everything else, such as save games, must stay invisible."""
    if not section.lower().startswith("software/") or _SYSTEM_KEYS.match(section):
        return False
    return bool(_REGISTRY_FOLDER.match(words(section.rpartition("/")[2])) or _REGISTRY_NAME.search(words(name)))


def _registry_has_settings(prefix: Path) -> bool:
    return any(registry_lines(_read(prefix / REGISTRY)))


def windows_folder(game: Game, root: Path) -> Path | None:
    """The game's Proton or Wine folder. Proton keeps it in the game's library or the main one."""
    own = [library / "steamapps/compatdata" / game.appid / "pfx" for library in (game.library, root)]
    return next((path for path in ([game.prefix] if game.prefix else own) if (path / "drive_c/users").is_dir()), None)




def in_use(game: Game, root: Path) -> bool:
    """Nothing may be written while the game, or Wine on its behalf, can still overwrite it."""
    windows = windows_folder(game, root)
    return is_running(game.appid) or bool(windows and wine_running(windows))


def config_roots(game: Game, root: Path, home: Path) -> dict[str, Path]:
    """Folders that may be edited."""
    roots = {}
    windows = windows_folder(game, root)
    if windows:
        users = [path for path in sorted((windows / "drive_c/users").iterdir()) if path.name != "Public" and path.is_dir()]
        users.sort(key=lambda path: path.name != "steamuser")
        if users:
            roots["prefix"] = users[0]
        if not game.shared:
            roots["registry"] = windows
    if game.install_dir and game.install_dir.is_dir():
        roots["install"] = game.install_dir
    roots["home"] = home  # only the folders from native_folders() are ever searched
    roots["userdata"] = root / "userdata"  # only this game's "local" folder; "remote" belongs to Steam Cloud
    return roots


def safe_target(root: Path, path: Path) -> bool:
    """The file is a regular file and no symlink leads out of (or through) its root."""
    if path.is_symlink() or not path.is_file():
        return False
    return os.path.realpath(path) == os.path.join(os.path.realpath(root), os.path.relpath(path, root))


_BINARY = re.compile(rb"[\0-\x08\x0e-\x1a\x1c-\x1f]")


def is_text(data: bytes) -> bool:
    # Elden Ring writes UTF-16 XML without a byte order mark.
    return data.startswith((b"\xff\xfe", b"\xfe\xff", b"<\0")) or not _BINARY.search(data)


def _score(path: Path, label: str) -> int:
    try:
        size = path.stat().st_size
        if size > MAX_CONFIG_BYTES or (size == 0):
            return 0
        data = path.read_bytes()
    except OSError:
        return 0
    if not is_text(data):
        return 0
    compact = re.sub(r"[\s_\-.]", "", data.replace(b"\0", b"").decode("latin-1").lower())
    hits = sum(word in compact for word in _GRAPHICS_WORDS)
    unreal = label == "prefix" and bool(_UE_ENGINE.search(path.as_posix()))
    if hits < 3 and not unreal:
        return 0
    return hits * 4 + (15 if _NAME_HINT.search(path.name) else 0) + (25 if label != "install" else 0) + 40 * unreal


def _may_hold_settings(name: str, label: str) -> bool:
    suffix = Path(name).suffix.lower()
    if suffix in _FOREIGN_SUFFIXES:
        return False
    return suffix in _PLAIN_SUFFIXES or (label != "install" and bool(_SETTINGS_NAME.search(name)))


def scan_game(game: Game, root: Path, home: Path) -> Scan:
    """Walk the game's folders once, collecting everything later steps need."""
    result = Scan()
    roots = config_roots(game, root, home)
    places = [("install", game.install_dir, game.install_dir)] if "install" in roots else []
    if "prefix" in roots:
        user = roots["prefix"]
        result.played = not game.shared
        bases = ("AppData/Local", "AppData/LocalLow", "AppData/Roaming", "Documents", "Documents/My Games", "Saved Games")
        folders = _named_folders(user, bases, _names(game)) if game.shared else [user]
        places += [("prefix", user, folder) for folder in folders]
    places += [("home", home, folder) for folder in native_folders(game, home)]
    places += [("userdata", roots["userdata"], path) for path in sorted(roots["userdata"].glob(f"*/{game.appid}/local"))]
    if "registry" in roots and _registry_has_settings(roots["registry"]):
        result.configs.append(ConfigFile("registry", roots["registry"], REGISTRY, 100))
    for label, base, top in places:
        result.played |= label != "install"
        budget = MAX_WALK_ENTRIES
        for folder, dirs, files in os.walk(top, followlinks=False):
            relative = os.path.relpath(folder, top)
            depth = 0 if relative == "." else relative.count(os.sep) + 1
            budget -= len(dirs) + len(files)
            if label == "install" and any(_ANTICHEAT.match(name) for name in (*dirs, *files)):
                result.anticheat = True
            # Unreal keeps its shipped defaults in Engine/Config; users never edit those.
            unreal_defaults = relative.lower().endswith("engine/config")
            third_party = "thirdparty" in relative.lower().split(os.sep)  # searched for upscalers only
            here = Path(folder)
            for name in files:
                lower = name.lower()
                if label == "install":
                    result.engine = result.engine or next((e for e, pattern in _ENGINES if pattern.search(name)), "")
                    result.features |= {feature for feature, pattern in _FEATURES if pattern.search(name)}
                if label == "install" and lower.endswith(".exe"):
                    result.exes.add(name)
                if lower in ("optiscaler.ini", "optiscaler.dll", "optiscaler.asi"):
                    result.optiscaler.append(here / name)
                if label == "install" and _SWAP_FILES.match(name):
                    result.swaps.append(here / name)
                path = here / name
                if third_party or not _may_hold_settings(name, label):
                    continue
                if unreal_defaults or is_protected(path.relative_to(base)) or not safe_target(base, path):
                    continue
                score = _score(path, label)
                if not score and label != "install" and path.suffix.lower() not in _PLAIN_SUFFIXES and _OTHER_SETTINGS.search(name):
                    result.unreadable.append(name)
                if score:
                    result.configs.append(ConfigFile(label, base, str(path.relative_to(base)), score))
            dirs[:] = [] if depth >= 10 or budget <= 0 else sorted(
                d for d in dirs if not _SKIP_DIRS.match(d) or (label == "install" and d.lower() == "thirdparty")
            )
            if budget <= 0:
                break
    if result.optiscaler:
        result.features.clear()  # it brings the same files along
    if result.anticheat:
        # Multiplayer integrity checks may cover the install folder, so stay out of it.
        result.configs = [config for config in result.configs if config.label != "install"]
    result.configs.sort(key=lambda config: (-config.score, config.id))
    del result.configs[MAX_CONFIGS:]
    return result


# ---------------------------------------------------------------- plugin stack


def _decky_plugins(decky_home: Path) -> list[str]:
    names = []
    for manifest in decky_home.glob("plugins/*/plugin.json"):
        try:
            names.append(str(json.loads(manifest.read_text("utf-8")).get("name", "")))
        except (OSError, ValueError, AttributeError):
            continue
    return names


def _profile_matches(path: Path, game: Game, exes: set[str]) -> bool:
    """Does a MAKO / LSFG-VK profile list this game? Matched as quoted TOML strings."""
    quoted = {value.lower() for value in re.findall(r'"([^"\n]*)"', _read(path))}
    return bool(quoted & {game.appid, *(exe.lower() for exe in exes)})


_TOML = re.compile(
    r"""^[ \t]*(?:(\[[^\]\n]+\]+)|([\w-]+)[ \t]*=[ \t]*("""
    r"""\[(?:"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[^\]"'])*\]|"(?:[^"\\\n]|\\.)*"|'[^'\n]*'|[^#\n]+))""", re.M
)


def _toml_value(text: str):
    text = text.strip()
    if text[0] == "[":
        return [_toml_value(item) for item in re.findall(r"""\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'""", text)]
    if text[0] == "'":
        return text[1:-1]
    if text in ("true", "false") or text[0] == '"' or re.fullmatch(r"-?\d+(\.\d+)?", text):
        try:
            return json.loads(text)
        except ValueError:
            pass
    return text


def _toml_profiles(text: str) -> list[dict]:
    """The [[profile]] tables of MAKO and LSFG-VK. Decky's Python has no tomllib of its own."""
    profiles, table = [], {}
    for header, key, value in _TOML.findall(text):
        if header == "[[profile]]":
            profiles.append(table := {})
        elif header:
            if profiles and header.startswith("[profile."):
                profiles[-1][header.strip("[]").split(".")[1]] = {}
            table = {}  # not a setting of the profile itself
        else:
            table[key] = _toml_value(value)
    return profiles


def _tool_profile(path: Path, name: str, fallback: str, game: Game, exes: set[str]) -> dict:
    """The MAKO / LSFG-VK profile this game runs with: the one named at launch, the one that lists the game, or the fallback."""
    profiles = _toml_profiles(_read(path))
    wanted = {game.appid, *(exe.lower() for exe in exes)}

    def lists_game(profile: dict) -> bool:
        names = profile.get("active_in", [])
        names = names if isinstance(names, list) else [names]
        return any(re.split(r"[\\/]", str(value).lower())[-1] in wanted for value in names)

    if name:
        return next((item for item in profiles if item.get("name") == name), {})
    return next(filter(lists_game, profiles), {}) or next((item for item in profiles if fallback and item.get("name") == fallback), {})


# MAKO's own settings that decide about trails, and what it does if they are not in the profile.
_MAKO = {"mako_fg_mode": "balanced", "fg_camera_input": "off", "fg_motion_boost": "off", "hdr_quality": "performance"}


def _tool_settings(profile: dict, model: str = "") -> dict:
    """What decides about ghosting. ``multiplier`` 0: not fixed, so the number of real frames is unknown.
    ``model``: the default model of the tool. Each model has its own switch for less work and more ghosting."""

    def number(key: str, default: float) -> float:
        value = profile.get(key, default)
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else default

    if not profile or "handheld" in profile or "docked" in profile:  # which of those is in use depends on the charger
        return {}
    multiplier = int(number("multiplier", 2))
    if multiplier < 2 or profile.get("frame_generation_enabled") is False or profile.get("frame_generation_provisioned") is False:
        return {"frame_gen": False}  # MAKO can be used for scaling alone
    varies = profile.get("adaptive") is True or number("partitioned_real_fps", 0) or number("frame_generation_refresh_threshold", 0)
    own = {key: str(profile.get(key, default)) for key, default in _MAKO.items()} if model else {}
    model = profile.get("frame_generation_model") or profile.get("model") or model
    if model == "lossless-scaling":  # MAKO's name for all of them
        model = str(profile.get("lsfg_model", "lsfg-3.1"))
    if model == "mako-fg":
        light = profile.get("mako_fg_mode") in ("performance", "extra-performance")
    else:
        light = profile.get("performance_mode") is True and not model.startswith("lsfg-4")  # it has no lighter version
    return {
        "multiplier": 0 if varies else multiplier, "flow_scale": round(number("flow_scale", 0), 2),
        "light": light or profile.get("ultra_performance") is True, "ultra": profile.get("ultra_performance") is True, "model": model,
        **own,
    }


def mako_live(home: Path, appid: str, proc: Path = Path("/proc")) -> dict | None:
    """What MAKO is doing in the running game right now. It says so in a file of its own, one for each window of the game.

    That is more than its settings tell: which profile is in use, what was changed while playing, and whether it works at all.
    """
    ids = {appid, str(int(appid) << 32 | 0x2000000)}  # the second one is how Steam names a game that is not from Steam
    newest, found = -1, None
    for path in home.glob(".config/mako-render/runtime-state/*-frame-generation-*.json"):
        try:
            state = json.loads(_read(path))
            environment = (proc / str(int(state["pid"])) / "environ").read_bytes().decode("utf-8", "replace").split("\0")
            profile, active, time = dict(state["applied"]), state["frame_generation_active"] is True, int(state["updated_unix_ms"])
            asked = dict(state["requested"]).get("frame_generation_enabled") is True
        except (OSError, ValueError, KeyError, TypeError):
            continue  # an older MAKO, or a game that just closed
        mine = {value for name, _, value in (item.partition("=") for item in environment) if name in ("SteamAppId", "SteamGameId")}
        if state.get("schema_version") != 5 or not mine & ids or time <= newest:
            continue
        # Whether it pauses at this refresh rate is known here: it is active, or not.
        settings = _tool_settings({**profile, "frame_generation_refresh_threshold": 0}, "mako-fg") if active else {"frame_gen": False}
        if not active and asked and state.get("phase") == "failed":
            settings["problem"] = str(state.get("error") or state.get("reason") or "no reason given")[:160]
        for key in _MAKO.keys() - profile.keys():
            settings.pop(key, None)  # not told here, so what the profile says stays true
        if settings.get("model") == "mako-fg" and not settings["ultra"]:
            settings.pop("light")  # its mode is one of those
        newest, found = time, {"frame_gen": active, **settings}
    return found


def anr_folders(scan: Scan) -> list[Path]:
    """Where Apex Neural Rendering writes its logs: next to its settings, or inside OptiScaler."""
    alone = [path.parent for path in scan.swaps if path.name.lower() == "anr.ini" and path.parent.name.lower() == "anr"]
    hosts = [folder for path in scan.optiscaler for folder in (path.parent, path.parent / "OptiScaler")]
    inside = [folder for host in dict.fromkeys(hosts) for folder in host.glob("custom/Apex Neural Rendering*")]
    return alone + [place for folder in inside for place in (folder, folder / "dlssg")]


_ANR_NEWS = re.compile(
    rb"^\[(\d\d):(\d\d):(\d\d)\b[^\n]*?(?:\] pacing: (\d+) real frames in [^\n]*?evaluates ours (\d+) NVIDIA's (\d+)|(frame generation feature released))", re.M
)


def anr_live(folders: list[Path]) -> int:
    """Shown frames per real one, from ANR's own log. 1: it generates none right now. 0: it tells nothing.

    While it generates frames, it writes a line every 10 seconds with the number of real frames and of its own.
    """
    newest, log = 0.0, None
    for folder in folders:
        for path in (*folder.glob("nr_fg-*.log"), *folder.glob("anr-*.log")):
            try:
                changed = path.stat().st_mtime
            except OSError:
                continue
            if changed > newest:
                newest, log = changed, path
    if not log:
        return 0
    if time.time() - newest > _ANR_SILENT:
        return 1
    try:
        with log.open("rb") as file:
            file.seek(max(0, log.stat().st_size - 200_000))
            text = file.read()
    except OSError:
        return 0
    news = list(_ANR_NEWS.finditer(text))
    if not news or news[-1][7]:
        return 1
    hours, minutes, seconds, real, ours, theirs = map(int, news[-1].groups()[:6])
    last = re.findall(rb"^\[(\d\d):(\d\d):(\d\d)\b", text, re.M)[-1]  # its upscaler may go on writing into the same file
    age = (sum(int(part) * unit for part, unit in zip(last, (3600, 60, 1))) - hours * 3600 - minutes * 60 - seconds) % 86400
    return 1 if age > _ANR_SILENT or not real else max(1, round(1 + (ours + theirs) / real))


def helixsr_folders(scan: Scan) -> list[Path]:
    """Where HelixSR's frame generation writes its log: next to its DLL, inside HelixSR Scaler or beside the game's program."""
    hosts = dict.fromkeys(folder for path in scan.optiscaler for folder in (path.parent, path.parent / "OptiScaler"))
    inside = [folder / "dlssg" for host in hosts for folder in sorted(host.glob("custom/HelixSR*"))]
    homes = dict.fromkeys(folder for path in scan.swaps if path.name.lower().startswith("helixsr") for folder in (path.parent, path.parent.parent))
    return inside + [place for home in homes for place in (home / "helixsr-fg", home)]


_HELIXSR_NEWS = re.compile(rb"^\[[\d:.]+\] (?:fg: HelixSR FG frame \d+: generated frame \d+ of (\d+) |(menu: real frames shown)|menu closed)", re.M)


def helixsr_live(folders: list[Path]) -> int:
    """Shown frames per real one, from HelixSR's own log. 1: it generates none right now. 0: it tells nothing.

    It writes a line for the first three real frames and then for every 600th, for each of its frames: "generated frame 1 of 3".
    """
    newest, text = 0.0, b""
    for folder in folders:
        try:
            with (folder / "helixsr_fg.log").open("rb") as file:
                info = os.stat(file.fileno())
                if info.st_mtime > newest:
                    file.seek(max(0, info.st_size - 200_000))
                    newest, text = info.st_mtime, file.read()
        except OSError:
            continue
    if not newest:
        return 0
    shown, paused = 0, False
    for news in _HELIXSR_NEWS.finditer(text):
        shown, paused = int(news[1] or shown), bool(news[2])  # its frames can be switched off while its menu is open
    return 1 if paused or time.time() - newest > _HELIXSR_SILENT else 1 + shown


def _helixsr(scan: Scan, generates: bool) -> dict:
    """What makes HelixSR leave trails, by its own release notes. Its settings are only read.

    ``reuse``: part of its network runs only every second or fourth frame. ``helix_fg``: its frame generation is in use,
    "new" from 3.4.1 on, which has less ghosting next to things that stay still on screen. Only the DLL tells that for
    sure, because an update can leave the old settings file behind.
    """
    hosts = list(dict.fromkeys(path.parent for path in (*scan.optiscaler, *scan.swaps)))
    main = [_ini(path).get("helixsr.deepreuse", "") for path in scan.optiscaler if path.name.lower() == "optiscaler.ini"]
    own = [
        value for host in hosts for pattern in ("helixsr.ini", "HelixSR/helixsr.ini", "OptiScaler/custom/*/*/*.ini", "custom/*/*/*.ini")
        for path in sorted(host.glob(pattern)) for key, value in _ini(path).items() if key.endswith(".deepreuse")
    ]
    found = {"reuse": next((value for value in main + own if re.fullmatch(r"1:[24]", value)), "")}
    if not generates:
        return found
    new = False
    for folder in helixsr_folders(scan):
        try:
            new |= b"SceneChange" in (folder / "nvngx_dlssg.dll").read_bytes()
        except OSError:
            continue
    return {**found, "helix_fg": "new" if new else "old"}


def _named(pattern: str, text: str) -> str:
    """The value of a shell variable, or an empty string."""
    found = re.search(rf"(?<!\w){pattern}=(?:'([^']*)'|\"([^\"$]*)\"|([^\s'\"$]+))", text)
    return next(filter(None, found.groups()), "") if found else ""


def _ini(path: Path) -> dict[str, str]:
    """The settings of a tool: "section.key" in lower case, and the value."""
    found, section = {}, ""
    for header, key, value in re.findall(r"^[ \t]*(?:\[([^\]\n]+)\]|(\w+)[ \t]*=([^;\r\n]*))", _read(path), re.M):
        if header:
            section = header.lower() + "."
        else:
            found[section + key.lower()] = value.strip()
    return found


def _optiscaler(files: list[Path]) -> tuple[str, dict]:
    """Where OptiScaler takes the frames for its frame generation from (or an empty string), and what it works with."""
    setups = [_ini(path) for path in files if path.name.lower() == "optiscaler.ini"]

    def source(setup: dict) -> str:
        value = setup.get("framegen.fginput", "auto").lower()
        return "" if value in ("", "auto", "nofg") or setup.get("framegen.enabled", "").lower() == "false" else value

    setup = next(filter(source, setups), setups[0] if setups else {})
    output = setup.get("framegen.fgoutput", "").lower()
    replaced = source(setup) == "nvngxfg" or bool(source(setup)) and output == "dlssg"  # the replacement does nothing otherwise
    keys = [f"upscalers.{api}upscaler" for api in ("dx12", "dx11", "vulkan")] + ["framegen.fgnvngxreplacement"] * replaced
    names = [value for key in keys if (value := setup.get(key, "")).lower() not in ("", "auto", "none")]
    names = [_BACKENDS.get(re.sub(r"_(12|vk)$", "", name.lower()), name[:40]) for name in names]
    settings = {"uses": " + ".join(dict.fromkeys(names))}
    if source(setup):
        settings["fg_output"] = output
    if replaced and setup.get("framegen.fgnvngxreplacement", "").lower().startswith("helixsr"):
        settings["helix_fg"] = "old"  # until its DLL tells more
    if source(setup) == "upscaler":
        settings["hudfix"] = setup.get("optifg.hudfix", "").lower() == "true"
    return source(setup), settings


def _vulkan_layers(home: Path, options: str):
    """Frame generators and upscalers nobody told AutoOpt about: Vulkan layers in the home folder that say what they are."""
    for path in sorted(home.glob(".local/share/vulkan/*plicit_layer.d/*.json")):
        try:
            layer = json.loads(_read(path))["layer"]
            name, about = str(layer["name"]), str(layer.get("description", ""))
            switch = dict(layer.get("enable_environment") or {})
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        text = f"{name} {about}"
        frames = bool(re.search(r"frame.?gen|interpolat", text, re.I))
        if re.search(r"mako|lsfg", f"{path.name} {text}", re.I) or not (frames or re.search(r"upscal|spatial.?scal", text, re.I)):
            continue
        # A layer that is always loaded says nothing about this game, so only the launch options count.
        active = any(_named(re.escape(key), options) == str(value) for key, value in switch.items())
        active |= name in re.split("[:,]", _named("VK_(?:INSTANCE_LAYERS|LOADER_LAYERS_ENABLE)", options))
        yield name, (about or name)[:40], path.name, active, frames


def _add_swaps(add, scan: Scan, options: str, game: Game) -> None:
    """Tools that take the place of the game's DLSS or FSR. They get their input from it, so it has to stay on."""
    files = {path.name.lower(): path for path in scan.swaps}

    def named(*parts: str) -> bool:
        return any(name.startswith(parts) for name in files)

    def loaded(dll: str) -> bool:  # Wine prefers its own version unless told otherwise
        return game.shortcut or bool(re.search(rf"WINEDLLOVERRIDES=.*(?<!\w){dll}\b", options))

    found = "files in game folder"
    anr = files.get("anr.ini")
    if anr and anr.parent.name.lower() == "anr" and (anr.parent.parent / "_nvngx.dll").exists():
        on = {task: _ini(anr).get(task, "1") != "0" for task in ("sr", "rr", "fg")}
        add("anr", "Apex Neural Rendering", [(True, found)], loaded("_nvngx") and any(on.values()), on["fg"], on["sr"] or on["rr"],
            "dlssg" if on["fg"] else "", {"swaps": on["sr"] or on["rr"]})
    elif named("dlss-enabler"):
        add("dlss-enabler", "DLSS Enabler", [(True, found)], True, True, True, "dlssg", {"swaps": True})
    elif named("dlssg_to_fsr3"):
        add("dlssg-to-fsr3", "DLSS to FSR 3 frame generation", [(True, found)], True, True, False, "dlssg")
    elif named("helixsr"):
        frames = any(folder.name == "helixsr-fg" and folder.is_dir() for folder in helixsr_folders(scan))
        add("helixsr", "HelixSR", [(True, found)], True, frames, True, "dlssg" if frames else "", {"swaps": True, **_helixsr(scan, frames)})
    elif named("nvngx.dll", "_nvngx.dll"):
        add("nvngx", "DLSS replacement", [(True, found)], True, False, True, settings={"swaps": True})
    if named("amdxcffx64"):
        add("fsr4", "FSR 4 files", [(True, found)], loaded("amdxc64"), False, True, settings={"swaps": True})


def detect_stack(home: Path, decky_home: Path, root: Path, game: Game, scan: Scan) -> list[dict]:
    """Which upscalers / frame generators are present, and which are wired to this game."""
    options = game.options if game.shortcut else launch_options(root, game.appid)
    plugins = _decky_plugins(decky_home)
    stack = []

    def add(ident, name, evidence, active, frame_gen, upscaler, fg_input="", settings=None):
        evidence = [text for found, text in evidence if found]
        if evidence:
            stack.append(
                {
                    "id": ident, "name": name, "active": bool(active), "evidence": evidence,
                    "frame_gen": bool(frame_gen), "upscaler": bool(upscaler), "fg_input": fg_input, **(settings or {}),
                }
            )

    mako_config = home / ".config/mako-render/conf.toml"
    mako_launch = bool(re.search(r"\bmako-(run|launch)\b|\bMAKO_\w+=", options))
    mako_profile = _profile_matches(mako_config, game, scan.exes)
    add(
        "mako", "MAKO",
        [
            ((home / ".local/bin/mako-run").exists(), "~/.local/bin/mako-run"),
            (mako_config.exists(), "~/.config/mako-render/conf.toml"),
            (mako_launch, "launch options"),
            (mako_profile, "MAKO profile for this game"),
        ],
        mako_launch or mako_profile, True, True,
        settings=_tool_settings(_tool_profile(
            mako_config, _named("MAKO_PROFILE", options),
            _named("MAKO_PROFILE_FALLBACK", _read(home / ".local/bin/mako-run")) if mako_launch else "", game, scan.exes,
        ), "mako-fg"),
    )

    source, uses = _optiscaler(scan.optiscaler)
    fgmod_launch = "fgmod" in options.lower()
    helixsr = any(key.startswith("helixsr.") for path in scan.optiscaler if path.suffix.lower() == ".ini" for key in _ini(path))
    add(
        "optiscaler", "HelixSR Scaler (OptiScaler)" if helixsr else "OptiScaler",
        [
            (scan.optiscaler, "OptiScaler files in game folder"),
            ((home / "fgmod/fgmod").exists(), "~/fgmod/fgmod"),
            (fgmod_launch, "launch options"),
        ],
        scan.optiscaler or fgmod_launch, source, True, source, {**uses, "swaps": True, **(_helixsr(scan, "helix_fg" in uses) if helixsr else {})},
    )
    if not scan.optiscaler:  # it brings the files of the others along
        _add_swaps(add, scan, options, game)

    lsfg_launch = bool(re.search(r"(^|[\s/~.])lsfg\b|\bLSFG\w*=", options))
    lsfg_config = home / ".config/lsfg-vk/conf.toml"
    lsfg_profile = _profile_matches(lsfg_config, game, scan.exes)
    add(
        "lsfg", "LSFG-VK",
        [
            ((home / "lsfg").exists(), "~/lsfg"),
            ((home / ".lsfg").exists(), "~/.lsfg"),
            (lsfg_config.exists(), "~/.config/lsfg-vk/conf.toml"),
            (lsfg_launch, "launch options"),
            (lsfg_profile, "LSFG-VK profile for this game"),
        ],
        lsfg_launch or lsfg_profile, True, False,
        settings=_tool_settings(_tool_profile(lsfg_config, _named("LSFGVK_PROFILE", options), "", game, scan.exes)),
    )

    multi = any(re.search(r"multi\s*frame\s*gen", name, re.I) for name in plugins)
    add("multiframegen", "MultiFrameGen", [(multi, "Decky plugin installed")],
        multi and (mako_launch or lsfg_launch or bool(scan.optiscaler)), True, True)

    for name, about, file, active, frames in _vulkan_layers(home, options):
        add(f"layer-{name}", about, [(True, file)], active, frames, not frames)

    # Proton can give a game a newer version of the upscaler it has. That is still the game's own upscaler.
    for kind, value in re.findall(r"(?<!\w)(?:PROTON_)?(FSR\d|DLSS|XESS)_UPGRADE=[\"']?([\w.]*)", options):
        kind = {"DLSS": "Newer DLSS", "XESS": "Newer XeSS"}.get(kind, kind.replace("FSR", "FSR "))
        if value not in ("", "0") and not any(item["name"] == f"{kind} (Proton)" for item in stack):
            add(f"proton-{kind}", f"{kind} (Proton)", [(True, "launch options")], True, False, True, settings={"swaps": True, "builtin": True})
    return stack
