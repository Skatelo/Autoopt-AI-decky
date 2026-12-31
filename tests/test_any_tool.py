"""Any upscaler and any frame generator: recognized by what it does to the game, not only by its name."""
import asyncio
import dataclasses

import pytest
from conftest import APPID, USER_SETTINGS
from test_clarity import LSFG, MAKO, MAKO_FILE, _patched, _profile, _tips
from test_engine import play, rig  # noqa: F401
from test_patcher import edit
from test_predict import optimized, watched  # noqa: F401

from autoopt import clarity, detector, patcher, prompt
from autoopt.patcher import Context, patch_text

EXE = "Game/Binaries/Win64"
ANR_INI = "; ANR\nsr = {}\nrr = {}\nfg = {}\nauto_dumps = 1\n\n; FG settings\nmax_generated = 5\n"
ANR_ON = r'WINEDLLOVERRIDES=\"_nvngx=n\" %command%'
LAYER = """{"file_format_version": "1.2.1", "layer": {"name": "VK_LAYER_new_tool", "description": "%s", "enable_environment": {"NEW_TOOL": "1"}}}"""


def anr(world, sr=1, rr=1, fg=1):
    world.write(world.install / EXE / "_nvngx.dll", "MZ")
    return world.write(world.install / EXE / "anr/anr.ini", ANR_INI.format(sr, rr, fg))


# ---------------------------------------------------------------- Apex Neural Rendering


def test_anr_is_recognized_and_left_alone(world):
    path = anr(world)
    before = path.read_bytes()
    assert not world.stack()["anr"]["active"]  # Proton loads its own file until the launch options say otherwise
    world.launch_options(ANR_ON)
    stack = world.stack()
    assert set(stack) == {"anr"}
    tool = stack["anr"]
    assert (tool["name"], tool["active"], tool["frame_gen"], tool["upscaler"]) == ("Apex Neural Rendering", True, True, True)
    assert not any("anr" in config.relative.lower() for config in world.scan().configs) and path.read_bytes() == before


@pytest.mark.parametrize("tasks, active, frames, scales", [
    ((1, 1, 0), True, False, True), ((0, 0, 1), True, True, False), ((0, 1, 0), True, False, True), ((0, 0, 0), False, False, False)])
def test_the_tasks_of_anr_are_read(world, tasks, active, frames, scales):
    anr(world, *tasks)
    world.launch_options(ANR_ON)
    tool = world.stack()["anr"]
    assert (tool["active"], tool["frame_gen"], tool["upscaler"], tool["swaps"]) == (active, frames, scales, scales)


def test_anr_keeps_the_dlss_and_frame_generation_it_takes_over(world):
    anr(world)
    world.launch_options(ANR_ON)
    context = Context(stack=list(world.stack().values()), own_framegen=True)
    text = "FrameGeneration=1\nDLSS=1\nMotionBlur=1\nFilmGrain=1\n"
    result = patch_text(text, "a.ini", [edit("FrameGeneration", "0"), edit("DLSS", "0")], context)
    assert result.text == "FrameGeneration=1\nDLSS=1\nMotionBlur=0\nFilmGrain=0\n"
    assert {item["why"].split(" needs")[0] for item in result.rejected} == {"Apex Neural Rendering"}
    rules = " ".join(prompt.stack_rules(context))
    assert rules.count("Apex Neural Rendering takes its place") == 2 and "Turn OFF in-game frame" not in rules


# ---------------------------------------------------------------- OptiScaler and what runs inside it


@pytest.mark.parametrize("text, uses, frames", [
    ("[Upscalers]\nDx12Upscaler=Apex Neural Rendering\n[FrameGen]\nEnabled=auto\nFGInput=nvngxfg\nFGNvngxReplacement=Apex Neural Rendering\n",
     "Apex Neural Rendering", True),
    ("[Upscalers]\nDx12Upscaler=Some New Upscaler ; mine\n[FrameGen]\nFGInput=nofg\nFGNvngxReplacement=Other\n", "Some New Upscaler", False),
    ("[Upscalers]\nDx11Upscaler=xess\nDx12Upscaler=ffx\nVulkanUpscaler=auto\n", "FSR 3/4 + XeSS", False),
    ("[Upscalers]\nDx11Upscaler=fsr31_12\nVulkanUpscaler=fsr31\n", "FSR 3", False),
    ("[Upscalers]\nDx12Upscaler=auto\n[FrameGen]\nEnabled=false\nFGInput=dlssg\n", "", False)])
