import json
import os
import stat

import pytest
from conftest import APPID, USER_SETTINGS

from autoopt import detector, patcher
from autoopt.patcher import Context, PatchError, PlanError, patch_text

MAKO = {"id": "mako", "active": True, "frame_gen": True, "upscaler": True, "fg_input": ""}
OPTI = {"id": "optiscaler", "name": "OptiScaler", "active": True, "frame_gen": False, "upscaler": True, "fg_input": "", "swaps": True}


def edit(key, value, section="", file="f"):
    return {"file": file, "section": section, "key": key, "value": value, "reason": "r"}


def plan(**changes):
    return json.dumps({"edits": [edit("a", "1")], "summary": "s", "sources": ["a.com"], **changes})


# ---------------------------------------------------------------- strict JSON


def test_plan_accepts_only_the_expected_json():
    assert patcher.parse_plan(plan())["edits"][0]["key"] == "a"
    assert patcher.parse_plan(f"```json\n{plan()}\n```")["sources"] == ["a.com"]
    for bad in ("Sure! Here you go: " + plan(), "[]", "{}", plan(edits=[1]), plan(edits=[edit("", "1")]),
                plan(edits=[edit("a", None)]), plan(edits=[edit("a", "1")] * 81), "{" * 100_000):
        with pytest.raises(PlanError):
            patcher.parse_plan(bad)


# ---------------------------------------------------------------- targeted edits


def test_ini_edit_changes_only_the_value():
    result = patch_text(USER_SETTINGS, "GameUserSettings.ini", [edit("sg.ShadowQuality", "1", "ScalabilityGroups")], Context())
    assert result.text == USER_SETTINGS.replace("ShadowQuality=3", "ShadowQuality=1")
    assert result.applied[0]["old"] == "3" and not result.rejected


@pytest.mark.parametrize(
    "line, expected",
    [
        ('Shadows = "High"   ; note', 'Shadows = "Low"   ; note'),
        ("shadows=high", "shadows=low"),
        ("  Shadows\t=\tHigh", "  Shadows\t=\tLow"),
        ("SHADOWS=HIGH,", "SHADOWS=LOW,"),
    ],
)
def test_formatting_and_case_survive(line, expected):
    assert patch_text(line + "\n", "a.ini", [edit("shadows", "Low")], Context()).text == expected + "\n"


def test_quake_style_cfg():
    text = 'seta r_shadows "2" // x\nbind w "+forward"\n'
    assert patch_text(text, "a.cfg", [edit("r_shadows", "1")], Context()).text == text.replace('"2"', '"1"')


@pytest.mark.parametrize("old, new, expected", [
    ("True", "false", "False"), ("1", "false", "0"), ("on", "0", "off"), ("1.000000", "2", "2.000000"), ("3", "2.0", "2"),
])
def test_values_keep_their_type(old, new, expected):
    assert patch_text(f"Shadow={old}\n", "a.ini", [edit("Shadow", new)], Context()).text == f"Shadow={expected}\n"


@pytest.mark.parametrize("old, new", [("3", "high"), ("3", "1.5"), ("True", "maybe"), ("High", "a\nb=1"), ("High", 'x"'), ("", "1")])
def test_wrong_types_and_injection_are_rejected(old, new):
    result = patch_text(f"Shadow={old}\n", "a.ini", [edit("Shadow", new)], Context())
    assert result.text == f"Shadow={old}\n" and result.rejected


def test_ambiguous_and_unknown_keys_are_rejected():
    result = patch_text("[a]\nx=1\n[b]\nx=1\n", "a.ini", [edit("x", "2"), edit("nope", "2")], Context())
    assert [item["why"] for item in result.rejected] == ["setting appears more than once", "setting does not exist in this file"]


@pytest.mark.parametrize("key", ["ResolutionSizeX", "FullscreenMode", "WindowWidth", "PlayerName", "Language", "MouseSensitivity", "ApiToken", "SteamID",
                                 "Difficulty", "FOV", "r.Tonemapper.GrainQuantization", "ShowSubtitles", "HUDScale", "PreferredDisplay", "NickName"])
def test_off_limits_settings(key):
    assert patch_text(f"{key}=1\n", "a.ini", [edit(key, "2")], Context()).rejected[0]["why"] == "this setting is off limits"


