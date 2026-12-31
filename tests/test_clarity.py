"""Upscalers, frame generators and ghosting: what is read, what is changed, and what the player is told."""
import asyncio
import tomllib

import pytest
from conftest import APPID, USER_SETTINGS
from test_any_game import TIP, advice
from test_engine import gemini, play, rig  # noqa: F401
from test_predict import _meter, load, optimized, watched  # noqa: F401

from autoopt import clarity, detector, fps, patcher, prompt
from autoopt.patcher import Context, patch_text

MAKO = {"id": "mako", "name": "MAKO", "active": True, "frame_gen": True, "upscaler": True, "fg_input": ""}
LSFG = {**MAKO, "id": "lsfg", "name": "LSFG-VK", "upscaler": False}
MAKO_FILE, LSFG_FILE = ".config/mako-render/conf.toml", ".config/lsfg-vk/conf.toml"
ON = USER_SETTINGS.replace("Generation=False", "Generation=True")

TOML = r'''version = 2 # comment
[global]
dll = "C:\\Lossless \"x\"\\a.dll"
multiplier = 9
[[profile]]
name = "it's # one"
active_in = [ "a]b.exe", 'c.exe',
  "Z:\\games\\Game-Shipping.exe" ]
multiplier = 3   # three
flow_scale = 0.55
performance_mode = true
[[profile]]
  name = 'two'
active_in = "1091500"
adaptive = false
[profile.handheld]
multiplier = 4
[other]
name = "no profile"
'''


def test_the_reader_agrees_with_a_real_toml_parser():
    assert detector._toml_profiles(TOML) == [
        {key: {} if isinstance(value, dict) else value for key, value in profile.items()} for profile in tomllib.loads(TOML)["profile"]
    ]


@pytest.mark.parametrize("text", ["", "[[profile]]", "[[profile]\nname=", "name = \"x", "\0\n[[[", "[[profile]]\nmultiplier = 1e999\nflow_scale = [1"])
def test_a_broken_file_is_no_problem(text):
    for profile in detector._toml_profiles(text):
        detector._tool_settings(profile)


def _profile(text, active='"Game-Shipping.exe"'):
    return f"[[profile]]\nname = \"p\"\nactive_in = [{active}]\n{text}\n"


@pytest.mark.parametrize("text, wanted", [
    ("", (2, 0, False)), ("multiplier = 3\nflow_scale = 0.5", (3, 0.5, False)), ("adaptive = true", (0, 0, False)),
    ("partitioned_real_fps = 45", (0, 0, False)), ("frame_generation_refresh_threshold = 60", (0, 0, False)),
    ('mako_fg_mode = "extra-performance"', (2, 0, True)), ('mako_fg_mode = "balanced"', (2, 0, False)),
    ("performance_mode = true", (2, 0, False)), ('frame_generation_model = "lossless-scaling"\nperformance_mode = true', (2, 0, True)),
    ("ultra_performance = true", (2, 0, True))])
def test_mako_settings_are_read(world, text, wanted):
    path = world.write(world.home / MAKO_FILE, _profile(text))
    before = path.read_bytes()
    mako = world.stack()["mako"]
    assert (mako["multiplier"], mako["flow_scale"], mako["light"]) == wanted and mako["frame_gen"]
    assert path.read_bytes() == before


@pytest.mark.parametrize("text, light", [("performance_mode = true", True), ('model = "lsfg-4.0"\nperformance_mode = true', False), ("", False)])
def test_lsfg_settings_are_read(world, text, light):
    world.write(world.home / LSFG_FILE, _profile("multiplier = 2\nflow_scale = 0.8\n" + text))
    lsfg = world.stack()["lsfg"]
    assert (lsfg["multiplier"], lsfg["flow_scale"], lsfg["light"]) == (2, 0.8, light)


@pytest.mark.parametrize("text", ["multiplier = 1", "frame_generation_enabled = false", "frame_generation_provisioned = false"])
def test_a_tool_without_generated_frames_is_not_a_generator(world, text):
    world.write(world.home / MAKO_FILE, _profile(text))
    world.write(world.home / LSFG_FILE, _profile(text))
    stack = world.stack()
    assert not clarity.generators(list(stack.values()))
    assert Context(stack=[stack["mako"]]).layered  # it still scales
    if text == "multiplier = 1":
        assert not Context(stack=[stack["lsfg"]]).layered


