"""The gamescope client against a small fake compositor, and the before/after verdict."""
import asyncio
import os
import struct

import pytest

from autoopt import fps

APP = "1234"


class Compositor:
    """Speaks just enough Wayland: registry, sync, bind and one stats event per request."""

    def __init__(self, folder, frames=(), version=7, interface=b"gamescope_control", name="gamescope-0"):
        self.path, self.frames, self.version, self.interface = folder / name, list(frames), version, interface
        self.asked, self.bound, self.screen, self.targets = [], None, None, []

    async def __aenter__(self):
        self.server = await asyncio.start_unix_server(self.serve, self.path)
        return self

    async def __aexit__(self, *_):
        self.server.close()

    async def serve(self, reader, writer):
        def event(target, opcode, body=b""):
            writer.write(struct.pack("=II", target, (8 + len(body)) << 16 | opcode) + body)

        def announce(name, interface, version):
            text = interface + b"\0"
            event(2, 0, struct.pack("=II", name, len(text)) + text + b"\0" * (-len(text) % 4) + struct.pack("=I", version))

        try:
            while True:
                target, size = struct.unpack("=II", await reader.readexactly(8))
                body = await reader.readexactly((size >> 16) - 8)
                if (target, size & 0xFFFF) == (1, 1):
                    announce(1, b"wl_compositor", 5)
                    announce(9, self.interface, self.version)
                elif (target, size & 0xFFFF) == (1, 0):
                    event(3, 0, struct.pack("=I", 0))
                elif target == 2:
                    self.bound = body
                    event(4, 0, struct.pack("=III", 7, 1, 0))  # feature_support
                    if self.screen:
                        flags, rates = self.screen
                        text = struct.pack("=I", 6) + b"eDP-1\0\0\0"
                        event(4, 1, text * 3 + struct.pack(f"=II{len(rates)}I", flags, 4 * len(rates), *rates))
                elif (target, size & 0xFFFF) == (4, 1):
                    self.targets.append(struct.unpack("=II", body))
                elif (target, size & 0xFFFF) == (4, 6):
                    self.asked.append(struct.unpack("=I", body)[0])
                    if not self.frames:
                        writer.close()
                        return
                    nanoseconds = int(self.frames.pop(0) * 1e6)
                    event(4, 3, struct.pack("=III", self.asked[-1], nanoseconds & 0xFFFFFFFF, nanoseconds >> 32))
        except (EOFError, ConnectionError):
            pass


@pytest.fixture(autouse=True)
def no_warmup(monkeypatch):
    monkeypatch.setattr(fps, "WARMUP_SECONDS", 0)


@pytest.fixture
def runtime(tmp_path):  # socket paths are limited to 108 bytes
    link = f"/tmp/aofps{os.getpid()}"
    os.symlink(tmp_path, link)
    yield type(tmp_path)(link)
    os.unlink(link)


def play(runtime, *, limit=1e9, **options):
    meter = fps.Meter()

    async def go():
        async with Compositor(runtime, **options) as server:
            await fps.measure(APP, meter, limit, runtime)
            return server

    return meter, asyncio.run(go())


def test_reads_frame_times_and_skips_loading_gaps(runtime):
    meter, server = play(runtime, frames=[20, 20, 5000, 20, 10])
    assert meter.frames == 4 and meter.seconds == pytest.approx(0.07)
    assert set(server.asked) == {int(APP)}
    # name 9, "gamescope_control" with its length and padding, version 6 and our object id
    assert server.bound == struct.pack("=II", 9, 18) + b"gamescope_control\0\0\0" + struct.pack("=II", 6, 4)


def test_warmup_is_not_counted(runtime, monkeypatch):
    monkeypatch.setattr(fps, "WARMUP_SECONDS", 60)
    with pytest.raises(fps.Unavailable, match="stopped"):
        play(runtime, frames=[20] * 5)


def test_stops_at_the_limit(runtime):
    meter, _ = play(runtime, frames=[100] * 50, limit=1)
    assert 10 <= meter.frames <= 11