def test_json_edit_preserves_layout():
    text = '{\n\t"gfx": {"shadow": 3,  "bloom": true, "tex": "High"},\n\t"n": [1, {"fog": 2.5}]\n}\n'
    edits = [edit("shadow", "1", "/gfx"), edit("bloom", "false", "/gfx"), edit("tex", "Ultra", "/gfx"), edit("fog", "0", "/n/1")]
    result = patch_text(text, "config.json", edits, Context())
    expected = text.replace("3,", "1,").replace("true", "false").replace("High", "Ultra").replace("2.5", "0.0")
    assert result.text == expected and not result.rejected


def test_json_option_lists_are_respected_and_index_follows():
    text = json.dumps({"options": [{"name": "MotionBlur", "value": "High", "index": 1, "values": ["Off", "High"]}]})
    bad = patch_text(text, "a.json", [edit("value", "Medium", "/options/0")], Context())
    assert bad.text == text and bad.rejected[0]["why"] == "not one of the listed options"
    option = json.loads(patch_text(text, "a.json", [], Context(stack=[MAKO])).text)["options"][0]
    assert (option["value"], option["index"]) == ("Off", 0)


def test_unreadable_json_is_refused():
    with pytest.raises(PatchError):
        patch_text('{"a": 1, // no\n}', "a.json", [], Context())


@pytest.mark.parametrize("data", [
    "Shadow=é\r\n".encode("utf-16"), b"\xef\xbb\xbfa=1\n", "a=é\n".encode("latin-1"), "a=é\n".encode(),
])
def test_encodings_round_trip(data):
    text, encoding, bom = patcher.decode(data)
    assert bom + text.encode(encoding) == data


def test_binary_files_are_refused():
    with pytest.raises(PatchError):
        patcher.decode(b"a=1\0\1")


# ---------------------------------------------------------------- Unreal Engine.ini


def test_unreal_variables_are_added_without_touching_the_rest():
    text = "[Core.System]\r\nPaths=a\r\n\r\n[SystemSettings]\r\nr.A=1\r\n\r\n[Other]\r\nx=1\r\n"
    edits = [edit("r.VolumetricFog", "0", "SystemSettings"), edit("r.Shaders.Optimize", "1", "ConsoleVariables")]
    result = patch_text(text, "Engine.ini", edits, Context(), unreal=True)
    assert result.text == text.replace("r.A=1\r\n", "r.A=1\r\nr.VolumetricFog=0\r\n") + "\r\n[ConsoleVariables]\r\nr.Shaders.Optimize=1\r\n"
    assert all(item["old"] is None for item in result.applied)


def test_unreal_additions_are_limited():
    edits = [
        edit("r.Fog", "0", "Core.System"), edit("Exec", "1", "SystemSettings"), edit("r.Fog", "x", "SystemSettings"),
        edit("r.Streaming.PoolSize", "9000", "SystemSettings"),
    ]
    assert len(patch_text("", "Engine.ini", edits, Context(), unreal=True).rejected) == 4
    assert patch_text("", "Engine.ini", [edit("r.Fog", "0", "SystemSettings")], Context()).rejected
    locked = Context(allow_new_keys=False)
    assert patch_text("", "Engine.ini", [edit("r.Fog", "0", "SystemSettings")], locked, unreal=True).rejected


# ---------------------------------------------------------------- good neighbour rules


CONFLICTS = "bMotionBlur=True\nFilmGrain=1\nChromaticAberration=on\nDepthOfField=1\nVSync=1\nFrameGeneration=1\nDisableMotionBlur=0\n"


def test_conflicting_effects_are_forced_off_even_if_the_ai_says_nothing():
    text = patch_text(CONFLICTS, "a.ini", [], Context(stack=[MAKO])).text
    assert text == "bMotionBlur=False\nFilmGrain=0\nChromaticAberration=off\nDepthOfField=0\nVSync=0\nFrameGeneration=0\nDisableMotionBlur=1\n"


def test_ai_cannot_turn_conflicting_effects_on():
    edits = [edit("MotionBlur", "1"), edit("VSync", "1"), edit("FrameGeneration", "1")]
    text = "MotionBlur=0\nVSync=0\nFrameGeneration=0\n"
    result = patch_text(text, "a.ini", edits, Context(stack=[MAKO]))
    assert result.text == text and len(result.rejected) == 3


def test_nothing_is_forced_without_a_stack():
    assert patch_text(CONFLICTS, "a.ini", [], Context()).text == CONFLICTS


def test_optiscaler_keeps_the_inputs_it_needs():
    fg = Context(stack=[{**OPTI, "frame_gen": True, "fg_input": "dlssg"}])
    result = patch_text("FrameGeneration=1\nDLSS=1\n", "a.ini", [edit("FrameGeneration", "0"), edit("DLSS", "0")], fg)
    assert result.text == "FrameGeneration=1\nDLSS=1\n" and len(result.rejected) == 2


