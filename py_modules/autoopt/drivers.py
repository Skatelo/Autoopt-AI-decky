"""Graphics driver changes that need no root: driver options for one game, and the graphics card's clock.

Options go in front of the game's launch options, which only Steam's own UI can write, so the
frontend does the writing and this module works out the text. The AI picks from OPTIONS and
nothing else. Popular tweaks that do nothing are left out on purpose: AMD's OpenGL driver is
threaded by default (radeonsi), and Mesa ignores MESA_SHADER_CACHE_MAX_SIZE with the single-file
cache.

The clock is not a matter of opinion, so it is tested: short blocks with the normal and the high
clock take turns while the game runs.

The driver itself comes with the system, so a SteamOS update can change it. ``versions`` tells which
one is there, and the engine measures again when it is not the same any more.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
from pathlib import Path

from .detector import _read
from .fps import Meter

OPTIONS = {
    "nvidia_keep_shaders": {
        "env": "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP=1",
        "name": "Keep compiled shaders",
        "when": "The NVIDIA driver deletes compiled shaders when its cache is full, and the game stutters again while it rebuilds "
        "them. This stops that. Costs disk space only. Choose it for games with many shaders or known shader stutter.",
    },
    "nvidia_gl_threads": {
        "env": "__GL_THREADED_OPTIMIZATIONS=1",
        "name": "Threaded OpenGL",
        "when": "Moves NVIDIA's OpenGL work to its own processor thread. Choose it only if this game really runs on OpenGL (not "
        "Direct3D or Vulkan) and the processor limits it. It can slow other games down.",
    },
    "amd_ngg_culling": {
        "env": "RADV_PERFTEST=nggc",
        "name": "NGG culling",
        "when": "Skips hidden triangles earlier. Mesa leaves it off on this generation because the gain is unproven. Choose it only "
        "if a source reports higher FPS with it for this game on RDNA 3 or newer.",
    },
}

# The newer model of an upscaler the game already has. It ghosts less and costs more, so it is measured like the clock.
# Proton versions differ in the name they read: Valve's knows FSR4_UPGRADE, GE and CachyOS download the file for PROTON_FSR4_UPGRADE.
UPGRADES = {
    "fsr4": {
        "name": "FSR 4",
        "needs": "FSR 3.1 or newer",
        "menu": "FSR",
        "env": ["PROTON_FSR4_UPGRADE=1", "FSR4_UPGRADE=1"],
        "label": ["FSR_WATERMARK=1"],
    },
    "dlss": {
        "name": "The newest DLSS",
        "needs": "DLSS",
        "menu": "DLSS",
        # The preset alone does nothing for an old DLSS file, so the driver's updater has to bring the new one.
        "env": [
            "PROTON_ENABLE_NGX_UPDATER=1",
            "DXVK_NVAPI_DRS_NGX_DLSS_SR_OVERRIDE=on",
            "DXVK_NVAPI_DRS_NGX_DLSS_SR_OVERRIDE_RENDER_PRESET_SELECTION=render_preset_latest",
        ],
        "label": ["DXVK_NVAPI_SET_NGX_DEBUG_OPTIONS=DLSSIndicator=1024"],
    },
}
# Since September 2026, Valve's Proton uses FSR 4 by itself on these cards (separate RDNA 3 ones), unless it is told not to.
# The list is the one in dlls/amdxc64/main.c of Valve's Wine.
_FSR4_BY_ITSELF = {0x73F0, *range(0x7440, 0x74A0)}
_NO_FSR4 = "FSR4_UPGRADE=0"
# Against coloured speckles: pictures go to the screen uncompressed. MAKO sets the same for OpenGL games.
PLAIN_DISPLAY = "RADV_DEBUG=nodisplaydcc"
UPGRADE_COST = 0.15  # share of the FPS. Published tests of FSR 4 on RDNA 2 and 3 handhelds: 3 to 15 %

_NVIDIA = "NVIDIA driver"
_VULKAN = {  # by kernel driver: the name to show, and the package with the Vulkan driver
    "amdgpu": ("AMD Vulkan driver", "vulkan-radeon"),
    "i915": ("Intel Vulkan driver", "vulkan-intel"),
    "xe": ("Intel Vulkan driver", "vulkan-intel"),
    "nouveau": ("NVIDIA open-source Vulkan driver", "vulkan-nouveau"),
}


def _package(root: Path, name: str) -> str:
    """Version of an installed package. SteamOS keeps the list in its system image, so it always fits the running system."""
    for place in ("usr/lib/holo/pacmandb/local", "var/lib/pacman/local"):
        for path in sorted((root / place).glob(f"{name}-*")):
            if found := re.fullmatch(rf"{name}-([^-]+-[^-]+)", path.name):
                return found.group(1)
    return ""


def versions(root: Path = Path("/"), kernel: str = "") -> dict[str, str]:
    """The graphics drivers in use, by name. Empty if no graphics card is visible (yet)."""
    used = {card.resolve().name for card in (root / "sys/class/drm").glob("card*/device/driver")} & _VULKAN.keys()
    found = {_VULKAN[driver][0]: _package(root, _VULKAN[driver][1]) for driver in sorted(used)}
    if used:
        files = [path for folder in ("lib", "lib64", "lib/x86_64-linux-gnu") for path in (root / "usr" / folder).glob("libgallium-*.so")]
        found["Mesa"] = _package(root, "mesa") or (files[0].stem.partition("-")[2] if files else "")
        # Half of these drivers is in the kernel. Its small updates are frequent and rarely touch it, so only 7.2 of 7.2.5 counts.
        series = re.match(r"\d+\.\d+", kernel or os.uname().release)
        found["Linux kernel"] = series.group() if series else ""
    found[_NVIDIA] = _read(root / "sys/module/nvidia/version")
    return {name: version for name, version in found.items() if version}


def system(root: Path = Path("/")) -> str:
    """For example "SteamOS 3.9.5"."""
    release = dict(re.findall(r'^(NAME|VERSION_ID)="?([^"\n]*)', _read(root / "etc/os-release"), re.M))
    return " ".join(filter(None, (release.get("NAME"), release.get("VERSION_ID"))))


def compare(old: dict[str, str], new: dict[str, str]) -> str:
    """What changed, in words."""
    parts = []
    for name in sorted(old.keys() | new.keys()):
        before, now = old.get(name), new.get(name)
        if not before:
            parts.append(f"{name} {now} added")
        elif not now:
            parts.append(f"{name} {before} removed")
        elif before != now:
            parts.append(f"{name} {before} → {now}")
    return ", ".join(parts)


def available(hardware: dict, sys: Path = Path("/sys")) -> list[str]:
    """The options that can do something with this graphics card and driver."""
    found = ["nvidia_keep_shaders", "nvidia_gl_threads"] if _NVIDIA in hardware.get("drivers", {}) else []
    generations = [_read(path) for path in (sys / "class/drm").glob("card*/device/ip_discovery/die/0/GC/0/major")]
    if any(value.isdigit() and int(value) >= 11 for value in generations):  # on by default before that
        found.append("amd_ngg_culling")
    return found


def upgrades(hardware: dict, sys: Path = Path("/sys")) -> list[str]:
    """The upscaler upgrades this graphics card can run."""
    if _NVIDIA in hardware.get("drivers", {}):
        return ["dlss"] if "RTX" in hardware.get("gpu", "") else []
    if hardware.get("model", "").startswith("deck"):
        return ["fsr4"]
    for major in (sys / "class/drm").glob("card*/device/ip_discovery/die/0/GC/0/major"):
        version = _read(major), _read(major.with_name("minor"))
        if all(part.isdigit() for part in version) and tuple(map(int, version)) >= (10, 3):  # RDNA 2
            return ["fsr4"]
    return []


def without(kind: str, sys: Path = Path("/sys")) -> list[str]:
    """What keeps an upgrade off that Proton would otherwise switch on by itself."""
    cards = {(_read(path / "vendor"), _read(path / "device")) for path in (sys / "class/drm").glob("card*/device")}
    automatic = any(vendor == "0x1002" and re.fullmatch(r"0x[0-9a-f]+", device) and int(device, 16) in _FSR4_BY_ITSELF for vendor, device in cards)
    return [_NO_FSR4] if kind == "fsr4" and automatic else []


def plain_display(hardware: dict, sys: Path = Path("/sys")) -> list[str]:
    """Only AMD's open-source driver (RADV) reads this. Next to an NVIDIA card, games do not run on the AMD graphics."""
    amd = any(card.resolve().name == "amdgpu" for card in (sys / "class/drm").glob("card*/device/driver"))
    return [PLAIN_DISPLAY] if amd and _NVIDIA not in hardware.get("drivers", {}) else []


