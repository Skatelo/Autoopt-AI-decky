"""Games without an ordinary settings file: the Windows registry, non-Steam games, and advice as the last resort."""
import asyncio
import json
import sqlite3
import struct

import pytest
from conftest import APPID
from test_engine import Rig, edit, gemini

from autoopt import detector, shortcuts
from autoopt.patcher import Context, is_editable, patch_text, read_entries

# Layout and names from a real Unity game under Proton (steamcommunity.com, app 1880620).
KATAMARI = r"""WINE REGISTRY Version 2
;; All keys relative to \\User\\S-1-5-21-0-0-0-1000

#arch=win64

[Software\\Wine\\Direct3D] 1761908193
"ShaderQuality"=dword:00000001

[Software\\Bandai Namco Entertainment Inc.\\Once Upon A KATAMARI] 1761908193
#time=1dc4a55055f3c0a
"PlayerProgress_h77"=hex:7b,22,6c,65,76,65,6c,22,3a,\
  31,7d,00
"Coins_h5"=dword:00000007
"Screenmanager Resolution Width_h182942802"=dword:00000a00
"ShadowQuality_h12"=dword:00000003
"RenderScale_h13"=hex(4):00,00,00,00,00,00,f0,3f
"Texture Quality_h14"="High"
"UnityGraphicsQuality_h1669003810"=dword:00000002
"UnitySelectMonitor_h17969598"=dword:00000000

[Software\\Other] 1
"Name"="x"
"""
SECTION = "Software/Bandai Namco Entertainment Inc./Once Upon A KATAMARI"
REG = "registry/user.reg"


@pytest.fixture
def rig(world, web, monkeypatch):
    for path in (world.config, world.engine_ini):
        path.unlink()
    rig = Rig(world, monkeypatch)
    rig.web = web
    return rig


@pytest.fixture
def registry(world):
    return world.write(world.user.parents[2] / "user.reg", KATAMARI)


def advice(settings, sources=()):
    answer = gemini([], sources)
    answer["steps"][0]["content"][0]["text"] = json.dumps({"settings": settings, "summary": "Do this.", "sources": list(sources)})
    return answer


TIP = {"name": "Shadow Quality", "value": "Medium", "reason": "Costs the most"}


def run(rig, appid=APPID, trigger="manual"):
    async def go():
        await rig.engine._refresh()
        await rig.engine.enqueue(appid, trigger)
        await rig.drain()

    asyncio.run(go())
    return rig.engine.store.games[appid]


# ---------------------------------------------------------------- registry


def test_only_graphics_values_of_the_game_are_seen():
    entries = read_entries(KATAMARI, "user.reg")
    assert {e.key: e.value for e in entries if is_editable(e)} == {
        "ShadowQuality": "3", "RenderScale": "1.0", "Texture Quality": "High", "UnityGraphicsQuality": "2",
    }
    assert {e.section for e in entries} == {SECTION}


def test_values_are_written_the_way_wine_does():
    edits = [edit("ShadowQuality", "1", SECTION), edit("RenderScale", "0.75", SECTION),
             edit("Texture Quality", "medium", SECTION), edit("UnityGraphicsQuality", "1", SECTION)]
    patch = patch_text(KATAMARI, "user.reg", edits, Context())
    assert not patch.rejected
    share = ",".join(f"{byte:02x}" for byte in struct.pack("<d", 0.75))
    assert patch.text == (KATAMARI.replace("dword:00000003", "dword:00000001").replace("00,00,00,00,00,00,f0,3f", share)
                          .replace('"High"', '"Medium"').replace("dword:00000002", "dword:00000001"))


@pytest.mark.parametrize("key, value", [
    ("UnityGraphicsQuality", "5"), ("ShadowQuality", "-1"), ("ShadowQuality", "4294967296"), ("ShadowQuality", "high"),
    ("Coins", "9"), ("PlayerProgress", "1"), ("Texture Quality", 'a"b'), ("NewSetting", "1"),
])
def test_other_registry_values_are_refused(key, value):
    patch = patch_text(KATAMARI, "user.reg", [edit(key, value, SECTION)], Context())
    assert len(patch.rejected) == 1 and patch.text == KATAMARI


