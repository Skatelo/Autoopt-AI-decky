"""Settings files other than .ini, .cfg and .json. The samples are shortened copies of real files."""
import asyncio
import logging

import pytest
from conftest import APPID
from test_engine import Rig, edit, gemini

from autoopt import detector, patcher
from autoopt.patcher import Context, PatchError, patch_text, read_entries

ELDEN_RING = (
    '<?xml version="1.0" encoding="UTF-16" ?>\n<config><ScreenMode>BORDERLESS</ScreenMode>\n'
    "<Resolution-FullScreenWidth>1920</Resolution-FullScreenWidth>\n<TextureQuality>MAX</TextureQuality>\n"
    "<Antialiasing></Antialiasing>\n<MotionBlur>HIGH</MotionBlur>\n<ShadowQuality>MEDIUM</ShadowQuality>\n</config>\n"
)
GTA = (
    '<?xml version="1.0" encoding="UTF-8"?>\r\n<Settings>\r\n  <version value="27" />\r\n  <graphics>\r\n'
    '    <ShadowQuality value="2" />\r\n    <Shadow_Distance value="1.000000" />\r\n    <FXAA_Enabled value="true" />\r\n'
    "  </graphics>\r\n  <VideoCardDescription>AMD Custom GPU 0405</VideoCardDescription>\r\n</Settings>\r\n"
)
RED_DEAD = "<c><graphics><shadowQuality>kSettingLevel_High</shadowQuality><motionBlur value=\"true\" /></graphics></c>"
NO_MANS_SKY = (
    '<Data template="TkGraphicsSettings">\n\t<Property name="ResolutionWidth" value="2560" />\n'
    '\t<Property name="ShadowDetail" value="High" />\n\t<Property name="TextureDetail" value="High" />\n'
    '\t<Property name="ReflectionsQuality" value="Low" />\n\t<Property name="MotionBlurQuality" value="Off" />\n</Data>\n'
)
BALDURS_GATE = "<save><node id=\"root\"><children>" + "".join(
    f'<node id="ConfigEntry"><attribute id="MapKey" type="FixedString" value="{key}"/>'
    f'<attribute id="Type" type="int32" value="0"/><attribute id="Value" type="int32" value="{value}"/></node>'
    for key, value in (("ShadowQuality", 2), ("TextureQuality", 1), ("MotionBlur", 1), ("ScreenWidth", 1280))
) + "</children></node></save>"
HELLDIVERS = (
    "\r\nhostability = \"00005a230000879a00000015003451066040dade\"\r\nrender_settings = {\r\n"
    "\tmotion_blur_enabled = true\r\n\tshadow_quality = 2\r\n\ttexture_quality = 1\r\n\tsizes = [\r\n\t\t32\r\n\t]\r\n}\r\n"
)
DIABLO = 'DisplayModeWidth "1920"\nTextureQuality "2"\nShadowQuality "2"\nFogQuality "2"\nAdapter "0"\n'
UNITY = '<unity_prefs version_major="1">\n<pref name="ShadowQuality" type="int">3</pref><pref name="Fog" type="int">1</pref><pref name="Bloom" type="int">1</pref></unity_prefs>'


def change(text, name, section, key, value, context=None):
    edits = [{"file": "f", "section": section, "key": key, "value": value, "reason": ""}]
    return patch_text(text, name, edits, context or Context())


@pytest.mark.parametrize("text, name, section, key, new, before, after", [
    (ELDEN_RING, "GraphicsConfig.xml", "/config", "ShadowQuality", "LOW", ">MEDIUM<", ">LOW<"),
    (GTA, "settings.xml", "/Settings/graphics", "ShadowQuality", "1", '"2"', '"1"'),
    (GTA, "settings.xml", "/Settings/graphics", "Shadow_Distance", "2", '"1.000000"', '"2.000000"'),
    (RED_DEAD, "system.xml", "/c/graphics", "shadowQuality", "kSettingLevel_Low", "Level_High", "Level_Low"),
    (NO_MANS_SKY, "TKGRAPHICSSETTINGS.MXML", "/Data", "ReflectionsQuality", "High", '"Low"', '"High"'),
    (BALDURS_GATE, "graphicSettings.lsx", "/save/node/children/node", "Value", "0", '"2"', '"0"'),
    (HELLDIVERS, "user_settings.config", "", "shadow_quality", "0", "shadow_quality = 2", "shadow_quality = 0"),
    (DIABLO, "LocalPrefs.txt", "", "FogQuality", "0", 'FogQuality "2"', 'FogQuality "0"'),
    (UNITY, "prefs", "/unity_prefs", "ShadowQuality", "1", ">3<", ">1<"),
])
def test_one_value_changes_and_nothing_else(text, name, section, key, new, before, after):
    patch = change(text, name, section, key, new)
    assert not patch.rejected and text.count(before) == 1 and patch.text == text.replace(before, after)