def upgrade_for(features: set[str], anticheat: bool, stack: list[dict], possible: list[str]) -> str:
    """The upgrade that fits this game, or "". Another tool in the upscaler's place does this job already."""
    if anticheat or any(item["active"] and item.get("swaps") for item in stack):
        return ""
    return next((kind for kind in possible if UPGRADES[kind]["needs"] in features), "")


def choose(plan: dict, allowed: list[str]) -> list[dict]:
    """The AI's choice as the UI shows it. Anything that was not offered is dropped."""
    chosen = {}
    for item in plan.get("driver") or []:
        if item["name"] in allowed:
            option = OPTIONS[item["name"]]
            chosen.setdefault(item["name"], {"env": option["env"], "name": option["name"], "reason": item["reason"]})
    return list(chosen.values())


# ---------------------------------------------------------------- launch options

_COMMAND = "%command%"


def add(current: str, env: list[str]) -> tuple[str, list[str]]:
    """Put options in front. Returns the new text and the options added; the player's own ones are never replaced."""
    if re.search(r"[;&|`\n]|\$\(", current):  # a small script: what comes first may not be the game
        return current, []
    added = [item for item in env if not re.search(rf"(?<!\w){re.escape(item.partition('=')[0])}=", current)]
    if not added:
        return current, []
    rest = current if _COMMAND in current else f"{_COMMAND} {current}".strip()
    return f"{' '.join(added)} {rest}", added