def test_registry_game_is_optimized_and_restore_keeps_progress(rig, registry):
    rig.web.routes["generativelanguage"] = gemini([edit("ShadowQuality", "1", SECTION, REG)])
    assert run(rig)["status"] == "optimized"
    sent = rig.asked[0]["json_body"]["input"]
    assert "ShadowQuality = 3" in sent and "Coins" not in sent and "PlayerProgress" not in sent
    assert registry.read_text() == KATAMARI.replace("dword:00000003", "dword:00000001")
    # The player continues: more coins and another resolution. Neither may be lost.
    played = registry.read_text().replace("dword:00000007", "dword:00000063").replace("dword:00000a00", "dword:00000500")
    registry.write_text(played)
    assert asyncio.run(rig.engine.restore(APPID))["ok"]
    assert registry.read_text() == played.replace("dword:00000001\n\"RenderScale", "dword:00000003\n\"RenderScale")


def fake_wine(proc, prefix, pid="50"):
    info = prefix.stat()
    folder = proc / pid
    folder.mkdir(parents=True)
    (folder / "comm").write_text("wineserver\n")
    (folder / "cwd").symlink_to(f"/tmp/.wine-1000/server-{info.st_dev:x}-{info.st_ino:x}")


def test_wine_is_matched_to_its_own_folder(world, tmp_path):
    prefix, proc = world.user.parents[2], tmp_path / "proc"
    fake_wine(proc, tmp_path)
    assert not detector.wine_running(prefix, proc)
    fake_wine(proc, prefix, "51")
    assert detector.wine_running(prefix, proc)


def test_nothing_is_written_while_wine_still_holds_the_registry(rig, registry, monkeypatch):
    rig.web.routes["generativelanguage"] = gemini([edit("ShadowQuality", "1", SECTION, REG)])
    busy = [True]
    monkeypatch.setattr(detector, "wine_running", lambda *_: busy[0])
    assert run(rig)["status"] == "waiting" and not rig.web.calls
    assert not asyncio.run(rig.engine.restore(APPID))["ok"]
    busy[0] = False

    async def later():
        await rig.engine.tick()
        await rig.drain()

    asyncio.run(later())
    assert "dword:00000001\n\"RenderScale" in registry.read_text()


# ---------------------------------------------------------------- advice


def test_a_game_without_any_editable_file_gets_settings_to_choose(rig):
    rig.web.routes["generativelanguage"] = advice([TIP, {"name": "Resolution", "value": "800p", "reason": ""}], ["pcgamingwiki.com"])
    record = run(rig, trigger="close")
    assert record["status"] == "advice" and "graphics menu" in record["message"]
    assert record["advice"] == [{"key": "Shadow Quality", "new": "Medium", "reason": "Costs the most"}]
    assert record["sources"] == ["pcgamingwiki.com"] and not record.get("changes") and not record.get("tuned")
    assert "<config_files>" not in rig.asked[0]["json_body"]["input"]
    run(rig, trigger="close")
    assert len(rig.asked) == 1  # closing the game again costs nothing
    run(rig)
    assert len(rig.asked) == 2  # asking for it does


def test_a_file_that_appears_later_is_used_instead_of_advice(rig, registry):
    text = registry.read_text()
    registry.unlink()
    rig.web.routes["generativelanguage"] = advice([TIP])
    assert run(rig, trigger="close")["status"] == "advice"
    registry.write_text(text)
    rig.web.routes["generativelanguage"] = gemini([edit("ShadowQuality", "1", SECTION, REG)])
    assert run(rig, trigger="close")["status"] == "optimized"


def test_unknown_games_get_an_honest_answer(rig):
    rig.world.write(rig.world.user / "Documents/Game/settings.dat", "\0\1")
    rig.web.routes["generativelanguage"] = advice([])
    record = run(rig)
    assert record["status"] == "no_config" and "settings.dat" in record["message"] and "No reliable" in record["message"]


def test_a_file_with_nothing_editable_does_not_count_as_optimized(rig):
    rig.world.write(rig.world.user / "Documents/Game/video.ini", "[Shadow]\nTextureFogResolutionX=1280\nBloomPath=a/b\nWindowMode=1\n")
    rig.web.routes["generativelanguage"] = advice([TIP])
    assert run(rig)["status"] == "advice"


# ---------------------------------------------------------------- non-Steam games


def vdf(*games):
    def item(index, game):
        body = b"\x02appid\0" + struct.pack("<I", game["appid"])
        for key in ("AppName", "Exe", "StartDir", "LaunchOptions"):
            body += b"\x01" + key.encode() + b"\0" + game.get(key, "").encode() + b"\0"
        return b"\0" + str(index).encode() + b"\0" + body + b"\0tags\0\x08\x08"

    return b"\0shortcuts\0" + b"".join(item(i, game) for i, game in enumerate(games)) + b"\x08\x08"


def add(world, *games):
    path = world.steam / "userdata/1/config/shortcuts.vdf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(vdf(*games))
    return shortcuts.games(world.steam, world.home)


ID = 3000000001