@pytest.mark.parametrize("options, message", [
    ({"version": 5}, "Update SteamOS"),
    ({"interface": b"something_else"}, "Game Mode"),
    ({"name": "wayland-0"}, "Game Mode"),
])
def test_says_why_fps_cannot_be_measured(runtime, options, message):
    with pytest.raises(fps.Unavailable, match=message):
        play(runtime, frames=[20], **options)


def test_other_sockets_are_skipped(runtime):
    async def go():
        meter = fps.Meter()
        async with Compositor(runtime, interface=b"x", name="gamescope-0-ei"), Compositor(runtime, [20] * 3, name="gamescope-1"):
            (runtime / "gamescope-0.lock").touch()
            await fps.measure(APP, meter, 1e9, runtime)
        return meter

    assert asyncio.run(go()).frames == 3


# ---------------------------------------------------------------- statistics


def meter(*parts, seconds=300):
    """parts: (frame time in ms, share of all frames)"""
    result = fps.Meter()
    count = seconds * 1000 / sum(ms * share for ms, share in parts)
    for ms, share in parts:
        for _ in range(round(count * share)):
            result.add(ms)
    return result


def verdict(before, after, generated=False):
    return fps.report({"before": before.saved(), "after": after.saved()}, generated)


def test_average_and_low():
    # 60 Hz: 98 of 100 frames on time, 2 late. The slowest 1 % are all late ones.
    result = meter((1000 / 60, 0.98), (1000 / 30, 0.02))
    assert result.average == pytest.approx(58.8, abs=0.1) and result.low == pytest.approx(30, rel=0.02)
    # half a percent late: the low is in between, not stuck on either step
    assert 35 < meter((1000 / 60, 0.995), (1000 / 30, 0.005)).low < 45


def test_sessions_add_up_after_saving():
    whole, first = meter((20, 0.5), (30, 0.5)), fps.Meter(meter((20, 1)).saved())
    first.merge(fps.Meter(meter((30, 1)).saved()))
    assert first.seconds == pytest.approx(600, abs=1) and first.average == pytest.approx(41.7, abs=0.1)
    assert fps.Meter(whole.saved()).low == whole.low


UNEVEN = [(0.7, 0.3), (1.0, 0.4), (1.3, 0.3)]


def game(rate, slow=1.0, **options):
    return meter(*[(1000 / rate * factor * (slow if factor > 1 else 1), share) for factor, share in UNEVEN], **options)


@pytest.mark.parametrize("before, after, expected", [
    (game(40), game(52), "better"),
    (game(52), game(40), "worse"),
    (game(50), game(54), "same"),
    (game(50), game(46), "same"),
    (meter((20, 0.6), (30, 0.4)), meter((14, 0.6), (21, 0.38), (60, 0.02)), "mixed"),
    # Two identical sessions, measured on a real gamescope: only the slowest frames differed.
    (meter((16.6, 0.99), (34, 0.01)), meter((16.6, 0.99), (25.6, 0.01)), "same"),
])
def test_verdict(before, after, expected):
    result = verdict(before, after)
    assert result["verdict"] == expected


def test_uneven_games_are_not_called_limited():
    assert "frame limit" not in verdict(game(40), game(52))["text"]


def test_frame_limits_are_not_credited_silently():
    assert "already held at about 60 FPS" in verdict(meter((16.7, 1)), meter((16.7, 1)))["text"]
    assert "Before was held at about 30 FPS" in verdict(meter((33.3, 1)), game(50))["text"]
    assert "After was held at about 40 FPS" in verdict(game(60), meter((25, 1)))["text"]
    assert "Frame generation" in verdict(game(40), game(80), generated=True)["text"]


def test_no_verdict_without_enough_play():
    assert fps.report({}) is None and fps.report({"before": None}) is None
    short, long = game(40, seconds=30), game(60)
    assert "restore the backup" in verdict(short, long)["text"] and not verdict(short, long)["verdict"]
    assert "few more minutes" in verdict(long, short)["text"] and not verdict(long, short)["verdict"]
    assert fps.report({"after": long.saved()})["before"] is None