def test_which_of_the_profiles_is_used(world):
    both = _profile("multiplier = 3", '"other.exe"') + _profile("multiplier = 4").replace('"p"', '"q"')
    path = world.write(world.home / MAKO_FILE, both)
    assert world.stack()["mako"]["multiplier"] == 4  # lists the game
    world.launch_options("MAKO_PROFILE=p ~/.local/bin/mako-run %command%")
    assert world.stack()["mako"]["multiplier"] == 3  # named at launch
    world.launch_options("MAKO_PROFILE=gone ~/.local/bin/mako-run %command%")
    assert "multiplier" not in world.stack()["mako"]
    world.launch_options("~/.local/bin/mako-run %command%")
    path.write_text(both.replace("Game-Shipping", "another"))
    assert "multiplier" not in world.stack()["mako"]
    world.write(world.home / ".local/bin/mako-run", "if x; then\n    export MAKO_PROFILE_FALLBACK=p\nfi\n")
    assert world.stack()["mako"]["multiplier"] == 3  # the one chosen in the plugin
    world.launch_options("%command%")
    path.write_text(_profile("multiplier = 3") + both.replace("Game-Shipping", "another"))
    assert world.stack()["mako"]["multiplier"] == 3
    for table in ("handheld", "docked"):
        path.write_text(_profile("multiplier = 3") + f"[profile.{table}]\nmultiplier = 2\n")
        assert "multiplier" not in world.stack()["mako"]  # depends on the charger


def test_the_fallback_profile_only_counts_for_games_started_with_mako(world):
    world.write(world.home / MAKO_FILE, _profile("multiplier = 3", '"other.exe"'))
    world.write(world.home / ".local/bin/mako-run", "export MAKO_PROFILE_FALLBACK=p\n")
    assert "multiplier" not in world.stack()["mako"]


# ---------------------------------------------------------------- the game's settings


def _patched(text, **context):
    return patch_text(text, "a.ini", [], Context(**context)).text


def test_the_games_own_frame_generation_stays_on_but_blur_goes_off():
    text = "FrameGeneration=1\nMotionBlur=1\nDepthOfField=1\nVSync=1\n"
    assert _patched(text, own_framegen=True) == text.replace("Blur=1", "Blur=0")
    result = patch_text("MotionBlur=0\n", "a.ini", [{"key": "MotionBlur", "value": "1", "section": "", "file": "a.ini", "reason": ""}],
                        Context(own_framegen=True))
    assert result.rejected and not result.applied


def test_a_tool_that_is_only_installed_changes_nothing():
    text = "FrameGeneration=1\nMotionBlur=1\nVSync=1\n"
    for tool in (MAKO, {**MAKO, "id": "optiscaler", "fg_input": "upscaler"}):
        assert _patched(text, stack=[{**tool, "active": False}]) == text
        assert _patched(text, stack=[tool]) == text.replace("=1", "=0")


@pytest.mark.parametrize("line, on", [
    ("bFrameGeneration=True", True), ("bFrameGeneration=False", False), ("FrameGeneration=2", True), ("FrameGeneration=0", False),
    ("FrameGenerationSupported=1", False), ("DisableFrameGeneration=1", False), ("MotionBlur=1", False)])
def test_is_the_games_frame_generation_on(line, on):
    assert any(map(patcher.framegen_on, patcher.read_entries(line + "\n", "a.ini"))) is on


@pytest.mark.parametrize("pixels, allowed", [(1280 * 800, False), (2560 * 1440, False), (3840 * 2160, True), (0, True)])
def test_ultra_performance_needs_a_4k_screen(pixels, allowed):
    for value in ("Ultra Performance", "UltraPerformance", "ULTRA_PERFORMANCE"):
        if allowed:
            patcher.check("DLSS Quality", "Quality", value, Context(pixels=pixels))
        else:
            with pytest.raises(patcher.Reject, match="too few pixels"):
                patcher.check("DLSS Quality", "Quality", value, Context(pixels=pixels))
    patcher.check("DLSS Quality", "Quality", "Ultra Quality", Context(pixels=pixels))