def test_plain_exe_uses_steams_own_windows_folder(rig, world):
    exe = world.write(world.home / "Games/Cool/bin/Cool.exe", "MZ")
    prefix = world.steam / f"steamapps/compatdata/{ID}/pfx"
    world.write(prefix / "drive_c/users/steamuser/AppData/Local/x", "")
    registry = world.write(prefix / "user.reg", KATAMARI)
    assert add(world, {"appid": ID, "AppName": "Cool", "Exe": f'"{exe}"'})[str(ID)].install_dir == world.home / "Games/Cool"
    rig.web.routes["generativelanguage"] = gemini([edit("ShadowQuality", "1", SECTION, REG)])
    assert run(rig, str(ID))["status"] == "optimized"
    assert "Steam AppID" not in rig.asked[0]["json_body"]["input"] and registry.read_text() != KATAMARI


INI = "[G]\nShadow=3\nTexture=2\nBloom=1\n"


@pytest.mark.parametrize("runner, store, installed", [
    ("legendary", "legendaryConfig/legendary/installed.json", lambda p: {"App1": {"install_path": p}}),
    ("gog", "gog_store/installed.json", lambda p: {"installed": [{"appName": "App1", "install_path": p}]}),
    ("nile", "nile_config/nile/installed.json", lambda p: [{"id": "App1", "path": p}]),
])
@pytest.mark.parametrize("shared", [False, True])
def test_heroic_games(world, runner, store, installed, shared):
    base = world.home / ".var/app/com.heroicgameslauncher.hgl/config/heroic"
    prefix, install = world.home / "Games/Heroic/Prefixes/one", world.home / "Games/Heroic/Fancy"
    install.mkdir(parents=True)
    world.write(base / store, json.dumps(installed(str(install))))
    world.write(base / "GamesConfig/App1.json", json.dumps({"App1": {"winePrefix": str(prefix)}, "version": "v0"}))
    if shared:
        world.write(base / "config.json", json.dumps({"defaultSettings": {"winePrefix": "~/Games/Heroic/Prefixes/one"}}))
    user = prefix / "pfx/drive_c/users/steamuser"
    world.write(user / "AppData/Local/Studio/Fancy Game/video.ini", INI)
    world.write(user / "AppData/Local/Unrelated/video.ini", INI)
    world.write(prefix / "pfx/user.reg", KATAMARI)
    game = add(world, {"appid": ID, "AppName": "Fancy Game", "Exe": '"flatpak"', "LaunchOptions":
               f'run com.heroicgameslauncher.hgl --no-gui --no-sandbox "heroic://launch?appName=App1&runner={runner}"'})[str(ID)]
    assert (game.install_dir, game.prefix, game.shared) == (install, prefix / "pfx", shared)
    found = {config.id for config in detector.scan_game(game, world.steam, world.home).configs}
    mine = "prefix/AppData/Local/Studio/Fancy Game/video.ini"
    # A Windows folder used by several games must not leak settings of the others.
    assert found == ({mine} if shared else {mine, "prefix/AppData/Local/Unrelated/video.ini", REG})


def test_heroic_script_shortcut(world):
    base = world.home / ".config/heroic"
    install = world.home / "Games/Heroic/Fancy"
    install.mkdir(parents=True)
    world.write(base / "legendaryConfig/legendary/installed.json", json.dumps({"App1": {"install_path": str(install)}}))
    script = world.write(world.home / "x/run.sh", '#!/bin/sh\nheroic "heroic://launch/legendary/App1"\n')
    assert add(world, {"appid": ID, "AppName": "Fancy", "Exe": f'"{script}"'})[str(ID)].install_dir == install


def test_lutris_game(world):
    data = world.home / ".local/share/lutris"
    data.mkdir(parents=True)
    database = sqlite3.connect(data / "pga.db")
    database.execute("CREATE TABLE games (id INTEGER, configpath TEXT)")
    database.execute("INSERT INTO games VALUES (4, 'cool-1')")
    database.commit()
    database.close()
    prefix = world.home / "Games/cool"
    world.write(prefix / "drive_c/Cool/cool.exe", "MZ")
    world.write(data / "games/cool-1.yml", f"game:\n  exe: drive_c/Cool/cool.exe\n  prefix: {prefix}\n")
    game = add(world, {"appid": ID, "AppName": "Cool", "Exe": '"lutris"', "LaunchOptions": "lutris:rungameid/4"})[str(ID)]
    assert (game.install_dir, game.prefix) == (prefix / "drive_c/Cool", prefix)


