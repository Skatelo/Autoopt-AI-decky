"""Console Smoothness: the screen follows the game, so every frame stays on it equally long. It sets no FPS limit of its own.

A game with 52 FPS on a 90 Hz screen looks uneven, because some frames stay for one refresh and others for two. Limiters
solve that by slowing the game down to 45. Here the screen changes instead: gamescope, SteamOS's compositor, can switch the
refresh rate of a running game and leave its FPS alone ("only_change_refresh_rate"). At 52 Hz, every frame stays for one
refresh. At 40 FPS it picks 80 Hz by itself, so that every frame stays for two.

What counts are the frames that reach the screen. Generated frames are among them, so this works the same with FSR, XeSS,
LSFG-VK, MAKO or OptiScaler, and no number of generated frames has to be known.

Without V-Sync, a game can also finish more frames than the screen shows, and the rest is lost. Motion is steadiest when the
screen runs as fast as the frames come in: slower loses frames, faster shows some twice. gamescope does not tell how many come
in, but one of its threads wakes up for each of them, and Linux counts that.

Steam's Frame Limit uses the same request, and gamescope only knows the last one. So each request also has to say what the
player set there, or the limit would be gone. BOTH keeps the limit as the upper end and follows the game below it.
"""
from __future__ import annotations

import asyncio
import socket
import struct
import time
from collections import deque
from pathlib import Path

from . import detector, fps

LOWEST = 24  # below it, no refresh rate makes a game smooth
WINDOW = 2.0  # seconds that decide
SETTLE = 1.5  # seconds: gamescope waits 0.6 before it switches
HITCH = 250  # ms: loading, not pacing
EVEN = 0.9  # share of the frames for an even picture
FIRST_WAIT, LONGEST_WAIT = 3.0, 48.0  # seconds between two looks whether the game could go faster
FIRST_PAUSE = 12.0  # seconds without the counter after it was wrong. Twice as long each time, until it is right
LOAD_PAUSE = 6.0  # the same for the card's load, which also learns from it
STEP = 0.06  # a small one first, because most of the time the answer is no. Twice as much after every yes
CLOSE, LOOSE = 0.97, 0.75  # share of the refreshes that must bring a new frame. Less if the frames come unevenly by themselves
SAME = 0.13  # a slower screen changed that share by less: the frames come unevenly by themselves
SPARE = 0.08  # how much that share may fall before the game counts as slower
MORE = 1.03  # this many more frames on a faster screen: the slower one held the game back
UNSURE = 4.0  # seconds to wait for a clear picture, while a scene changes
LIGHTER = 12  # percent points less work for the graphics card: worth a look right away
LOOKS = 4  # at the card's load make one reading. A single one jumps around
ROOM = 0.97  # share of the FPS that the load promises
SURE, LATEST = 0.5, 1.5  # seconds that the promise must hold, and after which the load need not be steady any more
FULL = 95  # percent: the card has no more to give, so a faster screen would only look worse
FASTER = 1.05  # this many more frames than refreshes come in: the screen is too slow
SEEN = 0.85  # share of the incoming frames that must reach the screen. Otherwise others are counted too, such as the performance overlay
COUNT = 0.25  # seconds between two looks at the counter and the card's load
MISSED, HELD = 0.95, 0.97  # share of Steam's limit: a scene is too heavy, and it is reached
BUSY, EASY = 90, 70  # percent: the graphics card is what slows the game down, and it has time to spare
HEAVY, CHECK, CALM = 1.0, 3.0, 10.0  # seconds: before the clock is raised, until it must have helped, and until it may go down again
GAIN = 1.05  # what the high clock must bring, or it only costs battery
BOOST_PAUSE, BOOST_LONGEST = 30.0, 600.0  # seconds without it after it did not help
REPEAT = 10  # seconds: Steam sets the refresh rate too, for example when its menu opens

# For Direct3D 9 to 11 on top: V-Sync, so that the game moves in step with the screen, and one frame less in the queue.
OPTIONS = ['DXVK_CONFIG="dxgi.syncInterval=1;d3d9.presentInterval=1;dxgi.maxFrameLatency=2;d3d9.maxFrameLatency=2"']

_SET_REFRESH = 1  # gamescope_control.set_app_target_refresh_cycle
_VRR = 4  # flag of a display
_INTERNAL, _SWITCH, _ONLY_REFRESH = 1, 2, 4

