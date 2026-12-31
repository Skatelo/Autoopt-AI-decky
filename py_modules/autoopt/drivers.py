"""Graphics driver changes that need no root: driver options for one game, and the graphics card's clock.

Options go in front of the game's launch options, which only Steam's own UI can write, so the
frontend does the writing and this module works out the text. The AI picks from OPTIONS and
nothing else. Popular tweaks that do nothing are left out on purpose: AMD's OpenGL driver is
threaded by default (radeonsi), and Mesa ignores MESA_SHADER_CACHE_MAX_SIZE with the single-file
cache.

The clock is not a matter of opinion, so it is tested: short blocks with the normal and the high
clock take turns while the game runs.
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


def available(hardware: dict, sys: Path = Path("/sys")) -> list[str]:
    """The options that can do something on this graphics card."""
    found = ["nvidia_keep_shaders", "nvidia_gl_threads"] if "NVIDIA" in hardware.get("gpu", "") else []
    generations = [_read(path) for path in (sys / "class/drm").glob("card*/device/ip_discovery/die/0/GC/0/major")]
    if any(value.isdigit() and int(value) >= 11 for value in generations):  # on by default before that
        found.append("amd_ngg_culling")
    return found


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


class Clock:
    """The graphics card's performance level, set through SteamOS's own service, which allows it without root."""

    def __init__(self, tool: str = ""):
        self._tool = tool or shutil.which("steamosctl", path="/usr/bin:/usr/local/bin") or ""

    async def _run(self, *arguments: str) -> str | None:
        if not self._tool:
            return None
        env = {key: value for key, value in os.environ.items() if key != "LD_LIBRARY_PATH"}  # Decky's libraries are not the system's
        runtime = env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime}/bus")
        try:
            process = await asyncio.create_subprocess_exec(
                self._tool, *arguments, env=env, stdin=asyncio.subprocess.DEVNULL,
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