@pytest.mark.parametrize("text, name, off_limits", [
    (ELDEN_RING, "GraphicsConfig.xml", {"ScreenMode", "Resolution-FullScreenWidth"}),
    (GTA, "settings.xml", {"version", "VideoCardDescription"}),
    (NO_MANS_SKY, "a.mxml", {"template", "ResolutionWidth"}),
    (HELLDIVERS, "user_settings.config", {"hostability"}),
    (DIABLO, "LocalPrefs.txt", {"DisplayModeWidth", "Adapter"}),
])
def test_ids_display_and_versions_are_never_offered(text, name, off_limits):
    entries = {entry.key: entry for entry in read_entries(text, name)}
    assert off_limits <= entries.keys()
    assert not any(patcher.is_editable(entries[key]) for key in off_limits)


def test_larian_values_are_known_by_their_neighbour():
    names = [entry.name for entry in read_entries(BALDURS_GATE, "a.lsx") if entry.key == "Value"]
    assert names == ["ShadowQuality Value", "TextureQuality Value", "MotionBlur Value", "ScreenWidth Value"]
    width = change(BALDURS_GATE, "a.lsx", "/save/node/children/node[4]", "Value", "640")
    assert width.rejected and width.text == BALDURS_GATE


def test_conflicting_effects_are_forced_off_in_xml():
    stack = [{"id": "lsfg", "active": True, "frame_gen": True, "fg_input": ""}]
    assert '<motionBlur value="false" />' in patch_text(RED_DEAD, "system.xml", [], Context(stack=stack)).text


@pytest.mark.parametrize("text", [
    "<a><b>1</b>", "<a><b>1</a></b>", "<a>1</a>junk", "<a b=1/>", "<a><![CDATA[1]]></a>", "<a/>",
    '<!DOCTYPE a [<!ENTITY x "y">]><a><b>1</b></a>', "</a>", "<a>" * 100 + "1" + "</a>" * 100,
])
def test_malformed_or_hostile_xml_is_refused(text):
    with pytest.raises(PatchError):
        read_entries(text, "settings.xml")


def test_a_value_mixed_with_a_comment_is_not_offered():
    entries = read_entries("<a><Shadow>2<!-- high --></Shadow><Fog>1</Fog></a>", "settings.xml")
    assert [(entry.key, entry.value) for entry in entries] == [("Fog", "1")]


def test_text_between_top_level_elements_is_refused():
    with pytest.raises(PatchError, match="not standard XML"):
        read_entries("<a><b>1</b></a>junk<c><d>1</d></c>", "settings.xml")


def test_damaged_utf16_is_refused():
    with pytest.raises(PatchError, match="damaged text encoding"):
        patcher.decode(ELDEN_RING.encode("utf-16-le")[:-1])  # cut off in the middle of a character


def test_markup_cannot_be_injected():
    assert change(ELDEN_RING, "a.xml", "/config", "ShadowQuality", "LOW</ShadowQuality><x>").rejected


# ---------------------------------------------------------------- finding the files


@pytest.fixture
def bare(world):
    """The test game without the settings files of the shared fixture."""
    world.config.unlink()
    world.engine_ini.unlink()
    return world


@pytest.mark.parametrize("path, text", [
    ("AppData/Roaming/EldenRing/GraphicsConfig.xml", ELDEN_RING),
    ("Documents/Rockstar Games/GTAV Enhanced/settings.xml", GTA.replace("FXAA", "Texture")),
    ("AppData/Local/Larian Studios/Baldur's Gate 3/graphicSettings.lsx", BALDURS_GATE),
    ("AppData/Roaming/Arrowhead/Helldivers2/user_settings.config", HELLDIVERS),
    ("Documents/Diablo IV/LocalPrefs.txt", DIABLO),
    ("Documents/The Witcher 3/user.settings", "[PostProcess]\nAllowMotionBlur=true\nAllowBloom=true\nFogQuality=1\n"),
])
def test_found_in_the_prefix(bare, path, text):
    bare.write(bare.user / path, text)
    assert [config.id for config in bare.scan().configs] == [f"prefix/{path}"]


def test_save_games_notes_and_shipped_data_are_ignored(bare):
    bare.write(bare.user / "Documents/Game/slot1.xml", NO_MANS_SKY)
    bare.write(bare.user / "Documents/Game/readme.txt", DIABLO)
    bare.write(bare.install / "data/graphics.xml", NO_MANS_SKY)  # readable, but shipped with the game
    assert bare.scan().configs == []
    bare.write(bare.install / "Binaries/SETTINGS/TKGRAPHICSSETTINGS.MXML", NO_MANS_SKY)
    assert [config.label for config in bare.scan().configs] == ["install"]