@pytest.mark.parametrize("value, allowed", [("30", False), ("89", False), ("90", True), ("0", True)])
def test_no_fps_cap_below_the_refresh_rate(value, allowed):
    result = patch_text("FrameRateLimit=120\n", "a.ini", [edit("FrameRateLimit", value)], Context(refresh_hz=90))
    assert bool(result.applied) is allowed


# ---------------------------------------------------------------- backup, commit, restore


def change(world, new: bytes):
    config = detector.ConfigFile("prefix", world.user, str(world.config.relative_to(world.user)))
    return patcher.Change(config, world.config.read_bytes(), new)


def roots(world):
    return detector.config_roots(world.game(), world.steam, world.home)


def test_backup_keeps_the_first_original_and_restores_it(world, tmp_path):
    backups = patcher.Backups(tmp_path / "backups")
    world.config.chmod(0o640)
    first = change(world, b"one")
    patcher.commit(APPID, [first], backups)
    patcher.commit(APPID, [change(world, b"two")], backups)
    stored = tmp_path / "backups" / APPID / first.config.id
    assert stored.read_bytes() == USER_SETTINGS.encode()
    assert world.config.read_bytes() == b"two"
    assert backups.restore(APPID, roots(world)) == ([first.config.id], [])
    assert world.config.read_bytes() == USER_SETTINGS.encode()
    assert stat.S_IMODE(world.config.stat().st_mode) == 0o640


def test_failed_write_rolls_every_file_back(world, tmp_path, monkeypatch):
    configs = {c.path: c for c in world.scan().configs}
    changes = [patcher.Change(configs[p], p.read_bytes(), b"new") for p in (world.config, world.engine_ini)]
    real = patcher.atomic_write

    def flaky(path, data, mode=0o600):
        if path == world.engine_ini and data == b"new":
            raise OSError(28, "No space left on device")
        real(path, data, mode)

    monkeypatch.setattr(patcher, "atomic_write", flaky)
    with pytest.raises(OSError):
        patcher.commit(APPID, changes, patcher.Backups(tmp_path / "backups"))
    assert world.config.read_bytes() == USER_SETTINGS.encode()


def test_nothing_is_written_if_the_backup_fails(world, tmp_path, monkeypatch):
    monkeypatch.setattr(patcher.Backups, "add", lambda *_: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        patcher.commit(APPID, [change(world, b"new")], patcher.Backups(tmp_path / "backups"))
    assert world.config.read_bytes() == USER_SETTINGS.encode()


def test_commit_refuses_changed_readonly_and_protected_files(world, tmp_path):
    backups = patcher.Backups(tmp_path / "backups")
    stale = change(world, b"new")
    world.config.write_bytes(b"game wrote this")
    with pytest.raises(PatchError, match="changed"):
        patcher.commit(APPID, [stale], backups)
    if os.geteuid():
        world.config.chmod(0o444)
        with pytest.raises(PatchError, match="read-only"):
            patcher.commit(APPID, [change(world, b"new")], backups)
    ini = world.write(world.install / "OptiScaler.ini", "x=1")
    with pytest.raises(PatchError, match="protected"):
        patcher.commit(APPID, [patcher.Change(detector.ConfigFile("install", world.install, ini.name), b"x=1", b"x=2")], backups)
    assert ini.read_text() == "x=1"


def test_damaged_backup_is_not_restored(world, tmp_path):
    backups = patcher.Backups(tmp_path / "backups")
    item = change(world, b"new")
    patcher.commit(APPID, [item], backups)
    (tmp_path / "backups" / APPID / item.config.id).write_bytes(b"rot")
    restored, problems = backups.restore(APPID, roots(world))
    assert not restored and "damaged" in problems[0]
    assert world.config.read_bytes() == b"new"


def test_backup_paths_cannot_escape(tmp_path):
    backups = patcher.Backups(tmp_path / "backups")
    with pytest.raises(PatchError):
        backups.add("1", "prefix/../../../evil.ini", b"")
    with pytest.raises(PatchError):
        backups.files("../1")


def test_the_list_of_offered_options_is_not_editable():
    text = '{"shadow": {"value": "High", "values": ["Low", "High"]}}'
    edit = {"file": "f", "section": "/shadow/values", "key": "0", "value": "High", "reason": ""}
    result = patcher.patch_text(text, "a.json", [edit], patcher.Context())
    assert result.text == text and result.rejected