BOTH, GAME, STEAM = 0, 1, 2  # what the screen follows, chosen by the player


def targets(rates: list[int]) -> list[int]:
    """Every FPS that one of the refresh rates can show evenly."""
    return [rate for rate in range(LOWEST, max(rates, default=0) + 1) if any(hz % rate == 0 for hz in rates)]


def refresh(target: int, rates: list[int]) -> int:
    """What gamescope makes of a target: the highest rate that shows each frame equally often."""
    return max((hz for hz in rates if target and hz % target == 0), default=max(rates, default=0))


def even(frames: list[float]) -> float:
    """Share of the frames that stayed about as long as the typical one."""
    if not frames:
        return 0.0
    middle = sorted(frames)[len(frames) // 2]
    return sum(abs(ms - middle) <= 0.15 * middle for ms in frames) / len(frames)


class Hint:
    """Something that says how fast the game could be. Each time it was wrong, it has to be quiet for twice as long."""

    def __init__(self, first: float, longest: float = LONGEST_WAIT):
        self.first = self.pause = first
        self.longest = longest
        self.until = 0.0

    def wrong(self, now: float) -> None:
        self.until, self.pause = now + self.pause, min(2 * self.pause, self.longest)

    def right(self) -> None:
        self.pause = self.first


class Matcher:
    """Frames go in, the target for the screen comes out. 0: its normal refresh rate."""

    def __init__(self, rates: list[int] | None = None):
        self.steam: tuple[int, bool] | None = None  # FPS, and whether they are a limit or only a refresh rate. None: Steam does not tell
        self.by, self.vrr = BOTH, False
        self.show(rates or [])

    def choose(self, steam: tuple[int, bool] | None, by: int) -> None:
        """What the player set in Steam, and what the screen shall follow."""
        if (steam, by) != (self.steam, self.by):
            self.steam, self.by = steam, by
            self.show(self.rates, self.vrr)

    def show(self, rates: list[int], vrr: bool = False) -> None:
        """Another screen, or the first one."""
        self.rates, self.vrr = sorted(rates), vrr
        fps, limits = self.steam or (0, False)
        self.chosen = fps if fps and (not self.rates or fps < self.rates[-1]) else 0  # the highest value means that the player limits nothing
        self.end = self.chosen if self.by == BOTH else 0  # no faster than this
        self.capped = bool(self.end) and limits  # Steam's limiter stays on, and the game waits for it
        self.top = self.end or max(self.rates, default=0)
        self.found = targets(self.rates)
        self.stale = True  # nobody knows what gamescope was asked last
        self.target, self.back = 0, 0  # back: where to return if a faster rate does not work out
        self.wait, self.step = FIRST_WAIT, STEP
        self.need, self.before, self.share, self.had = CLOSE, 0, 0.0, 0.0  # before: the target that looked a little too fast. share: how many of its refreshes brought a new frame. had: the frames per second before a look at a faster one
        self.tried = self.spent = None  # how busy the graphics card was when a faster rate did not work out, and when the game last ran as fast as it could
        self.loads: deque[int] = deque(maxlen=LOOKS)  # since the last change
        self.frames: deque[float] = deque()  # since the last change
        self.counts: deque[tuple[float, int]] = deque()  # when, and how many frames had come in by then
        self.others, self.more = 1.0, None  # others: how many times too high the counter is
        self.counter, self.card = Hint(FIRST_PAUSE), Hint(LOAD_PAUSE)
        self.told: Hint | None = None  # which of them asked for this rate
        self.recent: deque[float] = deque(maxlen=200)
        self.changed = self.held = self.slow = self.roomy = None
        self.follows = False  # the screen waits for each frame by itself (VRR)

    def add(self, ms: float) -> None:
        if ms > HITCH:
            self.frames.clear()
            self.counts.clear()
            return
        self.frames.append(ms)
        self.recent.append(ms)
        while sum(self.frames) > WINDOW * 1000 + self.frames[0]:
            self.frames.popleft()

    def count(self, now: float, total: int) -> None:
        """How many frames the game has handed in so far."""
        self.counts.append((now, total))
        while now - self.counts[0][0] > WINDOW:
            self.counts.popleft()

    def _hz(self) -> int:
        """The screen's refresh rate now."""
        return refresh(self.target or self.end, self.rates)

    def _most(self) -> int:
        """How many frames per second can get on the screen now."""
        return self.end if self.capped and not self.target else self._hz()

    def _incoming(self, rate: float) -> float:
        """Frames per second that the game hands in. At least those on the screen, and the same if nobody counts."""
        if not self.counts or self.counts[-1][0] - self.counts[0][0] < 1:
            return rate
        looks = list(self.counts)
        speeds = sorted((total - before) / (now - then) for (then, before), (now, total) in zip(looks, looks[1:]))
        speeds = speeds[len(speeds) // 4:len(speeds) - len(speeds) // 4]  # the thread also wakes up for nothing at times, mostly in single looks
        counted = sum(speeds) / len(speeds)
        if rate < SEEN * min(counted / self.others, self._most()) or counted < 0.9 * self.others * rate:
            self.others = max(1.0, counted / rate)
        return max(rate, counted / self.others)

    def busy(self, percent: int | None) -> None:
        if percent is not None:
            self.loads.append(percent)

    @property
    def load(self) -> float | None:
        return sum(self.loads) / LOOKS if len(self.loads) == LOOKS else None

    def _room(self, rate: float) -> float:
        """The FPS this game could reach, going by the work that the graphics card has with each frame. 0 if unknown.

        Measured against the load when nothing held the game back. If the processor was the limit then, the load per frame is
        the same now, and the result is no more than the FPS there are. A card that clocks down looks busier, so that errs low.
        """
        return rate * self.spent / max(self.load, 1) if self.spent and self.load is not None else 0

    def _rate(self) -> float:
        """Frames per second, but one hitch does not make a slow game."""
        ordered = sorted(self.frames)
        return 1000 * len(ordered) / (sum(ordered[:-1]) + ordered[len(ordered) // 2])

    def _beyond(self) -> bool:
        """Has the game been faster than the player wants for half a second? Possible where each frame has several refreshes."""
        return self.latest(500) > 1.05 * self.end

    def latest(self, span: float) -> float:
        """Frames per second in the last milliseconds. 0 if there are not that many yet."""
        spent = frames = 0
        for ms in reversed(self.recent):
            spent, frames = spent + ms, frames + 1
            if spent >= span:
                return 1000 * frames / spent
        return 0

    @property
    def goal(self) -> int:
        """The FPS that Steam's limit asks for. 0 if the player set none, or does not want it here.

        The highest value is no wish on a screen that can go lower. With one fixed refresh rate, it is the only even one."""
        fps, limits = self.steam or (0, False)
        return fps if limits and self.by != GAME and (self.chosen or len(self.rates) < 2) else 0

    def waits(self, rate: float) -> bool:
        """Does the game wait for the screen or the limiter? Then its FPS do not tell how fast it could be."""
        return rate >= MISSED * min(self.goal, self._most() or self.goal)

    def _off_beat(self) -> float:
        """Share of the frames that stay for other times than one, two or more whole refreshes. Only VRR that is switched on can do that."""
        hz = self._hz()
        refreshes = [ms * hz / 1000 for ms in self.frames]
        return sum(abs(count - round(count)) > 0.08 for count in refreshes) / len(refreshes)

    def _settled(self) -> bool:
        """Do the older and the newer half of the frames agree? If not, a scene is changing right now."""
        frames = list(self.frames)
        half = len(frames) // 2
        return abs(sum(frames[:half]) - sum(frames[-half:])) <= 0.04 * sum(frames[:half])

    def _fit(self, rate: float) -> int:
        """The target for this many frames per second. 0 if the normal refresh rate is right, or if no rate suits it."""
        if rate >= 0.97 * self.top:
            return 0
        near = min(self.found, key=lambda target: abs(target - rate), default=0)
        if near and abs(near - rate) <= 0.03 * rate and refresh(near, self.rates) > near:
            return near  # several refreshes per frame: nothing waits for the screen, so the closest one is best
        # Just below it. Much lower would look as even in numbers, but without V-Sync the frames in between are skipped, and motion jumps.
        below = max((target for target in self.found if target <= 0.99 * rate), default=0)
        return below if below >= 0.9 * rate and (self.end or refresh(below, self.rates) < self.top) else 0

    def _go(self, target: int, now: float, back: int = 0) -> int:
        self.target, self.back, self.told = target, back, None
        self.changed, self.held, self.before, self.slow, self.more, self.roomy = now, None, 0, None, None, None
        self.frames.clear()
        self.counts.clear()
        self.loads.clear()
        return target

    def decide(self, now: float) -> int:
        if self.by == STEAM:
            return 0
        if self.end and self.target and self._beyond():
            return self._go(0, now)  # at once, the limit comes first
        if self.changed is None:
            self.changed = now
        if now - self.changed < SETTLE:
            self.frames.clear()
            self.counts.clear()
            self.loads.clear()
            return self.target
        if sum(self.frames) < 1000:
            return self.target
        off = self._off_beat() if self.vrr else 0
        if off > 0.25:
            self.follows = True
        elif self.follows and off < 0.05 and even(list(self.frames)) < EVEN:  # on the beat, but for one refresh or two: VRR was switched off
            self.follows = False
        if self.follows or len(self.rates) < 2:  # a slower screen would only hold the game back
            return self._go(0, now) if self.target else 0
        rate, target = self._rate(), self.target or self.top
        full, incoming = sum(self.frames) >= 0.95 * WINDOW * 1000, self._incoming(rate)
        skips = self.target > 0 and self._most() == target and incoming > FASTER * target and now >= self.counter.until
        self.more = (self.more or now) if skips else None
        if skips and now - self.more >= 1:
            return self._jump(now, rate, incoming, self.counter)
        if rate < CLOSE * target and self.load is not None:  # nothing holds the game back
            self.spent = self.load
        room = ROOM * self._room(rate) if self.target and rate >= CLOSE * target and now >= self.card.until else 0
        self.roomy = (self.roomy or now) if room > FASTER * target else None
        if self.roomy and now - self.roomy >= (SURE if room >= self.top or max(self.loads) - min(self.loads) <= LIGHTER else LATEST):
            return self._jump(now, rate, max(room, incoming), self.card)  # a load that still falls promises too little
        if self.back and rate < CLOSE * target and (full or not self.told):  # the faster screen did not work out
            self.step, fit = STEP, self._fit(rate)
            if fit > 1.03 * self.back or 0 < fit < 0.9 * self.back and self._settled():  # but the game is faster than before, or much slower by now
                self.wait = FIRST_WAIT
                return self._go(fit, now)
            if self.had < 0.98 * self.back and rate > MORE * self.had and rate >= LOOSE * target:  # uneven by itself, and the slower screen skipped frames
                if full:
                    self.need, self.back, self.wait = rate / target - SPARE, 0, FIRST_WAIT
                return self.target
            self.wait, self.tried = min(2 * self.wait, LONGEST_WAIT), self.load
            if self.told:
                self.told.wrong(now)
            return self._go(self.back, now)
        if full and self.before and abs(rate / target - self.share) < SAME and rate < 0.98 * target:  # slower did not help, so the frames come unevenly by themselves
            self.need = max(self.share, rate / target) - SPARE  # going on would slow the screen down step by step, and the game with it
            return self._go(self.before, now)
        if rate < (self.need if full else min(self.need, 0.88)) * target:  # the screen is too fast for the game
            self.slow = self.slow or now
            fit = self._fit(rate) if full and (self._settled() or now - self.slow >= UNSURE) else self.target
            if fit == self.target:
                return fit
            slightly, self.need = self.target if rate >= LOOSE * target else 0, CLOSE
            self._go(fit, now)
            self.before, self.share = slightly, rate / target
            return fit
        self.slow = None
        if not self.target or not full:
            if full and self.told:
                self.told.right()
            self.back = self.back if self.target else 0
            return self.target
        if self.back:
            self.wait, self.step = FIRST_WAIT, 2 * self.step
            if self.told:
                self.told.right()
            if self.told is self.card:  # it said how far, so there is no more to find right now
                self.back = 0
                return self.target
            return self._climb(now, incoming, skips)
        if rate > 1.03 * target:  # only possible where each frame has more than one refresh
            return self._go(self._fit(incoming), now)
        self.held = self.held or now
        if self.tried is not None and self.load is not None and self.load <= self.tried - LIGHTER:
            self.wait, self.tried = FIRST_WAIT, None
        if self._most() == target and not self.roomy and now - self.held >= (LONGEST_WAIT if self.load is not None and self.load >= FULL else self.wait):
            return self._climb(now, incoming)
        return self.target

    def _jump(self, now: float, rate: float, incoming: float, hint: Hint) -> int:
        """The right rate is known, and nothing has to be tried out: frames get lost, or the graphics card has too little to do."""
        before, fit = self.target, self._fit(incoming)
        if fit and fit <= before:
            return before
        self._go(fit, now, before)
        self.told, self.had = hint, rate
        return fit

    def _climb(self, now: float, incoming: float, skips: bool = False) -> int:
        """A game that waits for the screen cannot show how fast it could be. Only a faster screen can tell."""
        self.had = incoming
        higher = min((item for item in self.found if item >= max((1 + self.step) * self.target, 0.98 * incoming * skips)), default=self.top)
        return self._go(0 if higher >= self.top else higher, now, self.target)

    def request(self) -> tuple[int, bool]:
        """For gamescope: FPS that its refresh rate shall fit, and whether they are a limit too."""
        if self.by == STEAM or self.end and not self.target:
            return self.steam or (0, False)
        # Where each frame has several refreshes, a limit to the target would hold the game there, and nobody would see that it got faster.
        return (self._hz(), True) if self.capped else (self.target, False)

    def lifts(self) -> bool:
        """Is a limit in the way that the player does not want here?"""
        return self.by == GAME and self.chosen > 0

    def state(self) -> tuple[str, str]:
        """For the panel: a word and the numbers behind it."""
        if self.by == STEAM and not self.chosen:
            return ("Nothing to follow", "Steam's Frame Limit is off or at its highest value. Lower it in Steam's Performance tab, or let the screen follow the game.") if self.steam else (
                "Not possible", "Steam does not say here how its Frame Limit is set. Let the screen follow the game instead.")
        if not self.recent:
            return "Looking", "AutoOpt is fitting the screen to the game."
        share, rate = even(list(self.recent)), 1000 * len(self.recent) / sum(self.recent)
        numbers = f"{share:.0%} of the frames stay equally long."
        if self.follows:
            return "Working", f"{rate:.0f} FPS. This screen waits for each frame by itself (VRR), so AutoOpt leaves it alone. {numbers}"
        if self.vrr and len(self.rates) < 2:
            return ("Working" if share >= EVEN else "Uneven here"), f"{numbers} This screen supports VRR. Keep that on in Steam's display settings, so that it follows the game by itself."
        if len(self.rates) < 2:
            return ("Working" if share >= EVEN else "Uneven here"), f"{numbers} This screen has one fixed refresh rate here, so it cannot follow the game. It is even when the game reaches that rate."
        hz = refresh(self.request()[0], self.rates)
        limit = f"Steam's Frame Limit of {self.chosen}"
        if self.by == STEAM and self.steam[1]:
            text = f"{limit} sets the pace. The screen runs at {hz} Hz for {rate:.0f} FPS. {numbers}"
        elif self.by == STEAM:
            text = f"The screen stays at the {hz} Hz set in Steam, for {rate:.0f} FPS. {numbers}"
        elif self.capped:
            text = f"The screen runs at {hz} Hz for {rate:.0f} FPS, within {limit}. {numbers}"
        else:
            lifted = f", and {limit} is off while you play" if self.lifts() and self.steam[1] else ""
            text = f"The screen runs at {hz} Hz for {rate:.0f} FPS, no FPS limit is set{lifted}. {numbers}"
        if share >= EVEN:
            return "Working", text
        if self.by == STEAM:
            return "Uneven here", f"{text} The game does not keep up with it. Choose a lower one, or let the screen follow both."
        if not self.target and rate < 0.97 * self.top:
            return "Uneven here", f"{text} This screen has no refresh rate for that. Lower graphics would help."
        return "Adjusting", text


class Boost:
    """Raises the graphics card's clock while a scene is too heavy for Steam's limit. The card's own control lowers it while
    the limiter holds the game back, and on some devices it comes back too late or not far enough.

    On a handheld, the processor and the card share the power, so a high clock can also make a game slower. That is why it
    has to prove itself each time. What counts is the work per percent of load: the FPS alone say nothing while the screen
    follows the game."""

    def __init__(self):
        self.on, self.changed, self.before, self.proven = False, 0.0, 0.0, False
        self.why, self.since = "", 0.0  # why it should change, and since when
        self.hint = Hint(BOOST_PAUSE, BOOST_LONGEST)

    def off(self, now: float, helped: bool) -> None:
        self.on, self.why = False, ""
        if helped:
            self.hint.right()
        else:
            self.hint.wrong(now)

    def decide(self, now: float, rate: float, matcher: Matcher, load: float | None) -> bool:
        goal = matcher.goal
        if not goal or load is None:  # nothing to hold, or the card does not tell
            self.on, self.why = False, ""
            return False
        if not rate or self.on and now - self.changed < CHECK:
            return self.on
        work, missed = rate / max(load, 1), rate < MISSED * goal
        if self.on and not self.proven:
            if work < GAIN * self.before and rate < HELD * goal:
                self.off(now, helped=False)
                return False
            self.proven = True
        if not self.on:
            why, wait = "heavy" if missed and load >= BUSY and now >= self.hint.until else "", HEAVY
        elif missed and load < BUSY and not matcher.waits(rate):  # now the processor is the limit, and could use the power itself
            why, wait = "processor", 2 * HEAVY
        else:
            why, wait = "calm" if rate >= HELD * goal and load <= EASY else "", CALM
        if why != self.why:
            self.why, self.since = why, now
        if why and now - self.since >= wait:
            if why == "heavy":
                self.on, self.changed, self.before, self.proven, self.why = True, now, work, False, ""
            else:
                self.off(now, helped=why == "calm")
        return self.on


def _counter(writer: asyncio.StreamWriter) -> Path | None:
    """Where Linux counts the wake-ups of gamescope's thread that waits for finished frames."""
    try:
        peer = writer.get_extra_info("socket").getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        for name in Path(f"/proc/{struct.unpack('3i', peer)[0]}/task").glob("*/comm"):
            if name.read_text().strip() == "gamescope_img":
                return name.with_name("status")
    except OSError:
        pass
    return None


def _handed_in(counter: Path) -> int | None:
    try:
        return int(counter.read_text().partition("\nvoluntary_ctxt_switches:")[2].split()[0])
    except (OSError, IndexError, ValueError):
        return None


async def follow(appid: str, matcher: Matcher, runtime: Path | None = None) -> None:
    """Keep the screen fitted to the game until this is cancelled. Then the screen gets its normal refresh rate back."""
    asked, told, looked, sent = (0, False), 0.0, 0.0, False  # asked: None if it has to be said again
    reader, writer = await fps.connect(runtime)
    try:
        counter = await asyncio.to_thread(_counter, writer)
        ask = fps.request_stats(appid)
        writer.write(ask)
        while True:
            event = await fps.read_event(reader)
            if event is None:
                continue
            if isinstance(event, tuple):
                matcher.show(event[1], bool(event[0] & _VRR))
                continue
            writer.write(ask)
            matcher.add(event)
            now = time.monotonic()
            if counter and now - looked >= COUNT:
                total = _handed_in(counter)
                if total is not None:
                    matcher.count(now, total)
            if now - looked >= COUNT:
                looked = now
                matcher.busy(await asyncio.to_thread(detector.gpu_busy))
            matcher.decide(now)
            wanted = matcher.request()
            if matcher.stale:  # as long as nothing was sent, what Steam asked for is still in place
                asked, matcher.stale = None if sent else wanted, False
            if wanted != asked or (matcher.target or matcher.lifts()) and now - told > REPEAT:
                asked, told, sent = wanted, now, True
                writer.write(_target(*wanted))
    finally:
        try:
            if sent:
                writer.write(_target(*matcher.steam or (0, False)))
            await asyncio.wait_for(writer.drain(), 1)
        except (OSError, asyncio.TimeoutError):
            pass
        writer.close()


async def release(steam: tuple[int, bool] | None = None, runtime: Path | None = None) -> None:
    """After a crash: what the player set in Steam, or else the normal refresh rate."""
    _, writer = await fps.connect(runtime)
    try:
        writer.write(_target(*steam or (0, False)))
        await writer.drain()
    finally:
        writer.close()


def _target(target: int, limits: bool) -> bytes:
    """For the built-in screen and for an external one. Only one of them is in use."""
    return b"".join(fps.control(_SET_REFRESH, target, screen | _SWITCH | _ONLY_REFRESH * (not limits)) for screen in (_INTERNAL, 0))
