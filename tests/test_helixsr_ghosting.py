"""Why HelixSR ghosts where other tools do not. The causes are those in its own release notes and settings files."""
import pytest
from test_any_tool import EXE
from test_clarity import MAKO, _tips
from test_helixsr import INI, INSIDE

OLD, NEW = b"MZ fg: HelixSR frame generation %s", b"MZ fg: SceneChange = off: fast camera motion is not taken for a camera cut"
HELIX = {"id": "optiscaler", "name": "HelixSR Scaler (OptiScaler)", "active": True, "frame_gen": True, "upscaler": True, "fg_input": "nvngxfg",
         "uses": "HelixSR frame generation", "swaps": True, "helix_fg": "new", "reuse": ""}
UPDATE, HALO, EXACT = "older than 3.4.1", "let MAKO make the frames", "Set DeepReuse to exact"


def _scaler(world, source="nvngxfg", dll=NEW, output="auto"):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format(source) + f"FGOutput={output}\n")
    path = world.write(world.install / INSIDE / "nvngx_dlssg.dll", "")
    path.write_bytes(dll)
    return world.stack()["optiscaler"]


@pytest.mark.parametrize("dll, made", [(OLD, "old"), (NEW, "new")])
def test_the_dll_tells_which_frame_generation_it_is(world, dll, made):
    world.write(world.install / INSIDE / "helixsr.ini", "[DlssFrameGeneration]\nSceneChange = on\n" if made == "old" else "")  # left behind
    assert _scaler(world, dll=dll)["helix_fg"] == made


def test_an_older_copy_beside_the_new_one_does_not_matter(world):
    world.write(world.install / EXE / "OptiScaler/custom/HelixSR-Old/dlssg/nvngx_dlssg.dll", "MZ")  # read after HelixSR-FG
    assert _scaler(world)["helix_fg"] == "new"


def test_without_its_dll_it_counts_as_old(world):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format("nvngxfg"))
    assert world.stack()["optiscaler"]["helix_fg"] == "old"


@pytest.mark.parametrize("source, output, ours", [
    ("nvngxfg", "auto", True), ("upscaler", "dlssg", True), ("upscaler", "xefg", False), ("fsrfg", "fsrfg", False), ("auto", "dlssg", False)])
def test_other_frame_generation_inside_its_scaler_is_not_blamed_on_it(world, source, output, ours):
    """HelixSR Scaler comes with FGNvngxReplacement=HelixSR-FG, which does nothing unless one of the two needs it."""
    tool = _scaler(world, source, output=output)
    assert ("helix_fg" in tool) is ours and ("HelixSR" in tool["uses"]) is ours


@pytest.mark.parametrize("path, text, reuse", [
    ("OptiScaler.ini", "[HelixSR]\nDeepReuse=1:2\n", "1:2"),
    ("OptiScaler.ini", "[HelixSR]\nDeepReuse=auto\n", ""),
    ("HelixSR/helixsr.ini", "[Upscaling]\nDeepReuse = 1:4\n", "1:4"),
    ("HelixSR/helixsr.ini", "[Network]\nDeepReuse = Exact\n", ""),
    ("OptiScaler/custom/HLX FSR 4 Full/ffx/hlx_fsr4.ini", "[HLX]\nDeepReuse = 1:2\n", "1:2"),
    ("OptiScaler/custom/HLX FSR 4 Full/ffx/hlx_fsr4.ini", "; DeepReuse: 1:2\n[HLX]\nDeepReuse = exact\n", "")])
def test_deep_reuse_is_found_wherever_it_is_set(world, path, text, reuse):
    world.write(world.install / EXE / "OptiScaler.ini", INI.format("auto"))
    world.write(world.install / EXE / path, text)
    assert world.stack()["optiscaler"]["reuse"] == reuse


def test_helixsr_without_optiscaler(world):
    world.write(world.install / EXE / "HelixSR/helixsr-install.json", "{}")
    world.write(world.install / EXE / "HelixSR/helixsr.ini", "[Upscaling]\nDeepReuse = 1:4\n")
    tool = world.stack()["helixsr"]
    assert tool["reuse"] == "1:4" and "helix_fg" not in tool
    world.write(world.install / EXE / "helixsr-fg/x.dll", "MZ")
    assert world.stack()["helixsr"]["helix_fg"] == "old"


def test_plain_optiscaler_knows_nothing_of_it(world):
    world.write(world.install / EXE / "OptiScaler.ini", "[FrameGen]\nFGInput=upscaler\n")
    assert not {"helix_fg", "reuse"} & set(world.stack()["optiscaler"])


def _kinds(tips):
    return [next((kind for kind in (UPDATE, HALO, EXACT, "Set it to 2x", "Only about") if kind in tip), tip) for tip in tips]


@pytest.mark.parametrize("change, multiplier, average, kinds", [
    ({}, 2, 60, [HALO]),
    ({}, 2, 0, [HALO]),  # known before the first play test
    ({"helix_fg": "old"}, 2, 60, [UPDATE, HALO]),
    ({}, 4, 60, ["Set it to 2x", HALO]),
    ({}, 4, 0, ["Set it to 2x", HALO]),
    ({}, 4, 30, [HALO, "Only about"]),  # that one names 2x already
    ({"reuse": "1:2"}, 2, 60, [EXACT, HALO]),
    ({"reuse": "1:2", "frame_gen": False}, 1, 60, [EXACT]),  # only the upscaler
    ({"reuse": "1:2", "active": False}, 1, 60, []),
    ({}, 1, 60, []),
    ({"frame_gen": False}, 2, 60, [])])
def test_what_the_player_is_told(change, multiplier, average, kinds):
    assert _kinds(_tips([{**HELIX, **change}], multiplier, average)) == kinds


@pytest.mark.parametrize("reuse, often", [("1:2", "second"), ("1:4", "fourth")])
def test_how_often_the_network_runs(reuse, often):
    assert f"only every {often} frame (DeepReuse {reuse})" in _tips([{**HELIX, "reuse": reuse}], 1, 60)[0]


def test_numbers_and_mako():
    assert "HelixSR makes 3 frames between two real ones" in _tips([HELIX], 4, 60)[0]
    assert "(a free Decky plugin)" in _tips([HELIX], 2, 60)[0]
    assert "Decky plugin" not in _tips([HELIX, {**MAKO, "active": False}], 2, 60)[0]  # it is installed


def test_mako_on_top_of_helixsrs_frames_is_the_first_thing_to_fix():
    tips = _tips([HELIX, MAKO], 2, 60, own_framegen=True)
    assert "both add frames" in tips[-1] and HALO not in " ".join(tips)


def test_helixsr_for_the_picture_and_mako_for_the_frames_needs_no_tip():
    assert _tips([{**HELIX, "frame_gen": False, "fg_input": "", "uses": ""}, MAKO], 2, 60) == []
