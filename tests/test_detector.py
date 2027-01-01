import struct

import pytest
from conftest import APPID, UE_DIR

from autoopt import detector


def test_vdf_handles_escapes_comments_and_rejects_truncation():
    data = detector.parse_vdf('"A" { "Path" "C:\\\\x" // note\n "b" { "c" "1" } }')
    assert data == {"a": {"path": "C:\\x", "b": {"c": "1"}}}
    with pytest.raises(ValueError):
        detector.parse_vdf('"a" { "b" "c"')


def test_finds_games_on_internal_drive_and_sd_card(world):
    world.add_game("10", "Internal", world.steam)
    world.add_game("20", "Proton 9.0", world.steam)
    world.add_game("30", "Downloading", world.card, flags=1026)
    games = detector.installed_games(world.steam)
    assert set(games) == {APPID, "10", "30"}
    assert games[APPID].library == world.card
    assert games[APPID].installed and not games["30"].installed


def test_finds_prefix_and_install_configs(world):
    world.write(world.install / "graphics.ini", "shadows=1\ntexture_quality=3\nfog=1\n")
    ids = {config.id for config in world.scan().configs}
    assert ids == {
        f"prefix/{UE_DIR}/GameUserSettings.ini",
        f"prefix/{UE_DIR}/Engine.ini",
        "install/graphics.ini",
    }


def test_prefix_in_main_library_is_used_for_sd_card_games(world):
    main = world.steam / f"steamapps/compatdata/{APPID}"
    main.parent.mkdir(parents=True)
    (world.card / f"steamapps/compatdata/{APPID}").rename(main)
    assert len(world.scan().configs) == 2


@pytest.mark.parametrize(
    "name",
    ["OptiScaler.ini", "mako/conf.ini", "lsfg-vk/conf.ini", "dxvk.cfg", "ReShade.ini", "EasyAntiCheat/settings.json",
     "game.exe", "game.dll", "lib.so", "localconfig.vdf", "vulkan/layer.json"],
)
def test_protected_files_are_never_candidates(world, name):
    path = world.write(world.install / name, "shadow=1\ntexture=1\nfog=1\nvsync=1\n")
    assert detector.is_protected(path.relative_to(world.install))
    assert all(config.path != path for config in world.scan().configs)


def test_symlinks_cannot_lead_out_of_the_game_folder(world, tmp_path):
    outside = world.write(tmp_path / "outside/graphics.ini", "shadow=1\ntexture=1\nfog=1\n")
    (world.install / "graphics.ini").symlink_to(outside)
    (world.install / "linked").symlink_to(outside.parent)
    assert not detector.safe_target(world.install, world.install / "linked/graphics.ini")
    assert all(config.label == "prefix" for config in world.scan().configs)


def test_anticheat_keeps_the_install_folder_off_limits(world):
    world.write(world.install / "graphics.ini", "shadows=1\ntexture=3\nfog=1\n")
    (world.install / "EasyAntiCheat").mkdir()
    scan = world.scan()
    assert scan.anticheat
    assert {config.label for config in scan.configs} == {"prefix"}


def test_empty_system_has_no_stack(world):
    assert world.stack() == {}


def test_mako_installed_versus_used_by_this_game(world):
    world.write(world.home / ".local/bin/mako-run", "#!/bin/sh\n")
    assert world.stack()["mako"]["active"] is False
    world.launch_options("~/.local/bin/mako-run %command%")
    stack = world.stack()
    assert stack["mako"]["active"] and stack["mako"]["frame_gen"]


def test_mako_profile_is_matched_by_executable(world):
    world.write(world.home / ".config/mako-render/conf.toml", '[[profile]]\nactive_in = ["Game-Shipping.exe"]\n')
    assert world.stack()["mako"]["active"]


def test_optiscaler_and_its_frame_generation_input(world):
    ini = world.write(world.install / "Game/Binaries/Win64/OptiScaler.ini", "[FrameGen]\nFGInput=auto\n")
    found = world.stack()["optiscaler"]
    assert found["active"] and not found["frame_gen"]
    ini.write_text("[Upscalers]\nx=1\n[FrameGen]\nEnabled=true\nFGInput=dlssg\n")
    assert world.stack()["optiscaler"]["fg_input"] == "dlssg"