def remove(current: str, added: list[str], bare: bool) -> str:
    """Take exactly the options of ``add`` out again. ``bare``: %command% was not there before."""
    for item in added:
        current = re.sub(rf"(?<!\S){re.escape(item)}(?:\s+|$)", "", current, count=1)
    if bare and current.startswith(_COMMAND):
        current = current[len(_COMMAND):].lstrip()
    return current


# ---------------------------------------------------------------- clock


async def run(tool: str, *arguments: str) -> str | None:
    """The output of one of SteamOS's own tools, run for the user's session. None if it failed."""
    env = {key: value for key, value in os.environ.items() if key != "LD_LIBRARY_PATH"}  # Decky's libraries are not the system's
    runtime = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
    try:
        process = await asyncio.create_subprocess_exec(
            tool, *arguments, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 5)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        return None
    return output.decode("utf-8", "replace") if process.returncode == 0 else None


class Clock:
    """The graphics card's performance level, set through SteamOS's own service, which allows it without root."""

    def __init__(self, tool: str = ""):
        self._tool = tool or shutil.which("steamosctl", path="/usr/bin:/usr/local/bin") or ""

    async def _run(self, *arguments: str) -> str | None:
        return await run(self._tool, *arguments) if self._tool else None

    async def level(self) -> str:
        """"auto", "high", "manual"... or "" if this device cannot tell."""
        found = re.search(r"level:\s*(\w+)", await self._run("get-gpu-performance-level") or "")
        return found.group(1) if found else ""

    async def set(self, level: str) -> bool:
        return await self._run("set-gpu-performance-level", level) is not None and await self.level() == level


# Neighbours are compared, so a change of scene hits both alike. With this order and 7 of 8 pairs needed, no scene that
# comes back at a fixed interval can look like a gain (found by trying all orders).
ORDER = tuple(level for swapped in (0, 0, 1, 0, 0, 1, 1, 1) for level in (("high", "auto") if swapped else ("auto", "high")))
BLOCK_TICKS = 8  # one tick is 5 seconds; the first one of a block is left out while the clock settles
MIN_BLOCK_SECONDS = 15
GAIN = 1.05


class SplitMeter(Meter):
    """A meter that can send frames elsewhere for a while."""

    sink: Meter | None = None

    def add(self, ms: float) -> None:
        if self.sink is None:
            super().add(ms)
        else:
            self.sink.add(ms)

    def add_load(self, percent: int | None) -> None:
        if self.sink is None:
            super().add_load(percent)
        else:
            self.sink.add_load(percent)


class Trial:
    """Does the high clock make this game faster? About 11 minutes of play."""

    def __init__(self, meter: SplitMeter):
        self.meter, self.blocks, self.ticks = meter, [], 0
        meter.sink = Meter()

    @property
    def wanted(self) -> str:
        return ORDER[len(self.blocks)]

    def tick(self) -> bool:
        """Call every 5 seconds. Returns True when a block is complete."""
        self.ticks += 1
        if self.ticks == 1:
            self.meter.sink = Meter()  # forget the frames shown while the clock changed
        if self.ticks < BLOCK_TICKS:
            return False
        self.blocks.append(self.meter.sink)
        self.meter.sink, self.ticks = Meter(), 0
        return True

    @property
    def done(self) -> bool:
        return len(self.blocks) == len(ORDER)

    def total(self, level: str) -> Meter:
        total = Meter()
        for name, block in zip(ORDER, self.blocks):
            if name == level:
                total.merge(block)
        return total

    def result(self) -> bool | None:
        """True: keep the high clock. None: too many pauses to tell."""
        pairs = []
        for index in range(0, len(self.blocks) - 1, 2):
            pair = dict(zip(ORDER[index : index + 2], self.blocks[index : index + 2]))
            if min(block.seconds for block in pair.values()) >= MIN_BLOCK_SECONDS:
                pairs.append(pair["high"].average > pair["auto"].average)
        if len(pairs) < 6:
            return None
        auto, high = self.total("auto"), self.total("high")
        return sum(pairs) >= 0.87 * len(pairs) and high.average >= GAIN * auto.average and high.low >= 0.95 * auto.low
