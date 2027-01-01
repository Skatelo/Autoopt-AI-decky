"""Console Smoothness: every frame takes equally long, at a rate the game really holds.

Consoles feel smooth because a game is limited to a rate that fits the screen, and its graphics are set so that it holds
that rate. Tools like framepacer bring the limit to Windows by hooking into the game. Under Proton that is not needed: the
translation of DirectX to Vulkan (DXVK, VKD3D-Proton) has a limiter of its own, set by launch options.

A limit alone can add input lag, because finished frames wait in a queue. So the queue gets shorter too.
DXVK_FRAME_RATE, which many guides name, is gone since Proton 11. The options here work in Proton 9 to 11.

Measured with real Proton builds and a test game on a server, 45 FPS on a simulated 90 Hz screen:
- Where DXVK can name the refresh for each frame (``detector.timed``), 96 % of the frames were even instead of 84 %. That needs V-Sync,
  so it is switched on from outside. A queue of 1 then saved about 21 ms against 2.
- Elsewhere V-Sync changed nothing, and a queue of 1 was no better than 2.
- VKD3D-Proton with a queue of 1 fell from 45 to 30 FPS: processor and graphics card then take turns. So it always gets 2.
"""
from __future__ import annotations

from .fps import MIN_SECONDS, Meter

LOWEST = 30
QUEUE = 2  # frames. The default is 3. VKD3D-Proton left 2 because it slowed games down that have no time to spare; with a limit they have
LAYERS = {"lsfg", "mako"}  # they add their frames after the limiter. OptiScaler and games do it before, so a limit would count those too
SPARE = 80  # percent: how busy the graphics card may become with a higher limit
ON_TIME = 0.9  # share of the frames for an even picture


def steps(screen: int, multiplier: int = 1) -> list[int]:
    """Real FPS that the screen can show evenly, best first: each frame stays for the same number of refreshes."""
    return [screen // part for part in range(multiplier, screen // LOWEST + 1, multiplier) if screen % part == 0]


def pick(real: Meter, screen: int, multiplier: int = 1) -> int:
    """The highest rate that 9 of 10 frames reach already. 0: this screen has none. If all are too high, the graphics have to follow."""
    found = steps(screen, multiplier)
    return next((step for step in found if on_time(real, step) >= ON_TIME), found[-1] if found else 0)


def start(before: Meter, screen: int, multiplier: int = 1, deck: bool = False) -> int:
    """A limit to begin with, before any play test with these settings. 0: this screen has none."""
    found = steps(screen, multiplier)
    usual = next((step for step in found if step <= (45 if deck else 60)), found[-1] if found else 0)
    return max(usual, pick(before, screen, multiplier)) if before.seconds >= MIN_SECONDS else usual


def better(real: Meter, limit: int, screen: int, multiplier: int = 1) -> int:
    """What the first play test makes of the limit from ``start``: lower if it stutters, higher if the graphics card has time left."""
    if on_time(real, limit) < ON_TIME:
        return pick(real, screen, multiplier)
    if real.load is None:
        return limit
    return next(step for step in steps(screen, multiplier) if step <= limit or real.load * step <= SPARE * limit)


def on_time(real: Meter, limit: int) -> float:
    """Share of the frames that were not late. 5 % are allowed, because the bins of the meter are 2 % wide."""
    slowest = Meter()
    slowest.add(1050 / limit)
    return sum(count for key, count in real.bins.items() if key <= slowest.middle) / real.frames if real.frames else 0.0


def limited(limit: int, screen: int, multiplier: int = 1) -> bool:
    """Without generated frames, the screen's own rate needs no limit: the screen is one. Real frames in between always need it."""
    return multiplier > 1 or limit < screen


def options(limit: int, screen: int, multiplier: int = 1, timed: bool = False) -> list[str]:
    dxvk = []
    if multiplier == 1:  # frame generators ask for V-Sync off
        dxvk += ["dxgi.syncInterval=1", "d3d9.presentInterval=1"]
    queue = 1 if timed and multiplier == 1 and limit < screen else QUEUE
    dxvk += [f"{api}.maxFrameLatency={queue}" for api in ("dxgi", "d3d9")]
    if limited(limit, screen, multiplier):
        dxvk += [f"{api}.maxFrameRate={limit}" for api in ("dxgi", "d3d9")]
    return [f'DXVK_CONFIG="{";".join(dxvk)}"', f"VKD3D_SWAPCHAIN_LATENCY_FRAMES={QUEUE}"] + ([f"VKD3D_FRAME_RATE={limit}"] if limited(limit, screen, multiplier) else [])


def live(real: Meter, limit: int, screen: int, multiplier: int = 1) -> tuple[str, str]:
    """What the running game does with the limit right now: a word and the numbers behind it."""
    share = on_time(real, limit)
    if limited(limit, screen, multiplier) and real.average > 1.1 * limit:
        return "Not working", f"The limit is {limit} real FPS, but the game runs faster."
    if real.average < 0.9 * limit:
        return "On, but too heavy here", f"The limit is {limit} real FPS, and the game does not reach it in this place. That is uneven. Lower graphics would help."
    if share < ON_TIME:
        return "On, but uneven here", f"The limit is {limit} real FPS, and only {share:.0%} of the frames came in time."
    return "Working", f"The limit is {limit} real FPS, and {share:.0%} of the frames came in time."