def test_what_optiscaler_works_with(world, text, uses, frames):
    world.write(world.install / EXE / "OptiScaler.ini", text)
    world.write(world.install / EXE / "nvngx.dll", "MZ")
    world.write(world.install / EXE / "OptiScaler/custom/x/helixsr.dll", "MZ")
    stack = world.stack()
    assert set(stack) == {"optiscaler"} and (stack["optiscaler"]["uses"], stack["optiscaler"]["frame_gen"]) == (uses, frames)


def test_replacing_the_games_frame_generation_is_not_a_second_generator():
    opti = {**MAKO, "id": "optiscaler", "name": "OptiScaler", "fg_input": "dlssg"}
    fitted = ["OptiScaler", "The game's frame generation"]
    assert _tips([opti], 0, 0, own_framegen=True, fitted=fitted) == []
    both = _tips([opti, LSFG], 0, 0, own_framegen=True, fitted=[*fitted, "LSFG-VK"])
    assert len(both) == 1 and "LSFG-VK and OptiScaler both add frames" in both[0]
    assert "both add frames" in _tips([{**opti, "fg_input": "upscaler"}], 0, 0, own_framegen=True, fitted=fitted)[0]


def test_smearing_text_has_a_known_cause(world):
    ini = world.write(world.install / EXE / "OptiScaler.ini", "[FrameGen]\nFGInput=upscaler\n[OptiFG]\nHUDFix=auto\n")
    tool = world.stack()["optiscaler"]
    assert "Turn HUDFix on" in _tips([tool], 0, 0)[0]
    ini.write_text(ini.read_text().replace("HUDFix=auto", "HUDFix=true"))
    assert _tips([world.stack()["optiscaler"]], 0, 0) == []
    ini.write_text("[FrameGen]\nFGInput=dlssg\n")
    assert "hudfix" not in world.stack()["optiscaler"]


# ---------------------------------------------------------------- others


@pytest.mark.parametrize("file, ident, frames, scales", [
    ("dlss-enabler-upscaler.dll", "dlss-enabler", True, True), ("dlssg_to_fsr3_amd_is_better.dll", "dlssg-to-fsr3", True, False),
    ("helixsr.dll", "helixsr", False, True), ("nvngx.dll", "nvngx", False, True)])
def test_files_that_replace_the_games_own(world, file, ident, frames, scales):
    world.write(world.install / EXE / file, "MZ")
    stack = world.stack()
    tool = stack[ident]
    assert len(stack) == 1 and tool["active"] and (tool["frame_gen"], tool["upscaler"]) == (frames, scales)
    context = Context(stack=[tool])
    assert bool(context.framegen_is_input) is frames and bool(context.upscaler_is_input) is scales and not context.external_framegen


def test_the_games_own_dlss_files_are_not_a_tool(world):
    for name in ("nvngx_dlss.dll", "nvngx_dlssg.dll", "amd_fidelityfx_dx12.dll", "libxess.dll", "libxess_fg.dll", "sl.interposer.dll"):
        world.write(world.install / EXE / name, "MZ")
    assert world.stack() == {}
    assert {"FSR 3.1 or newer", "XeSS", "XeSS frame generation"} <= world.scan().features


def test_fsr4_files_count_once_they_are_loaded(world):
    world.write(world.install / EXE / "amdxcffx64.dll", "MZ")
    assert not world.stack()["fsr4"]["active"]
    world.launch_options(r'WINEDLLOVERRIDES=\"amdxc64=n,b\" %command%')
    assert world.stack()["fsr4"]["active"] and world.stack()["fsr4"]["swaps"]