def test_the_ai_is_told_how_to_keep_the_picture_clean():
    plain, own, tool = (" ".join(prompt.stack_rules(c)) for c in (Context(), Context(own_framegen=True), Context(stack=[MAKO])))
    assert all("CLEAN PICTURE" in text and "needs them" in text for text in (plain, own, tool))
    assert "Do not switch frame generation on" in plain and "Keep it on" in own and "Turn OFF in-game frame generation" in tool


# ---------------------------------------------------------------- real frames


def test_real_frames_are_what_is_left_without_the_generated_ones():
    shown = _meter(90, 97)
    real = shown.real(2)
    assert real.average == pytest.approx(45, rel=.01) and real.low == pytest.approx(shown.low / 2, rel=.05) and real.load == 97
    assert sum(real.bins.values()) == pytest.approx(real.frames, abs=len(real.bins)) and shown.real(1) is shown
    assert _meter(90, held=True).real(3).held


@pytest.mark.parametrize("screen, multiplier, wanted", [(60, 2, 30), (90, 2, 45), (144, 2, 45), (90, 3, 30), (120, 3, 40), (144, 3, 45)])
def test_the_goal_leaves_room_for_generated_frames(screen, multiplier, wanted):
    assert fps.goal({"refresh_hz": screen, "model": "deck_oled"}, multiplier) == (wanted, wanted)


# ---------------------------------------------------------------- tips


def _tips(stack, multiplier, average, screen=90, **record):
    record = {"stack": stack, "fitted": [item["name"] for item in stack], **record}
    return clarity.notes(record, multiplier, _meter(average) if average else fps.Meter(), screen)


@pytest.mark.parametrize("tips, parts", [
    (_tips([MAKO], 2, 30), ["Only about 30 FPS are real"]),
    (_tips([MAKO], 3, 30), ["Set MAKO to 2x"]),
    (_tips([MAKO], 2, 30, screen=60), ["60 Hz screen has room for 30 real FPS", "cleaner without frame generation"]),
    (_tips([], 2, 25, own_framegen=True, fitted=["The game's frame generation"]), ["Only about 25 FPS are real"]),
    (_tips([], 3, 25, own_framegen=True, fitted=["The game's frame generation"]), ["Set the game's frame generation to 2x"]),
    (_tips([{**MAKO, "flow_scale": .5, "light": True}], 2, 60), ["raise Flow Scale from 50% to 80% and choose a quality mode", "in MAKO"]),
    (_tips([{**MAKO, "light": True}], 2, 60), ["choose a quality mode"]),
    (_tips([MAKO, LSFG], 0, 0), ["MAKO and LSFG-VK both add frames"]),
    (_tips([LSFG], 0, 0, own_framegen=True, fitted=["LSFG-VK", "The game's frame generation"]), ["LSFG-VK and the game itself both add frames"]),
    (_tips([MAKO], 0, 0, fitted=[]), ["MAKO came after AutoOpt chose the settings"]),
])
def test_tips(tips, parts):
    assert len(tips) == 1 and all(part in tips[0] for part in parts)


def test_frame_generation_is_not_talked_down_on_a_fast_screen():
    assert "without frame generation" not in _tips([MAKO], 2, 30, screen=90)[0]


@pytest.mark.parametrize("tips", [
    _tips([MAKO], 2, 60), _tips([MAKO], 2, 41), _tips([{**MAKO, "flow_scale": .7}], 2, 60), _tips([MAKO], 0, 20), _tips([MAKO], 2, 0),
    _tips([], 1, 20), _tips([{**MAKO, "active": False}, LSFG], 2, 60), _tips([MAKO, {**MAKO, "id": "multiframegen", "name": "M"}], 2, 60),
    _tips([], 2, 60, own_framegen=True, fitted=["The game's frame generation"])])
def test_no_tip_without_a_reason(tips):
    assert tips == []


# ---------------------------------------------------------------- the whole way