def test_fgmod_lsfg_and_multiframegen(world):
    world.write(world.home / "fgmod/fgmod", "")
    world.write(world.home / "lsfg", "")
    world.write(world.decky / "plugins/mfg/plugin.json", '{"name": "Decky MultiFrameGen"}')
    stack = world.stack()
    assert set(stack) == {"optiscaler", "lsfg", "multiframegen"}
    assert not any(item["active"] for item in stack.values())
    world.launch_options("~/lsfg %command%")
    assert world.stack()["lsfg"]["active"] and world.stack()["multiframegen"]["active"]


def test_detection_never_writes(world):
    world.launch_options("~/fgmod/fgmod %command%")
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in world.home.rglob("*") if p.is_file()}
    world.stack()
    assert before == {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in world.home.rglob("*") if p.is_file()}


def edid(width, height, refresh):
    data = bytearray(128)
    data[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    clock = round(width * height * refresh / 10_000)
    data[54:62] = struct.pack("<H", clock) + bytes(
        [width & 255, 0, (width >> 8) << 4, height & 255, 0, (height >> 8) << 4]
    )
    return bytes(data)


def fake_sys(tmp_path, product, connectors):
    dmi = tmp_path / "sys/class/dmi/id"
    dmi.mkdir(parents=True)
    (dmi / "product_name").write_text(product + "\n")
    for name, status, mode, data in connectors:
        folder = tmp_path / "sys/class/drm" / name
        folder.mkdir(parents=True)
        (folder / "status").write_text(status)
        (folder / "modes").write_text(mode)
        (folder / "edid").write_bytes(data)
    (tmp_path / "proc").mkdir()
    (tmp_path / "proc/meminfo").write_text("MemTotal:       15000000 kB\n")
    return detector.detect_hardware(tmp_path / "sys", tmp_path / "proc")


@pytest.mark.parametrize("product, model, hz", [("Jupiter", "deck_lcd", 60), ("Galileo", "deck_oled", 90)])
def test_deck_models(tmp_path, product, model, hz):
    found = fake_sys(tmp_path, product, [("card0-eDP-1", "connected", "800x1280", b"")])
    assert (found["model"], found["refresh_hz"], found["resolution"]) == (model, hz, "1280x800")
    assert found["ram_mb"] == 14648


def test_docked_deck_uses_the_external_display(tmp_path):
    found = fake_sys(
        tmp_path, "Galileo",
        [("card0-eDP-1", "connected", "800x1280", b""), ("card0-DP-1", "connected", "2560x1440", edid(2560, 1440, 144))],
    )
    assert found["external_display"] and found["refresh_hz"] == 144 and found["resolution"] == "2560x1440"


def test_generic_pc(tmp_path):
    found = fake_sys(tmp_path, "B650", [("card1-HDMI-A-1", "connected", "1920x1080", edid(1920, 1080, 120))])
    assert (found["model"], found["refresh_hz"]) == ("generic", 120)


def extended(base, *timings, tag=2, start=4):
    """A screen with a second block of timings, as most fast ones have."""
    block = bytearray(128)
    block[0], block[2] = tag, start
    for index, timing in enumerate(timings):
        block[start + 18 * index:start + 18 * index + 8] = edid(*timing)[54:62]
    return base + bytes(block)


@pytest.mark.parametrize("data, hz", [
    (extended(edid(2560, 1440, 60), (2560, 1440, 165)), 165),
    (extended(edid(2560, 1440, 60), (2560, 1440, 120), (2560, 1440, 144)), 144),
    (extended(edid(2560, 1440, 60), (2560, 1440, 165), start=41), 165),
    (extended(edid(3840, 2160, 60), (1920, 1080, 120)), 60),  # a 4K TV: 120 Hz only for smaller pictures
    (extended(edid(2560, 1440, 60), (2560, 1440, 165), tag=0x70), 60),  # another kind of block
    (extended(edid(2560, 1440, 60), start=0), 60),
    (extended(edid(2560, 1440, 60), (2560, 1440, 165))[:200], 60)])
def test_fast_modes_in_the_second_block(data, hz):
    assert detector.edid_refresh(data) == hz


@pytest.mark.parametrize("flags, highest, hz", [(0, 165, 165), (2, 105, 360), (0, 48, 60)])
def test_the_range_a_screen_names(flags, highest, hz):
    data = bytearray(edid(2560, 1440, 60))
    data[72:90] = bytes([0, 0, 0, 0xFD, flags, 48, highest] + [0] * 11)
    assert detector.edid_refresh(bytes(data)) == hz


@pytest.mark.parametrize("connector, mode, seen", [
    ("card0-eDP-1", "1600x2560", "2560x1600"), ("card0-eDP-1", "1920x1080", "1920x1080"), ("card0-eDP-1", "", ""),
    ("card0-DP-1", "1080x1920", "1080x1920")])
def test_handhelds_with_a_sideways_panel(tmp_path, connector, mode, seen):
    found = fake_sys(tmp_path, "83E1", [(connector, "connected", mode, edid(1600, 2560, 144))])
    assert (found["model"], found["resolution"], found["refresh_hz"]) == ("generic", seen, 144)


def test_running_game_is_found_by_steam_launch_argument(tmp_path):
    (tmp_path / "42").mkdir()
    (tmp_path / "42/cmdline").write_bytes(b"reaper\0SteamLaunch\0AppId=109\0--\0game")
    assert detector.is_running("109", tmp_path)
    assert not detector.is_running("10", tmp_path)
    (tmp_path / "43").mkdir()
    (tmp_path / "43/cmdline").write_bytes(b"some-tool\0AppId=200\0")  # mentions a game without running it
    assert detector.running_games(tmp_path) == {"109"}


AMD_IDS = "# List\n1435,\tAE,\tAMD Custom GPU 0932\n747E,\tC8,\tAMD Radeon RX 7800 XT\n747E,\tFF,\tAMD Radeon RX 7700 XT\n"
PCI_IDS = (
    "1002  Advanced Micro Devices, Inc. [AMD/ATI]\n\t164e  Raphael\n\t747e  Navi 32 [Radeon RX 7700 XT / 7800 XT]\n"
    "10de  NVIDIA Corporation\n\t2786  AD104 [GeForce RTX 4070]\n\t\t1043 88ee  Dual GeForce\n"
    "14e4  Broadcom\n\t2222  NetXtreme\n8086  Intel Corporation\n\te20b  Battlemage G21 [Arc B580]\n"
)


def gpus(tmp_path, *cards, lists=True):
    for index, (vendor, device, revision, vram) in enumerate(cards):
        folder = tmp_path / f"sys/class/drm/card{index}/device"
        folder.mkdir(parents=True)
        (tmp_path / f"sys/class/drm/card{index}-DP-1").mkdir()
        for name, value in {"vendor": vendor, "device": device, "revision": revision}.items():
            (folder / name).write_text(f"0x{value}\n")
        if vram:
            (folder / "mem_info_vram_total").write_text(str(vram * 2**20))
    if lists:
        for name, text in {"libdrm/amdgpu.ids": AMD_IDS, "hwdata/pci.ids": PCI_IDS}.items():
            (tmp_path / "share" / name).parent.mkdir(parents=True)
            (tmp_path / "share" / name).write_text(text)
    found = detector.detect_hardware(tmp_path / "sys", tmp_path / "proc", tmp_path / "share")
    return found["gpu"], found["vram_mb"]


@pytest.mark.parametrize("card, expected", [
    (("1002", "1435", "ae", 1024), ("AMD Custom GPU 0932", 1024)),
    (("1002", "747e", "c8", 16368), ("AMD Radeon RX 7800 XT", 16368)),
    (("1002", "747e", "ff", 12272), ("AMD Radeon RX 7700 XT", 12272)),
    (("1002", "747e", "01", 0), ("AMD Radeon RX 7700 XT / 7800 XT", 0)),
    (("1002", "164e", "c1", 512), ("AMD Raphael", 512)),
    (("10de", "2786", "a1", 0), ("NVIDIA GeForce RTX 4070", 0)),
    (("8086", "e20b", "00", 0), ("Intel Arc B580", 0)),
    (("10de", "2222", "a1", 0), ("NVIDIA GPU 10de:2222", 0)),
])
def test_gpu_name(tmp_path, card, expected):
    assert gpus(tmp_path, card) == expected


def test_gpu_without_id_lists_reports_the_pci_id(tmp_path):
    assert gpus(tmp_path, ("1002", "747e", "c8", 16368), lists=False) == ("AMD GPU 1002:747e", 16368)


def test_integrated_memory_is_not_mistaken_for_the_nvidia_card(tmp_path):
    assert gpus(tmp_path, ("10de", "2786", "a1", 0), ("1002", "164e", "c1", 512)) == ("NVIDIA GeForce RTX 4070 + AMD Raphael", 0)


def test_no_gpu(tmp_path):
    assert gpus(tmp_path) == ("", 0)
