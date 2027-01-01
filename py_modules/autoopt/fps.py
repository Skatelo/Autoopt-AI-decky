"""Measure a game's real frame times through gamescope, SteamOS's own compositor.

gamescope (3.16.15 and later) answers "how long did this app's next shown frame take?" on its
Wayland socket. That needs no root, no launch options and nothing inside the game. The few
messages involved are written out here, so no native library is loaded into Decky.
"""
from __future__ import annotations

import asyncio
import math
import os
import struct
import time
from pathlib import Path

WARMUP_SECONDS = 60  # launchers, logos and shader compilation are not gameplay
MAX_FRAME_MS = 1000  # longer gaps are loading, sleep or the Steam menu
MIN_SECONDS = 120  # less play than this proves nothing
IDLE = 65  # percent: a graphics card less busy than this could draw more
CLEAR = 0.1  # a smaller change of the average can come from playing a different place
REAL_FPS = 45  # MAKO advises extra smoothing below it. Within judge's tolerance, 40 pass: Intel's minimum for frame generation
CLEAN_FPS = 60  # the goal if the player still sees warped edges. Intel recommends it for frame generation
MAX_SECONDS = 1800  # per phase; more would not change the result

_DISPLAY, _REGISTRY, _SYNC, _CONTROL = 1, 2, 3, 4
_INTERFACE = b"gamescope_control"
_VERSION = 6
_REQUEST_STATS, _EVENT_STATS, _EVENT_DISPLAY = 6, 3, 1


class Unavailable(Exception):
    """FPS cannot be measured here. The message is shown to the user."""


# ---------------------------------------------------------------- gamescope


def _message(target: int, opcode: int, body: bytes = b"") -> bytes:
    return struct.pack("=II", target, (len(body) + 8) << 16 | opcode) + body


def _string(value: bytes) -> bytes:
    value += b"\0"
    return struct.pack("=I", len(value)) + value + b"\0" * (-len(value) % 4)


async def _read(reader: asyncio.StreamReader) -> tuple[int, int, bytes]:
    target, size = struct.unpack("=II", await reader.readexactly(8))
    if size >> 16 < 8:
        raise ConnectionError("bad message")
    return target, size & 0xFFFF, await reader.readexactly((size >> 16) - 8)