@pytest.mark.parametrize("options, names", [
    ("PROTON_FSR4_UPGRADE=1 %command%", {"FSR 4 (Proton)"}), ("PROTON_FSR4_UPGRADE=4.1.1 FSR4_UPGRADE=1 %command%", {"FSR 4 (Proton)"}),
    ("PROTON_FSR5_UPGRADE=1 %command%", {"FSR 5 (Proton)"}), ("PROTON_FSR4_UPGRADE=0 %command%", set()),
    ("PROTON_DLSS_UPGRADE=1 PROTON_XESS_UPGRADE=1 %command%", {"Newer DLSS (Proton)", "Newer XeSS (Proton)"})])
def test_a_newer_upscaler_from_proton(world, options, names):
    world.launch_options(options)
    stack = list(world.stack().values())
    assert {item["name"] for item in stack} == names and not clarity.generators(stack)
    context = Context(stack=stack)
    assert not context.layered and _patched("VSync=1\nMotionBlur=1\n", stack=stack) == "VSync=1\nMotionBlur=1\n"  # still the game's own
    assert bool(patch_text("FSR=1\n", "a.ini", [edit("FSR", "0")], context).rejected) is bool(names)
    assert any("takes its place" in rule for rule in prompt.stack_rules(context)) is bool(names)


@pytest.mark.parametrize("about, frames, scales", [("Frame generation layer", True, False), ("Spatial upscaler", False, True), ("Overlay", None, None)])
def test_an_unknown_vulkan_layer(world, about, frames, scales):
    world.write(world.home / ".local/share/vulkan/implicit_layer.d/new.json", LAYER % about)
    world.write(world.home / ".local/share/vulkan/explicit_layer.d/bad.json", '{"layer": [1]}')
    if frames is None:
        assert world.stack() == {}
        return
    tool = world.stack()["layer-VK_LAYER_new_tool"]
    assert (tool["name"], tool["active"], tool["frame_gen"], tool["upscaler"]) == (about, False, frames, scales)
    for options in ("NEW_TOOL=1 %command%", "VK_INSTANCE_LAYERS=VK_LAYER_a:VK_LAYER_new_tool %command%"):
        world.launch_options(options)
        assert world.stack()["layer-VK_LAYER_new_tool"]["active"]
    assert Context(stack=[world.stack()["layer-VK_LAYER_new_tool"]]).external_framegen is frames


def test_layers_of_known_tools_are_not_listed_twice(world):
    world.write(world.home / ".local/share/vulkan/implicit_layer.d/VkLayer_LSFGVK.json", LAYER % "Lossless Scaling frame generation, lsfg")
    assert world.stack() == {}


@pytest.mark.parametrize("line, on", [
    ("FSR3FrameInterpolation=1", True), ("FFXFrameInterpolation=1", True), ("XeSSFG=1", True), ("EnableMFG=1", True), ("FluidMotionFrames=1", True),
    ("FSR4FG=1", True), ("FrameDoubling=1", True), ("FSR4=1", False), ("XeSS=1", False)])
def test_names_of_frame_generation(line, on):
    assert any(map(patcher.framegen_on, patcher.read_entries(line + "\n", "a.ini"))) is on


@pytest.mark.parametrize("name", ["DLSS", "FSR4", "XeSS", "XeSuperSampling", "TSR", "ANR", "NeuralRendering", "SuperResolution", "UpscalingMethod"])
def test_names_of_upscalers(name):
    tool = {**MAKO, "frame_gen": False, "swaps": True}
    assert patch_text(f"{name}=1\n", "a.ini", [edit(name, "0")], Context(stack=[tool])).rejected


# ---------------------------------------------------------------- a tool nobody can see


def test_the_player_can_tell_about_any_other_tool(rig, play):  # noqa: F811
    async def go():
        assert not (await rig.engine.set_framegen(APPID, 2))["ok"]  # not optimized yet
        await optimized(rig)
        await watched(play, 20)
        for wrong in (-1, 7):
            assert not (await rig.engine.set_framegen(APPID, wrong))["ok"]
        assert (await rig.engine.set_framegen(APPID, 3))["ok"]
        record = rig.engine.store.games[APPID]
        assert (record["fps"], record["test"]) == ({}, "") and record["stack"][-1]["name"] == "Another frame generator"
        assert any("came after AutoOpt chose the settings" in tip for tip in record["picture"])
        await optimized(rig)
        assert "Turn OFF in-game frame generation" in rig.asked[-1]["json_body"]["input"]
        assert (await watched(play, 20))["test"].startswith("Play test: 17 real FPS")
        assert (await rig.engine.set_framegen(APPID, 0))["ok"]
        assert record["stack"] == [] and rig.engine._multiplier(record) == 1

    asyncio.run(go())


