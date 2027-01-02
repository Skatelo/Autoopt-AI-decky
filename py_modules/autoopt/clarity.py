"""Why a frame generator shows ghosting in this game, and what helps.

A generated frame is a guess between two real ones, so it can only be as clean as they are close together. The settings
of the tools belong to them and are only read here (``pairing`` has the one exception). The player gets a tip, and AutoOpt changes what is its own: the
game's settings.

What counts is how a tool works, not its name. Some add frames to whatever the game shows (MAKO, LSFG-VK). Others take
the place of the game's frame generation (ANR, DLSS Enabler, mostly OptiScaler): that one has to stay on, and it is not
a second generator.

Artifacts have many causes that AutoOpt cannot tell apart, because it does not see the picture. So the player says what
looks wrong (``SHIMMER`` and so on), and each answer leads to what the makers of the tools and drivers name for it.
"""
from __future__ import annotations

from .fps import CLEAN_FPS, MIN_SECONDS, Meter

FLOW, LOW_FLOW = 0.8, 0.7  # the default of MAKO and of the LSFG-VK plugin for Decky, and clearly less
SPARE = 85  # percent: a graphics card less busy than this has time for a better model
MINIMUM = 40  # real FPS. The goal in fps.REAL_FPS is higher, this is where its tolerance ends
UNEVEN = 0.5  # the slowest 1 % of real frames, compared with the average
SHIMMER, OUTLINES, WARPING, TEXT, SPECKLES = range(1, 6)  # the player's answer, 0: nothing
IN_GAME = (SHIMMER, OUTLINES, WARPING)  # where the game's own settings can help, so the AI is asked again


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


def remedies(record: dict, multiplier: int, options: str) -> list[str]:
    """What helps against the artifact the player sees, apart from the game's settings and what ``notes`` says anyway.
    ``options``: what became of the driver option against SPECKLES: "on", "kept" (the player's own one won) or ""."""
    seen, stack, found = record.get("artifact", 0), record.get("stack", []), []
    active = {item["id"]: item for item in stack if item.get("active")}
    opti, mako, tools = active.get("optiscaler"), active.get("mako"), adders(stack)
    if seen == SHIMMER and opti and (not opti.get("uses") or "FSR" in opti["uses"]):
        found.append(
            "If OptiScaler runs FSR 4 here and the whole picture or cutscenes flicker, try Non-Linear sRGB Input in its menu (Insert key). Its "
            "makers name that for several games, but in some it adds ghosting: then switch it off again. Avoid the Ultra Quality preset with FSR 4."
        )
    elif seen == SHIMMER and not opti and record.get("upgradable") == "fsr4" and (
        record.get("upgrade_choice") in (1, 3) or (record.get("upgrade") or {}).get("mode") in ("new", "kept")
    ):
        found.append("FSR 4 is on for this game. If the flicker came with it, set FSR 4 to Off below.")
    if seen == OUTLINES:
        places = ["OptiScaler's menu (Insert key)"] * bool(opti) + ["MAKO, under Scaling"] * bool(mako)
        places.append("the Performance tab of the Steam menu, if its Scaling Filter is not Linear")
        found.append(f"Bright outlines come from sharpening twice. Besides the game, look for Sharpness in {', and in '.join(places)}: lower it there.")
    if seen in (WARPING, TEXT) and opti and opti.get("fg_output") == "xefg":
        found.append("OptiScaler makes frames with XeSS here. That does not work in exclusive fullscreen: choose Borderless in the game's display settings.")
    if seen == TEXT and multiplier != 1:
        if tools and record.get("has_framegen"):
            found.append(
                f"This game has its own frame generation, which can leave text and markers out of its guesses. {tools[0]['name']} only sees "
                f"the finished picture. Try the game's own, and switch {tools[0]['name']} off for this game."
            )
        if any(item.get("hudfix") for item in tools):
            found.append(
                "HUDFix is on in OptiScaler, but may not find the text. Tick Show Detected UI in its menu (Insert key) and raise the HUDFix "
                "Limit one step at a time until only text is marked. If the game crashes, go back a step."
            )
        elif mako and str(mako.get("model", "")).startswith("lsfg"):
            found.append("MAKO's own model, MAKO FG, is made to keep menu text in place. Try it as the Frame Generation Model in MAKO.")
        if multiplier > 2:
            found.append("2x guesses only one frame between two real ones, so text stays cleaner than with more.")
        found.append("Text is cleanest without frame generation. If it bothers you more than a lower FPS, switch frame generation off for this game.")
    elif seen == TEXT:
        found.append(
            "AutoOpt found no frame generation in this game. If you use one, choose its number under Frame Generation below. If not, the "
            "upscaler is the likely cause: try its Quality mode."
        )
    if seen == SPECKLES:
        if options == "on":
            found.append(
                "AutoOpt switches the graphics driver's display compression off for this game, from its next start. MAKO does the same against "
                "coloured speckles in OpenGL games. Whether it helps here is a try: if nothing changes, set What Looks Wrong back to Nothing."
            )
        elif options == "kept":
            found.append("Your own launch options already set RADV_DEBUG, so AutoOpt left them alone. Add nodisplaydcc to it against coloured speckles.")
        if mako:
            found.append("If coloured dots stay, switch on Gamescope WSI (Restart) under Tweaks in MAKO. It can cost a little speed.")
        elif not options:
            found.append("AutoOpt knows no driver option against this on your device. Try another Proton version, and the game without its upscaler.")
    return found