def test_emulators_launchers_and_damaged_lists_are_ignored(world):
    exe = world.write(world.home / "a/b/EpicGamesLauncher.exe", "MZ")
    assert add(world, {"appid": 5, "AppName": "Zelda", "Exe": '"/usr/bin/retroarch"', "LaunchOptions": "zelda.rom"},
               {"appid": 6, "AppName": "Epic Games", "Exe": f'"{exe}"'}) == {}
    path = world.steam / "userdata/1/config/shortcuts.vdf"
    whole = vdf({"appid": ID, "AppName": "Cool", "Exe": f'"{exe}"'})
    for cut in range(len(whole) - 1):
        path.write_bytes(whole[:cut])
        shortcuts.games(world.steam, world.home)


@pytest.mark.parametrize("folder", ["Downloads", "", "x/Games", "x/Games/bin", ".."])
def test_an_exe_in_a_shared_folder_does_not_open_that_folder(world, folder):
    exe = world.write(world.home / folder / "setup.exe", "MZ")
    assert add(world, {"appid": ID, "AppName": "Setup", "Exe": f'"{exe}"'})[str(ID)].install_dir is None


def test_updating_the_plugin_does_not_optimize_every_non_steam_game_at_once(rig, world):
    exe = world.write(world.home / "Games/Cool/Cool.exe", "MZ")
    cool = {"appid": ID, "AppName": "Cool", "Exe": f'"{exe}"'}
    add(world, cool)
    rig.engine.store.known = {APPID}  # saved by v1.5.0
    asyncio.run(rig.engine.watch_installs())
    assert rig.engine._queue.empty()
    add(world, cool, {**cool, "appid": ID + 1, "AppName": "New"})
    asyncio.run(rig.engine.watch_installs())
    assert rig.engine._queue.qsize() == 1


def test_wine_prefix_from_launch_options_is_shared(world):
    prefix = world.home / "launchers"
    world.write(prefix / "pfx/drive_c/users/steamuser/x", "")
    game = add(world, {"appid": ID, "AppName": "Cool", "Exe": '"/x/launcher.exe"',
                       "LaunchOptions": f'STEAM_COMPAT_DATA_PATH="{prefix}/" %command%'})[str(ID)]
    assert (game.prefix, game.shared) == (prefix / "pfx", True)


def test_damaged_launcher_files_are_survived(world):
    base = world.home / ".config/heroic"
    for name in ("config.json", "GamesConfig/App1.json", "gog_store/installed.json"):
        world.write(base / name, "[1, 2")
    world.write(base / "nile_config/nile/installed.json", '["x", 3]')
    world.write(world.home / ".local/share/lutris/pga.db", "not a database")
    assert add(world, {"appid": 7, "AppName": "A", "Exe": "x", "LaunchOptions": "heroic://launch/App1"},
               {"appid": 8, "AppName": "B", "Exe": "lutris", "LaunchOptions": "lutris:rungameid/4"}) == {}


def test_unusable_advice_is_asked_for_once_more(rig):
    rig.web.routes["generativelanguage"] = advice([{"name": "Shadows"}])
    assert run(rig)["status"] == "error" and len(rig.asked) == 2


def test_advice_waits_for_a_key_and_for_the_first_start(rig, world):
    import shutil

    rig.engine.settings.api_keys.clear()
    assert run(rig, trigger="close")["status"] == "needs_key"
    shutil.rmtree(world.user.parents[3])
    rig.engine.store.games.clear()
    assert run(rig, trigger="install")["status"] == "no_config"
    rig.engine.settings.update({"api_key": "k" * 20})
    rig.web.routes["generativelanguage"] = advice([TIP])
    assert run(rig, trigger="close")["status"] == "advice"  # a Linux game has no Windows folder, but it did run


def test_restore_leaves_a_resolution_the_player_picked(rig, registry):
    text = '[Software\\\\Studio\\\\Game\\\\Graphics] 1\n"ResolutionWidth"=dword:00000500\n"Shadow"=dword:00000003\n'
    registry.write_text(text)
    rig.web.routes["generativelanguage"] = gemini([edit("Shadow", "1", "Software/Studio/Game/Graphics", REG)])
    assert run(rig)["status"] == "optimized"
    registry.write_text(registry.read_text().replace("00000500", "00000780"))
    assert asyncio.run(rig.engine.restore(APPID))["ok"]
    assert registry.read_text() == text.replace("00000500", "00000780")


def test_fractions_may_be_written_in_any_style():
    for value, stored in (("0.80", 0.8), ("2", 2.0)):
        patch = patch_text(KATAMARI, "user.reg", [edit("RenderScale", value, SECTION)], Context())
        assert struct.pack("<d", stored).hex(",") in patch.text