def test_play_tests_count_real_frames(rig, play):  # noqa: F811
    path = rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))
    before = path.read_bytes()

    async def go():
        await optimized(rig)
        rig.web.routes["googleapis"] = gemini([])
        record = await watched(play, 20)  # 50 FPS on screen
        assert record["test"] == "Play test: 25 real FPS on average, the goal is 45. AutoOpt found nothing better to change."
        assert record["picture"][0].startswith("Only about 25 FPS are real")
        request = rig.asked[-1]["json_body"]["input"]
        assert "25 FPS average" in request and "frame generation showed 2 times as many" in request
        assert rig.engine.state()["games"][0]["picture"]
        path.write_text(_profile("multiplier = 3"))  # changed in MAKO: the old frames were counted differently
        assert (await watched(play, 20))["test"] == ""
        assert "Set MAKO to 2x" in (await watched(play, 20))["picture"][0]
        path.write_text(_profile("adaptive = true"))
        for _ in range(2):
            record = await watched(play, 20)
        assert (record["test"], record["picture"]) == ("", [])  # unknown is not guessed
        path.write_bytes(before)

    asyncio.run(go())


@pytest.mark.parametrize("ms, goal", [(8, "Goal reached."), (11.1, "Goal reached.")])
def test_spare_speed_is_left_to_the_frame_generator(rig, play, ms, goal):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))

    async def go():
        await optimized(rig)
        assert (await watched(play, ms))["test"].endswith(goal)

    asyncio.run(go())
    assert len(rig.asked) == 1


def test_frame_generation_that_came_later_is_noticed(rig, play):  # noqa: F811
    async def go():
        await optimized(rig)
        config = rig.world.config
        config.write_bytes(config.read_bytes().replace(b"Generation=False", b"Generation=True"))  # in the game's own menu
        record = await watched(play, 10)
        assert record["picture"] == ["The game's frame generation came after AutoOpt chose the settings. Press Optimize Now, so that they fit together."]
        await optimized(rig)
        assert b"bMotionBlur=False" in config.read_bytes() and b"bFrameGeneration=True" in config.read_bytes()
        assert rig.engine.store.games[APPID]["picture"] == []
        assert (await watched(play, 10))["picture"] == []
        rig.world.write(rig.world.home / LSFG_FILE, _profile("multiplier = 2"))
        assert any("LSFG-VK and the game itself both add frames" in tip for tip in (await watched(play, 10))["picture"])
        assert (await rig.engine.restore(APPID))["ok"]
        assert rig.engine.store.games[APPID]["picture"] == []

    asyncio.run(go())


def test_games_from_an_older_version_get_no_false_alarm(rig, play):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))

    async def go():
        await optimized(rig)
        del rig.engine.store.games[APPID]["fitted"]
        assert (await watched(play, 10))["picture"] == []

    asyncio.run(go())


def test_the_games_own_generated_frames_are_not_counted(rig, play):  # noqa: F811
    rig.world.config.write_bytes(ON.encode())

    async def go():
        await optimized(rig)
        rig.web.routes["googleapis"] = gemini([])
        assert (await watched(play, 20))["test"].startswith("Play test: 25 real FPS on average, the goal is 45.")
        assert "own frame generation is on" in rig.asked[-1]["json_body"]["input"]

    asyncio.run(go())


def test_two_generators_make_the_real_frames_unknown(rig, play):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))

    async def go():
        await optimized(rig)
        config = rig.world.config
        config.write_bytes(config.read_bytes().replace(b"Generation=False", b"Generation=True"))
        for _ in range(2):
            record = await watched(play, 20)
        assert record["test"] == "" and any("MAKO and the game itself both" in tip for tip in record["picture"])

    asyncio.run(go())
    assert len(rig.asked) == 1


def test_a_frame_limit_with_generated_frames_is_the_players_choice(rig, play, load):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("multiplier = 2"))
    rig.hardware.update(model="generic", name="PC", refresh_hz=144)
    load["value"], play.even = 40, True

    async def go():
        await optimized(rig)
        assert not (await watched(play, 16.7))["test"]
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        request = rig.asked[-1]["json_body"]["input"]
        assert "PLAY TEST" in request and prompt._TEST_ADVICE["good"] in request

    asyncio.run(go())


def test_advice_also_remembers_what_it_was_made_for(rig, world):  # noqa: F811
    world.write(world.home / MAKO_FILE, _profile("multiplier = 2"))
    world.config.unlink()
    world.engine_ini.unlink()
    rig.web.routes["googleapis"] = advice([TIP])

    async def go():
        await rig.engine._refresh()
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()
        record = rig.engine.store.games[APPID]
        assert record["status"] == "advice" and record["fitted"] == ["MAKO"]

    asyncio.run(go())