def notes(record: dict, multiplier: int, real: Meter, screen: int) -> list[str]:
    """Tips for the player. ``real``: the measured FPS without the generated frames. ``fitted`` in the record: what was
    in use when the game's settings were chosen."""
    found, tools = [], adders(record.get("stack", []))
    swaps = [item["name"] for item in generators(record.get("stack", [])) if item not in tools]
    if new := [name for name in in_use(record) if name not in record.get("fitted", [])]:
        found.append(f"{' and '.join(new)} came after AutoOpt chose the settings. Press Optimize Now, so that they fit together.")
    names = [item["name"] for item in tools] + ((swaps[:1] or ["the game itself"]) if record.get("own_framegen") else [])
    if record.get("paired") and record.get("own_framegen") and [item["id"] for item in tools] == ["mako"]:
        found.append(
            "MAKO makes the frames here, but frame generation is still on in the game's menu. Switch it off there, or both add frames and "
            "cause strong ghosting."
        )
        return found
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
    found += _better_helixsr(record.get("stack", []), multiplier, real)
    if multiplier < 2 or real.seconds < MIN_SECONDS:
        return found
    name, tool = tools[0]["name"] if tools else "the game's frame generation", tools[0] if tools else {}
    warping = record.get("artifact") == WARPING
    if real.low < UNEVEN * real.average and not real.held:
        limit = max(30, min(int(0.9 * real.average), screen // multiplier) // 5 * 5)
        where = f"set Real FPS Limit in MAKO to {limit}" if tool.get("id") == "mako" else (
            f"set Frame Limit in the Performance tab of the Steam menu to {limit * multiplier}. It counts generated frames too"
        )
        found.append(
            f"The real frames come unevenly: {real.average:.0f} FPS on average, but {real.low:.0f} in the slowest moments. Generated frames cannot "
            f"hide that, and things jump or tear. For an even picture, {where}."
        )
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
        better = [f"set {multiplier}x to 2x"] if warping and multiplier > 2 and real.average < 0.95 * CLEAN_FPS else []
        if warping and tool.get("mako_fg_mode") == "balanced" and tool.get("model") == "mako-fg" and not tool.get("ultra"):
            better.append("set MAKO FG Mode to Quality")
        if tool.get("ultra"):  # it sets the other two by itself
            better.append("switch Ultra Performance off")
        else:
            if 0 < tool.get("flow_scale", 0) < LOW_FLOW:
                better.append(f"raise Flow Scale from {tool['flow_scale']:.0%} to {FLOW:.0%}")
            if tool.get("light"):
                better.append("choose a quality mode instead of the performance mode")
        if better:
            found.append(f"For {'cleaner edges' if warping else 'less ghosting'}, {' and '.join(better)} in {name}. It costs a little speed.")
        elif tool["id"] == "mako" and real.load is not None and real.load <= SPARE:
            found += _better_mako(tool, real.load)
    return found


def _better_helixsr(stack: list[dict], multiplier: int, real: Meter) -> list[str]:
    """What HelixSR's makers name as causes of ghosting, and the way around the one no setting removes."""
    found = []
    for item in stack:
        if item.get("active") and item.get("reuse"):
            found.append(
                f"HelixSR saves time here by running part of its network only every {'second' if item['reuse'] == '1:2' else 'fourth'} frame "
                f"(DeepReuse {item['reuse']}). That can leave trails behind moving things. Set DeepReuse to exact in HelixSR's settings and restart the game."
            )
    made = {item["helix_fg"] for item in generators(stack) if item.get("helix_fg")}
    if multiplier < 2 or not made:
        return found
    if "old" in made:
        found.append(
            "This HelixSR is older than 3.4.1. That version has less ghosting next to things that stay still on screen, like your character "
            "while the camera turns. Update HelixSR for this game first."
        )
    if multiplier > 2 and not (real.seconds >= MIN_SECONDS and real.average < MINIMUM):  # then another tip says it
        found.append(f"HelixSR makes {multiplier - 1} frames between two real ones here. Set it to 2x: every guessed frame less is less ghosting.")
    mako = any(item["id"] == "mako" for item in stack)
    found.append(
        "If a halo stays around characters in fast camera turns: HelixSR's makers know it, and no setting removes it. Keep HelixSR for the picture and "
        f"let MAKO make the frames{'' if mako else ' (a free Decky plugin)'}. Set FG Input to None in HelixSR's menu (Insert key), switch frame generation off "
        "in the game, switch MAKO on for it, and restart it. Never use both at once."
    )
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