async def _bind(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> int:
    """Bind gamescope_control. Returns the version gamescope offers, 0 if it has none."""
    writer.write(_message(_DISPLAY, 1, struct.pack("=I", _REGISTRY)) + _message(_DISPLAY, 0, struct.pack("=I", _SYNC)))
    offered = 0
    while True:
        target, opcode, body = await _read(reader)
        if target == _REGISTRY and opcode == 0:
            name, length = struct.unpack_from("=II", body)
            if body[8 : 8 + length - 1] == _INTERFACE:
                offered = struct.unpack_from("=I", body, len(body) - 4)[0]
                if offered >= _VERSION:
                    bind = struct.pack("=I", name) + _string(_INTERFACE) + struct.pack("=II", _VERSION, _CONTROL)
                    writer.write(_message(_REGISTRY, 0, bind))
        elif target == _SYNC:
            return offered


async def _connect(runtime: Path) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    offered = 0
    for path in sorted(runtime.glob("gamescope-*")):
        if not path.is_socket():
            continue
        try:
            reader, writer = await asyncio.open_unix_connection(path)
        except OSError:
            continue
        version = 0
        try:
            version = await asyncio.wait_for(_bind(reader, writer), 3)
        except (OSError, EOFError, asyncio.TimeoutError, struct.error):
            pass
        finally:
            if version < _VERSION:
                writer.close()
        if version >= _VERSION:
            return reader, writer
        offered = max(offered, version)
    if offered:
        raise Unavailable("This SteamOS version cannot report FPS yet. Update SteamOS to measure it.")
    raise Unavailable("FPS can only be measured in Game Mode")


async def connect(runtime: Path | None = None) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await _connect(runtime or Path(f"/run/user/{os.getuid()}"))


def control(opcode: int, *values: int) -> bytes:
    """A request to gamescope_control. All its numbers are 32 bits wide."""
    return _message(_CONTROL, opcode, struct.pack(f"={len(values)}I", *values))


def request_stats(appid: str) -> bytes:
    return control(_REQUEST_STATS, int(appid) & 0xFFFFFFFF)


def _display(body: bytes) -> tuple[int, list[int]]:
    """Flags of the screen, and the refresh rates gamescope may switch between. None: it has a fixed one."""
    offset = 0
    for _ in range(3):  # connector, maker, model
        offset += 4 + (struct.unpack_from("=I", body, offset)[0] + 3 & ~3)
    flags, size = struct.unpack_from("=II", body, offset)
    return flags, list(struct.unpack_from(f"={size // 4}I", body, offset + 8))


async def read_event(reader: asyncio.StreamReader) -> float | tuple[int, list[int]] | None:
    """How long the last frame stayed on the screen in ms, or what screen this is. None: something else."""
    target, opcode, body = await _read(reader)
    if target == _DISPLAY and opcode == 0:
        raise ConnectionError("gamescope refused the request")
    if target != _CONTROL or opcode not in (_EVENT_STATS, _EVENT_DISPLAY):
        return None
    if opcode == _EVENT_DISPLAY:
        return _display(body)
    _, low, high = struct.unpack("=III", body)
    return (high << 32 | low) / 1e6


async def measure(appid: str, meter: Meter, limit: float = MAX_SECONDS, runtime: Path | None = None, warmup: bool = True) -> None:
    """Fill ``meter`` until it holds ``limit`` seconds. Cancel it when the game closes."""
    reader, writer = await connect(runtime)
    ask = request_stats(appid)
    begin = None
    try:
        writer.write(ask)
        while meter.seconds < limit:
            frame = await read_event(reader)
            if not isinstance(frame, float):
                continue
            writer.write(ask)
            begin = begin or time.monotonic()
            if not warmup or time.monotonic() - begin >= WARMUP_SECONDS:
                meter.add(frame)
    except (OSError, EOFError, struct.error) as error:  # gamescope restarted: keep what was measured
        if not meter.frames:
            raise Unavailable("SteamOS stopped reporting FPS") from error
    finally:
        writer.close()


# ---------------------------------------------------------------- statistics


class Meter:
    """Frame times as a histogram with 2 % wide bins, so sessions can be added up."""

    def __init__(self, saved: dict | None = None):
        saved = saved or {}
        self.frames = int(saved.get("frames", 0))
        self.seconds = float(saved.get("seconds", 0))
        self.bins = {int(key): int(count) for key, count in saved.get("bins", {}).items()}
        self.busy = list(saved.get("busy", (0, 0)))  # graphics card load: sum of all samples, number of samples

    def add(self, ms: float) -> None:
        if 0 < ms <= MAX_FRAME_MS:
            self.frames += 1
            self.seconds += ms / 1000
            key = round(math.log(ms) * 50)
            self.bins[key] = self.bins.get(key, 0) + 1

    def merge(self, other: Meter) -> None:
        self.frames += other.frames
        self.seconds += other.seconds
        for key, count in other.bins.items():
            self.bins[key] = self.bins.get(key, 0) + count
        self.busy = [mine + theirs for mine, theirs in zip(self.busy, other.busy)]

    def add_load(self, percent: int | None) -> None:
        if percent is not None and self.frames:  # not during the warm-up
            self.busy = [self.busy[0] + percent, self.busy[1] + 1]

    def saved(self) -> dict:
        return {
            "frames": self.frames, "seconds": round(self.seconds, 2), "bins": {str(k): v for k, v in self.bins.items()},
            **({"busy": self.busy} if self.busy[1] else {}),
        }

    def real(self, multiplier: int) -> Meter:
        """The same play without generated frames: at 2x, every other frame was drawn by the game."""
        if multiplier < 2:
            return self
        shift = round(math.log(multiplier) * 50)
        bins = {key + shift: -(-count // multiplier) for key, count in self.bins.items()}
        return Meter({"frames": self.frames // multiplier, "seconds": self.seconds, "bins": bins, "busy": self.busy})

    @property
    def load(self) -> int | None:
        return round(self.busy[0] / self.busy[1]) if self.busy[1] else None

    def __str__(self) -> str:
        load = "" if self.load is None else f", graphics card {self.load}% busy"
        return f"{self.average:.0f} FPS average, {self.low:.0f} FPS in the slowest 1%{load}"

    @property
    def middle(self) -> int:
        """The bin of the median frame."""
        seen = 0
        for key in sorted(self.bins):
            seen += self.bins[key]
            if seen * 2 >= self.frames:
                return key
        return 0

    @property
    def average(self) -> float:
        return self.frames / self.seconds if self.seconds else 0.0

    @property
    def low(self) -> float:
        """1 % low: the frame rate of the slowest 1 % of frames.

        An average, because frame times snap to screen refreshes: the 99th percentile alone would
        jump between 60, 30 and 20.
        """
        wanted = left = max(1, self.frames // 100)
        total = 0.0
        for key in sorted(self.bins, reverse=True):
            count = min(left, self.bins[key])
            total += count * math.exp(key / 50)
            left -= count
            if not left:
                break
        return 1000 * wanted / total if total else 0.0

    @property
    def held(self) -> bool:
        """Nearly every frame took equally long: a frame limit or the screen, not the hardware."""
        near = sum(count for key, count in self.bins.items() if abs(key - self.middle) <= 3)
        return bool(self.frames) and near >= 0.8 * self.frames


def goal(hardware: dict, multiplier: int = 1, real: int = REAL_FPS) -> tuple[int, int]:
    """The balanced range of the average FPS. Below it the graphics are too heavy, far above it they are needlessly plain."""
    screen = hardware.get("refresh_hz") or 60
    if multiplier > 1:  # real frames; the screen has to have room for the generated ones too
        wanted = min(real, screen // multiplier)
        return wanted, wanted
    wanted = min(60, screen)
    return wanted, wanted if hardware.get("model", "").startswith("deck") else (wanted + screen) // 2


def judge(meter: Meter, wanted: int, top: int) -> str:
    """What a play test says about the settings.

    "slow": too heavy for the graphics card, "cpu": too heavy for the processor, "capped": held down by a frame limit,
    "fast": room for better graphics, "good": keep them, "": not enough play for a conclusion.
    """
    if meter.seconds < MIN_SECONDS:
        return ""
    load = meter.load
    if meter.average >= max(top, 1.25 * wanted):
        return "fast"  # even if the graphics card is busy: it draws more frames than needed
    if meter.average >= 0.9 * top:
        return "fast" if meter.held and load is not None and load <= IDLE else "good"
    if meter.held and (load is None or load < 90):
        return "capped"
    if meter.average >= 0.9 * wanted:
        return "good"
    return "cpu" if load is not None and load <= IDLE else "slow"


def _public(meter: Meter) -> dict:
    return {"average": round(meter.average), "low": round(meter.low), "minutes": round(meter.seconds / 60, 1)}


def report(saved: dict, generated: bool = False) -> dict | None:
    """What the UI shows: both sides, and a verdict only when both were measured long enough."""
    before, after = Meter(saved.get("before")), Meter(saved.get("after"))
    if not before.frames and not after.frames:
        return None
    result = {
        "before": _public(before) if before.frames else None,
        "after": _public(after) if after.frames else None,
        "verdict": "",
        "text": "",
    }
    if not after.frames:
        return result
    if before.seconds < MIN_SECONDS:
        result["text"] = (
            "Not enough play before the changes to compare. To compare: restore the backup, "
            "play for 5 minutes, close the game, press Optimize Now and play the same part again."
        )
        return result
    if after.seconds < MIN_SECONDS:
        result["text"] = "Play a few more minutes for a fair comparison."
        return result

    average, low = after.average / before.average - 1, after.low / before.low - 1
    percent = f"{average:+.0%} average, {low:+.0%} in the slowest moments"
    # Only the average decides. The slowest 1 % differs by a third between two identical sessions.
    if average <= -CLEAR:
        verdict, text = "worse", f"Slower: {percent}. Restore the backup if it feels worse."
    elif average < CLEAR:
        verdict, text = "same", f"About the same FPS: {percent}. Differences this small can be chance."
    elif low <= -0.25:
        verdict, text = "mixed", f"Faster but less even: {percent}."
    else:
        verdict, text = "better", f"Better: {percent}."
    slower, name = (before, "Before") if average >= 0 else (after, "After")
    if slower.held:
        limit = round(1000 / math.exp(slower.middle / 50))
        text += (
            f" It was already held at about {limit} FPS, probably by a frame limit."
            if verdict == "same"
            else f" {name} was held at about {limit} FPS, so a frame limit may explain part of this."
        )
    if generated:
        text += " Frame generation is on, and its extra frames are counted."
    result.update(verdict=verdict, text=text)
    return result