def test_the_choice_of_the_player_counts_more_than_what_was_found(rig, play):  # noqa: F811
    rig.world.write(rig.world.home / MAKO_FILE, _profile("adaptive = true"))

    async def go():
        await optimized(rig)
        assert (await watched(play, 20))["test"] == ""  # unknown is not guessed
        await rig.engine.set_framegen(APPID, 2)
        record = rig.engine.store.games[APPID]
        assert [item["id"] for item in record["stack"]] == ["mako"]  # not a second one
        assert (await watched(play, 20))["test"].startswith("Play test: 25 real FPS")
        await rig.engine.set_framegen(APPID, 1)
        assert (await watched(play, 20))["test"].startswith("Play test: 50 FPS")

    asyncio.run(go())


def test_the_games_own_generator_is_the_one_the_player_means(rig, play):  # noqa: F811
    rig.world.config.write_bytes(USER_SETTINGS.replace("Generation=False", "Generation=True").encode())

    async def go():
        await optimized(rig)
        await rig.engine.set_framegen(APPID, 4)
        record = rig.engine.store.games[APPID]
        assert record["stack"] == [] and rig.engine._multiplier(record) == 4

    asyncio.run(go())


# ---------------------------------------------------------------- corner cases


def _stack(world, game):
    return detector.detect_stack(world.home, world.decky, world.steam, game, world.scan())


def test_games_from_other_launchers_do_not_show_their_wine_settings(world):
    anr(world)
    game = dataclasses.replace(world.game(), shortcut=True, options="")
    assert [item["active"] for item in _stack(world, game)] == [True]


def test_settings_that_an_uninstalled_anr_left_behind(world):
    anr(world)
    (world.install / EXE / "_nvngx.dll").unlink()
    world.launch_options(ANR_ON)
    assert world.stack() == {}


def test_the_optiscaler_that_generates_frames_is_the_one_that_counts(world):
    world.write(world.install / "A/OptiScaler.ini", "[FrameGen]\nFGInput=nofg\n")
    world.write(world.install / "B/OptiScaler.ini", "[FrameGen]\nFGInput=dlssg\n")
    assert world.stack()["optiscaler"]["fg_input"] == "dlssg"


def test_proton_upgrades_are_the_games_own_and_listed_once(world):
    world.launch_options("PROTON_FSR4_UPGRADE=1 FSR4_UPGRADE=1 %command%")
    stack = _stack(world, world.game())
    assert len(stack) == 1 and clarity.in_use({"stack": stack}) == []


def test_only_one_generator_stays_if_two_tools_generate(world):
    anr(world)
    world.launch_options(ANR_ON)
    context = Context(stack=[*world.stack().values(), LSFG])
    assert not context.framegen_is_input and patch_text("FrameGeneration=1\n", "a.ini", [], context).text == "FrameGeneration=0\n"
    off = [{**item, "active": False} for item in context.stack]
    assert not Context(stack=off).upscaler_is_input and not Context(stack=off).framegen_is_input


def test_the_ai_learns_what_optiscaler_runs(rig):  # noqa: F811
    rig.world.write(rig.world.install / EXE / "OptiScaler.ini", "[Upscalers]\nDx12Upscaler=Apex Neural Rendering\n")
    asyncio.run(optimized(rig))
    assert '"uses": "Apex Neural Rendering"' in rig.asked[-1]["json_body"]["input"]


def test_choosing_the_same_again_keeps_the_measurement(rig, play):  # noqa: F811
    async def go():
        await optimized(rig)
        await rig.engine.set_framegen(APPID, 1)
        record = rig.engine.store.games[APPID]
        assert record["stack"] == [] and not rig.engine._generated(record)
        assert (await watched(play, 20))["fps"]
        await rig.engine.set_framegen(APPID, 1)
        assert record["fps"] and record["test"]
        record["stack"] = [{**MAKO}]
        assert not rig.engine._generated(record)  # the player says it is off

    asyncio.run(go())
