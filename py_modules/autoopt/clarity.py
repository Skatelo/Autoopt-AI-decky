"""Why a frame generator shows ghosting in this game, and what helps.

A generated frame is a guess between two real ones, so it can only be as clean as they are close together. The settings
of the tools belong to them and are only read here. The player gets a tip, and AutoOpt changes what is its own: the
game's settings.

What counts is how a tool works, not its name. Some add frames to whatever the game shows (MAKO, LSFG-VK). Others take
the place of the game's frame generation (ANR, DLSS Enabler, mostly OptiScaler): that one has to stay on, and it is not
a second generator.
"""
from __future__ import annotations

from .fps import MIN_SECONDS, Meter

FLOW, LOW_FLOW = 0.8, 0.7  # the default of MAKO and of the LSFG-VK plugin for Decky, and clearly less
SPARE = 85  # percent: a graphics card less busy than this has time for a better model
MINIMUM = 40  # real FPS. The goal in fps.REAL_FPS is higher, this is where its tolerance ends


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
    for item in record.get("stack", []):
        if item.get("problem"):
            found.append(f"{item['name']} is on for this game, but made no frames the last time. It says: {item['problem']}")
    if any(item.get("hudfix") is False for item in tools):
        found.append(
            "OptiScaler makes its frames from the upscaler here, and HUDFix is off, so text and markers can smear. Turn HUDFix on in "
            "OptiScaler's menu (Insert key). If the game crashes with it, turn it off again."
        )
    if multiplier < 2 or real.seconds < MIN_SECONDS:
        return found
    name, tool = tools[0]["name"] if tools else "the game's frame generation", tools[0] if tools else {}
    if real.average < MINIMUM:
        text = f"Only about {real.average:.0f} FPS are real, the rest is generated. Below {MINIMUM} real FPS, ghosting is easy to see."
        if multiplier > 2:
            text += f" Set {name} to 2x: fewer guessed frames between two real ones."
        elif screen // multiplier < MINIMUM:
            text += f" A {screen} Hz screen has room for {screen // multiplier} real FPS at 2x, so the picture is cleaner without frame generation."
        if tool.get("model") == "mako-fg" and tool.get("fg_motion_boost") == "off":
            text += " Until then, Motion Boost on Medium in MAKO makes turns look smoother, but moving things softer."
        found.append(text)
    elif tools:
        better = []
        if tool.get("ultra"):  # it sets the other two by itself
            better.append("switch Ultra Performance off")
        else:
            if 0 < tool.get("flow_scale", 0) < LOW_FLOW:
                better.append(f"raise Flow Scale from {tool['flow_scale']:.0%} to {FLOW:.0%}")
            if tool.get("light"):
                better.append("choose a quality mode instead of the performance mode")
        if better:
            found.append(f"For less ghosting, {' and '.join(better)} in {name}. It costs a little speed.")
        elif tool["id"] == "mako" and real.load is not None and real.load <= SPARE:
            found += _better_mako(tool, real.load)
    return found


def _better_mako(tool: dict, load: int) -> list[str]:
    """What MAKO itself advises against trails, once the graphics card has time for it."""
    room = f"The graphics card is only {load}% busy, so there is room for a cleaner picture."
    if tool.get("model") == "mako-fg":
        if tool.get("mako_fg_mode") == "balanced":
            return [f"{room} If you see trails when the view turns quickly, set MAKO FG Mode to Quality in MAKO."]
        if tool.get("mako_fg_mode") == "quality" and tool.get("fg_camera_input") == "off":
            return [f"{room} If you still see trails when the view turns quickly, set Camera Control in MAKO to what turns the camera. "
                    "If it gets worse, set it back to Off."]
    elif tool.get("model") and tool.get("hdr_quality") == "performance":
        return [f"{room} If you play in HDR, set HDR Quality to Balanced in MAKO: Performance looks for motion at half the Flow Scale there."]
    return []
