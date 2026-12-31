"""Why a frame generator shows ghosting in this game, and what helps.

A generated frame is a guess between two real ones, so it can only be as clean as they are close together. The settings
of the tools belong to them and are only read here. The player gets a tip, and AutoOpt changes what is its own: the
game's settings.

What counts is how a tool works, not its name. Some add frames to whatever the game shows (MAKO, LSFG-VK). Others take
the place of the game's frame generation (ANR, DLSS Enabler, mostly OptiScaler): that one has to stay on, and it is not
a second generator.
"""
from __future__ import annotations

from .fps import MIN_SECONDS, REAL_FPS, Meter

ENOUGH = 0.9 * REAL_FPS  # the same tolerance as in fps.judge
FLOW, LOW_FLOW = 0.8, 0.7  # the default of MAKO and of the LSFG-VK plugin for Decky, and clearly less


def generators(stack: list[dict]) -> list[dict]:
    """The tools that add frames to this game. MultiFrameGen only manages the others."""
    return [item for item in stack if item.get("active") and item.get("frame_gen") and item["id"] != "multiframegen"]


def adders(stack: list[dict]) -> list[dict]:
    """Those that add frames by themselves, on top of what the game generates."""
    return [item for item in generators(stack) if item.get("fg_input", "") in ("", "upscaler")]


def in_use(record: dict) -> list[str]:
    """What this game's settings have to fit to."""
    own = ["The game's frame generation"] if record.get("own_framegen") else []
    return [item["name"] for item in record.get("stack", []) if item.get("active") and not item.get("builtin")] + own


def notes(record: dict, multiplier: int, real: Meter, screen: int) -> list[str]:
    """Tips for the player. ``real``: the measured FPS without the generated frames. ``fitted`` in the record: what was
    in use when the game's settings were chosen."""
    found, tools = [], adders(record.get("stack", []))
    swaps = [item["name"] for item in generators(record.get("stack", [])) if item not in tools]
    if new := [name for name in in_use(record) if name not in record.get("fitted", [])]:
        found.append(f"{' and '.join(new)} came after AutoOpt chose the settings. Press Optimize Now, so that they fit together.")
    names = [item["name"] for item in tools] + ((swaps[:1] or ["the game itself"]) if record.get("own_framegen") else [])
    if len(names) > 1 and tools:
        names = " and ".join(names)
        found.append(f"{names} both add frames to this game. Guessing from guessed frames causes strong ghosting: keep one of them.")
        return found
    if any(item.get("hudfix") is False for item in tools):
        found.append(
            "OptiScaler makes its frames from the upscaler here, and HUDFix is off, so text and markers can smear. Turn HUDFix on in "
            "OptiScaler's menu (Insert key). If the game crashes with it, turn it off again."
        )
    if multiplier < 2 or real.seconds < MIN_SECONDS:
        return found
    name = tools[0]["name"] if tools else "the game's frame generation"
    if real.average < ENOUGH:
        text = f"Only about {real.average:.0f} FPS are real, the rest is generated. Below {REAL_FPS} real FPS, ghosting is easy to see."
        if multiplier > 2:
            text += f" Set {name} to 2x: fewer guessed frames between two real ones."
        elif screen // multiplier < REAL_FPS:
            text += f" A {screen} Hz screen has room for {screen // multiplier} real FPS at 2x, so the picture is cleaner without frame generation."
        found.append(text)
    elif tools:
        better = []
        if 0 < tools[0].get("flow_scale", 0) < LOW_FLOW:
            better.append(f"raise Flow Scale from {tools[0]['flow_scale']:.0%} to {FLOW:.0%}")
        if tools[0].get("light"):
            better.append("choose a quality mode instead of the performance mode")
        if better:
            found.append(f"For less ghosting, {' and '.join(better)} in {name}. It costs a little speed.")
    return found