@pytest.mark.parametrize("folder, name, text", [
    (".config/unity3d/Studio/Test Game", "prefs", UNITY),
    (".local/share/Larian Studios/TestGame", "graphicSettings.lsx", BALDURS_GATE),
    (".config/test-game", "options.json", '{"shadow": 1, "texture": 2, "bloom": 1}'),
])
def test_linux_games_are_found_in_the_home_folder(bare, folder, name, text):
    bare.write(bare.home / folder / name, text)
    bare.write(bare.home / ".config/Other Game/options.json", '{"shadow": 1, "texture": 2, "bloom": 1}')
    assert [config.id for config in bare.scan().configs] == [f"home/{folder}/{name}"]


def test_anticheat_only_closes_the_install_folder(bare):
    bare.write(bare.install / "EasyAntiCheat/x.dll", "")
    bare.write(bare.install / "options.json", '{"shadow": 1, "texture": 2, "bloom": 1}')
    bare.write(bare.home / ".config/Test Game/options.json", '{"shadow": 1, "texture": 2, "bloom": 1}')
    assert [config.label for config in bare.scan().configs] == ["home"]


def test_a_linked_home_folder_is_not_followed(bare, tmp_path):
    bare.write(tmp_path / "elsewhere/options.json", '{"shadow": 1, "texture": 2, "bloom": 1}')
    (bare.home / ".config").mkdir()
    (bare.home / ".config/Test Game").symlink_to(tmp_path / "elsewhere")
    assert bare.scan().configs == []


# ---------------------------------------------------------------- the whole pipeline


@pytest.fixture
def rig(world, web, monkeypatch):
    rig = Rig(world, monkeypatch)
    rig.web = web
    return rig


def run(rig):
    async def go():
        await rig.engine._refresh()
        await rig.engine.enqueue(APPID, "manual")
        await rig.drain()

    asyncio.run(go())
    return rig.engine.store.games[APPID]


@pytest.mark.parametrize("label, folder", [("prefix", "AppData/Roaming/EldenRing"), ("home", ".config/Test Game")])
def test_elden_ring_file_is_optimized_and_restored_byte_for_byte(rig, bare, label, folder):
    path = (bare.user if label == "prefix" else bare.home) / folder / "GraphicsConfig.xml"
    path.parent.mkdir(parents=True)
    original = ELDEN_RING.encode("utf-16-le")  # the real game writes no byte order mark
    path.write_bytes(original)
    config = f"{label}/{folder}/GraphicsConfig.xml"
    rig.web.routes["generativelanguage"] = gemini([edit("ShadowQuality", "LOW", "/config", config)])
    record = run(rig)
    assert record["status"] == "optimized", record
    assert path.read_bytes() == ELDEN_RING.replace(">MEDIUM<", ">LOW<").encode("utf-16-le")
    assert asyncio.run(rig.engine.restore(APPID))["ok"] and path.read_bytes() == original


def test_the_message_says_why_nothing_was_found(rig, bare):
    assert run(rig)["message"].startswith("No settings file found")
    bare.write(bare.user / "Documents/Game/intro video.mp4", "x")
    assert run(rig)["message"].startswith("No settings file found")
    bare.write(bare.user / "Documents/Game/settings.dat", "x")
    assert "settings.dat" in run(rig)["message"]
    registry = bare.user.parents[2] / "user.reg"
    bare.write(registry, '[Software\\\\Wine\\\\Fonts] 1\n"ShaderQuality"=dword:1\n')
    assert "registry" not in run(rig)["message"]
    bare.write(registry, '[Software\\\\Studio\\\\Game] 1\n#time=1\n"ShadowQuality_h12"=dword:1\n')
    record = run(rig)
    assert record["status"] == "no_config" and "Windows registry" in record["message"] and not rig.web.calls


def test_a_game_that_never_ran_says_so(rig, bare):
    import shutil

    shutil.rmtree(bare.user.parents[3])
    assert run(rig)["message"].startswith("Start the game once")


def test_a_damaged_settings_file_is_named_and_left_alone(rig, bare):
    path = bare.user / "Documents/Game/settings.xml"
    bare.write(path, NO_MANS_SKY.replace("</Data>", ""))
    before = path.read_bytes()
    record = run(rig)
    assert record["status"] == "no_config" and "Found settings.xml" in record["message"]
    assert path.read_bytes() == before and not rig.web.calls
