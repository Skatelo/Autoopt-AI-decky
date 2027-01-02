"""The upscalers and frame generators stay up to date, and nothing the player has set gets lost on the way."""
import asyncio
import hashlib
import io
import json
import os
import time
import zipfile

import pytest
from test_any_tool import EXE, anr
from test_engine import rig  # noqa: F401

from autoopt import anr_files, net, updates
from autoopt.store import Settings
from main import Plugin

NOW = 1_800_000_000.0
SHA = "a" * 64
OLD, NEW = b"MZ old", b"MZ new"


def release(repo, tag, name="x.zip", digest=f"sha256:{SHA}", **more):
    url = f"https://github.com/{repo}/releases/download/{tag}/{name}"
    return {"tag_name": tag, "published_at": "2026-12-31T08:00:00Z", "assets": [{"browser_download_url": url, "digest": digest}], **more}


def plugin(world, name, version, folder=None):
    home = world.decky / "plugins" / (folder or name)
    world.write(home / "plugin.json", json.dumps({"name": name}))
    world.write(home / "package.json", json.dumps({"version": version}))
    return home


@pytest.fixture
def up(world, web):
    world.settings.mkdir(parents=True, exist_ok=True)
    return updates.Updates(world.home, world.decky, world.settings)


def again(world):
    return updates.Updates(world.home, world.decky, world.settings)


def plan(up, skip=(), force=False, now=NOW):
    return asyncio.run(up.plan(list(skip), force, now))


def tool(state, id="mako", name="MAKO", version="2", **more):
    return {"id": id, "name": name, "version": version, "latest": version, "state": state, "note": "", **more}


# ---------------------------------------------------------------- which release


@pytest.mark.parametrize("a, b", [("1.10", "1.9"), ("v2", "1.99.9"), ("0.17.1", "0.17"), ("1", "")])
def test_versions_are_compared_as_numbers(a, b):
    assert updates.key(a) > updates.key(b)


def test_a_zero_at_the_end_is_no_new_version():
    assert updates.key("0.17") == updates.key("0.17.0")


def test_only_a_finished_release_with_a_checksum_from_the_right_place_counts():
    good = release("a/b", "v1.2")
    bad = [
        release("a/b", "v9", draft=True), release("a/b", "v9", prerelease=True), release("a/b", "v9-beta1"), release("a/b", "engine-v9"),
        release("a/b", "v9", digest=None), release("a/b", "v9", digest="md5:1"), release("evil/b", "v9"), release("a/b", "v9", name="x.exe"),
        {"tag_name": "v9"},
    ]
    found = updates.newest([*bad, good, release("a/b", "v1.1")], "a/b", "v")
    assert (found["latest"], found["sha256"], found["url"]) == ("1.2", SHA, good["assets"][0]["browser_download_url"])
    assert updates.newest(bad, "a/b", "v") is None and updates.newest({"message": "limit"}, "a/b", "v") is None


# ---------------------------------------------------------------- when, and what


def test_a_new_plugin_version_is_offered(up, world, web):
    plugin(world, updates.MAKO, "5.8.0")
    plugin(world, "Something Else", "1")
    web.routes["eugeniosegala/MAKO"] = [release("eugeniosegala/MAKO", "plugin-v5.9.0")]
    assert plan(up)["installed"] == {updates.MAKO: "5.8.0"}
    assert [(item["name"], item["current"], item["latest"]) for item in up.plugins] == [(updates.MAKO, "5.8.0", "5.9.0")]
    assert len(web.calls) == 1 and again(world).plugins == up.plugins


def test_a_plugin_is_never_taken_back(up, world, web):
    plugin(world, updates.MAKO, "6.0")
    web.routes["MAKO"] = [release("eugeniosegala/MAKO", "plugin-v5.9.0")]
    plan(up)
    assert up.plugins == []


def test_what_the_player_froze_is_left_alone(up, world, web):
    plugin(world, updates.MAKO, "1")
    assert plan(up, skip=[updates.MAKO])["installed"] == {} and not web.calls


def test_github_is_asked_once_a_day_unless_the_player_wants_it(up, world, web):
    plugin(world, updates.MAKO, "1")
    web.routes["MAKO"] = [release("eugeniosegala/MAKO", "plugin-v2")]
    plan(up)
    plan(up, now=NOW + updates.DAY - 1)
    assert len(web.calls) == 1 and up.plugins[0]["latest"] == "2"
    plan(up, force=True, now=NOW + 10)
    assert len(web.calls) == 2
    plan(up, now=NOW + updates.DAY + 11)
    assert len(web.calls) == 3


def test_an_installed_update_is_no_longer_offered(up, world, web):
    plugin(world, updates.MAKO, "1")
    web.routes["MAKO"] = [release("eugeniosegala/MAKO", "plugin-v2")]
    plan(up)
    plugin(world, updates.MAKO, "2")
    plan(up, now=NOW + 700)
    assert up.plugins == [] and len(web.calls) == 1


def test_a_release_that_was_taken_back_is_no_longer_offered(up, world, web):
    plugin(world, updates.MAKO, "1")
    web.routes["MAKO"] = [release("eugeniosegala/MAKO", "plugin-v2")]
    plan(up)
    web.routes["MAKO"] = []
    plan(up, force=True)
    assert up.plugins == []


def test_without_an_answer_it_is_tried_again_after_an_hour(up, world, web):
    plugin(world, updates.MAKO, "1")
    plan(up)
    assert updates.MAKO in up.problem
    up.report([])
    assert up.next == NOW + updates.HOUR
    web.routes["MAKO"] = [release("eugeniosegala/MAKO", "plugin-v2")]
    plan(up, now=NOW + updates.HOUR)
    assert up.plugins and not up.problem
    up.report([])
    assert up.next == NOW + updates.HOUR + updates.DAY


def test_it_is_due_once_a_day_and_after_the_clock_was_set_back(up):
    up.next = NOW
    assert up.due(NOW) and not up.due(NOW - 1) and up.due(NOW - updates.DAY - 1)


def test_a_damaged_state_starts_over(world):
    world.write(world.settings / "updates.json", '{"next": "x", "tools": 3, "plugins": [1], "tries": [], "lsfg": "y"}')
    up = again(world)
    assert (up.next, up.tools, up.plugins, up.tries, up.lsfg) == (0.0, [], [], {}, {})


# ---------------------------------------------------------------- OptiScaler and LSFG-VK


def framegen(world, version="0.9.4"):
    home = plugin(world, updates.FRAMEGEN, "0.17")
    world.write(home / "main.py", f'X = 1\nOPTISCALER_ARCHIVE_ASSET = {{\n    "name": "o.7z",\n    "version": "{version}",\n}}\n')


def test_optiscaler_is_what_framegen_brings(up, world, web):
    framegen(world)
    assert plan(up)["optiscaler"] is None  # not installed
    world.write(world.home / "fgmod/version.txt", "0.9.1\n")
    assert plan(up)["optiscaler"] == {"version": "0.9.1", "latest": "0.9.4", "variant": ""}
    path = world.write(world.home / "fgmod/install-manifest.json", '{"optiscaler": {"version": "0.9.2"}, "selected_default_variant": "int8"}')
    assert plan(up)["optiscaler"] == {"version": "0.9.2", "latest": "0.9.4", "variant": "int8"}
    path.write_text("damaged")
    assert plan(up)["optiscaler"]["version"] == "0.9.1" and path.read_text() == "damaged"  # not ours to move away


def test_a_damaged_plugin_does_not_hide_the_others(up, world, web):
    world.write(world.decky / "plugins/0/plugin.json", "{")
    world.write(world.decky / "plugins/1/plugin.json", "[]")
    framegen(world)
    world.write(world.home / "fgmod/version.txt", "0.9.1")
    found = plan(up)
    assert found["installed"] == {updates.FRAMEGEN: "0.17"} and found["optiscaler"]["latest"] == "0.9.4"


def test_without_framegens_own_version_optiscaler_is_left_alone(up, world, web):
    framegen(world)
    world.write(world.home / "fgmod/version.txt", "0.9.1")
    (world.decky / "plugins" / updates.FRAMEGEN / "main.py").write_text("OTHER = 1")
    assert plan(up)["optiscaler"] is None
    (world.decky / "plugins" / updates.FRAMEGEN / "main.py").unlink()
    assert plan(up)["optiscaler"] is None


def test_optiscaler_settings_are_kept_as_a_copy(up, world):
    world.write(world.home / "fgmod/OptiScaler.ini", "mine")
    assert up.start("optiscaler", "1")
    assert (world.settings / "fgmod-OptiScaler.ini").read_text() == "mine"


def test_lsfg_profiles_survive_an_update_of_its_plugin(up, world, web):
    conf = world.write(world.home / ".config/lsfg-vk/conf.toml", "multiplier = 3")
    plugin(world, updates.LSFG, "0.14")
    assert not plan(up)["lsfg"]
    conf.unlink()  # what its uninstaller does while Decky replaces it
    plugin(world, updates.LSFG, "0.15")
    up = again(world)
    assert plan(up)["lsfg"] and not conf.exists()
    conf.write_text("defaults")  # the copy stays what it was until the update is done
    assert plan(up)["lsfg"] and (world.settings / "lsfg-vk.toml").read_text() == "multiplier = 3"
    conf.unlink()
    assert up.start("lsfg", "0.15") and conf.read_text() == "multiplier = 3"
    up.report([tool("updated", "lsfg", "Decky LSFG-VK", "0.15")])
    assert not plan(up)["lsfg"]


def test_lsfg_profiles_survive_a_look_while_decky_replaces_the_plugin(up, world, web):
    conf = world.write(world.home / ".config/lsfg-vk/conf.toml", "multiplier = 3")
    home = plugin(world, updates.LSFG, "0.14")
    plan(up)
    conf.unlink()
    (home / "plugin.json").unlink()  # the old version is gone, the new one not there yet
    assert not plan(up)["lsfg"]
    plugin(world, updates.LSFG, "0.15")
    assert plan(up)["lsfg"] and up.start("lsfg", "0.15") and conf.read_text() == "multiplier = 3"


def test_lsfg_profiles_are_kept_if_the_player_installs_it_first(up, world, web):
    conf = world.write(world.home / ".config/lsfg-vk/conf.toml", "multiplier = 3")
    plugin(world, updates.LSFG, "0.14")
    plan(up)
    plugin(world, updates.LSFG, "0.15")
    conf.write_text("defaults")  # the button in its own panel, before AutoOpt looked again
    assert plan(up)["lsfg"]  # profiles alone do not prove that the rest is there
    assert conf.read_text() == "defaults"
    assert "multiplier = 3" in [path.read_text() for path in world.settings.glob("lsfg-vk*.toml")]


def test_lsfg_the_player_removed_does_not_come_back(up, world, web):
    conf = world.write(world.home / ".config/lsfg-vk/conf.toml", "x")
    plugin(world, updates.LSFG, "0.14")
    plan(up)
    conf.unlink()
    assert not plan(up)["lsfg"]
    plugin(world, updates.LSFG, "0.15")
    assert not plan(up)["lsfg"] and not (world.settings / "lsfg-vk.toml").exists()


def test_profiles_the_player_has_are_not_overwritten(up, world, web):
    conf = world.write(world.home / ".config/lsfg-vk/conf.toml", "old")
    plugin(world, updates.LSFG, "0.14")
    plan(up)
    conf.write_text("new")
    up.start("lsfg", "0.15")
    assert conf.read_text() == "new"


# ---------------------------------------------------------------- attempts and news


def test_an_update_is_tried_three_times_per_version(up, world):
    assert [up.start("mako", "2") for _ in range(4)] == [True, True, True, False]
    assert not again(world).start("mako", "2")
    assert up.start("optiscaler", "2") and up.start("mako", "3")
    assert up.tries == {"optiscaler 2": 1, "mako 3": 1}


def test_the_player_hears_of_each_thing_once(up):
    up.plugins = [{"name": updates.LSFG, "latest": "0.15"}]
    news = up.report([tool("updated"), tool("failed", "fsr4", "FSR4 Injector"), tool("available", "helixsr", "HelixSR", "3.4.1")])
    assert "Updated: MAKO 2." in news and "Restart your device" in news and "Could not update FSR4 Injector." in news
    assert "New: Decky LSFG-VK 0.15, HelixSR 3.4.1." in news
    assert [item["state"] for item in up.tools] == ["current", "failed", "available"]
    assert up.report([tool("current"), tool("failed", "fsr4", "FSR4 Injector"), tool("available", "helixsr", "HelixSR", "3.4.1")]) == ""


def test_an_unanswered_question_keeps_what_was_known(up):
    up.report([tool("available", version="1")])
    up.report([tool("unknown", version="", note="no answer")])
    assert (up.tools[0]["state"], up.tools[0]["version"], up.tools[0]["note"]) == ("available", "1", "no answer")


def test_a_waiting_update_goes_on_soon(up):
    up.checked = up.looked = NOW
    up.report([tool("waiting")])
    assert up.next == NOW + updates.SOON
    up.report([tool("current")])
    assert up.next == NOW + updates.DAY


def test_after_a_plugin_its_tool_is_next(up):
    up.next = 1000.0
    up.plugins = [{"name": updates.MAKO}]
    assert up.before_plugins() == up.plugins and up.due(1.0)


# ---------------------------------------------------------------- Apex Neural Rendering


def package(version="0.3.0", dll=NEW, files=None, **about):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        info = {"kind": "standalone", "version": version, "core_sha256": hashlib.sha256(dll).hexdigest(), **about}
        archive.writestr("anr_package.json", json.dumps(info))
        archive.writestr("game/_nvngx.dll", dll)
        for name, text in (files or {"anr.ini": "sr = 1\nfg = 1\n", "kernels/pack.nrx": "new"}).items():
            archive.writestr(f"game/anr/{name}", text)
    return data.getvalue()


@pytest.fixture
def apex(world, web, monkeypatch):
    """ANR as its own install.sh leaves it, and a newer release."""
    ini = anr(world, fg=0)
    home = world.install / EXE
    (home / "_nvngx.dll").write_bytes(OLD)
    os.utime(home / "_nvngx.dll", (NOW - 400 * updates.DAY,) * 2)
    world.write(home / "anr" / anr_files.RECORD, "record")
    world.write(home / "anr/anr_backup/_nvngx.dll", "the game's own")
    world.write(home / "anr/kernels/gone.nrx", "old")

    class Apex:
        zip, downloads = package(), 0

    async def download(url, target, sha256):
        Apex.downloads += 1
        assert url.endswith("-standalone.zip") and sha256 == SHA
        target.write_bytes(Apex.zip)

    monkeypatch.setattr(net, "download", download)
    Apex.home, Apex.ini, Apex.settings = home, ini, ini.read_bytes()
    Apex.offer = lambda tag="v0.3.0": web.routes.update({updates.ANR: [release(updates.ANR, tag, "anr-standalone.zip"), release(updates.ANR, "v9", "anr-fg.zip")]})
    Apex.offer()
    Apex.files = staticmethod(lambda: {str(p.relative_to(home)): p.read_bytes() for p in home.rglob("*") if p.is_file()})
    return Apex


def run(rig):  # noqa: F811
    rig.engine.installed = {"1": rig.world.game()}
    return asyncio.run(rig.engine.update_anr())


def test_anr_is_replaced_and_everything_of_the_player_stays(rig, apex):  # noqa: F811
    result = run(rig)
    assert (result["state"], result["version"]) == ("updated", "0.3.0")
    files = apex.files()
    assert files["_nvngx.dll"] == NEW and files["anr/kernels/pack.nrx"] == b"new" and "anr/kernels/gone.nrx" not in files
    assert files["anr/anr.ini"] == apex.settings  # with its frame generation still off for MAKO
    assert files[f"anr/{anr_files.RECORD}"] == b"record" and files["anr/anr_backup/_nvngx.dll"] == b"the game's own"
    assert not [name for name in files if "autoopt" in name]
    assert list(rig.engine.settings_dir.glob("anr-*")) == []
    assert run(rig)["state"] == "current" and apex.downloads == 1


def test_the_next_version_replaces_a_known_one(rig, apex):  # noqa: F811
    run(rig)
    apex.zip = package("0.4.0", b"MZ newest")
    apex.offer("v0.4.0")
    assert run(rig)["version"] == "0.4.0" and apex.files()["_nvngx.dll"] == b"MZ newest"


def test_an_unknown_build_from_after_the_release_is_left_alone(rig, apex):  # noqa: F811
    os.utime(apex.home / "_nvngx.dll", (time.time() + updates.DAY,) * 2)
    before = apex.files()
    result = run(rig)
    assert result["state"] == "current" and "left as it is" in result["note"]
    assert apex.files() == before and not apex.downloads


def test_the_same_build_is_not_written_again(rig, apex):  # noqa: F811
    apex.zip = package(dll=OLD)
    before = apex.files()
    assert run(rig)["state"] == "current" and apex.files() == before


@pytest.mark.parametrize("about", [{"kind": "fg"}, {"version": "0.1"}, {"core_sha256": SHA}])
def test_a_wrong_package_changes_nothing(rig, apex, about):  # noqa: F811
    apex.zip = package(**{"version": "0.3.0", **about})
    before = apex.files()
    assert run(rig)["state"] == "failed" and apex.files() == before


@pytest.mark.parametrize("name", ["../../evil.txt", "a\\..\\evil.txt"])
def test_a_zip_cannot_write_elsewhere(rig, apex, name):  # noqa: F811
    apex.zip = package(files={"anr.ini": "x", name: "evil"})
    before = apex.files()
    assert run(rig)["state"] == "failed" and apex.files() == before
    assert not list(apex.home.parent.rglob("*evil*"))


def test_a_broken_download_changes_nothing(rig, apex):  # noqa: F811
    apex.zip = b"<html>"
    before = apex.files()
    assert [run(rig)["state"] for _ in range(4)] == ["failed"] * 4
    assert apex.files() == before and apex.downloads == updates.MAX_TRIES


def test_an_error_at_the_last_step_brings_the_old_version_back(rig, apex, monkeypatch):  # noqa: F811
    def broken(*_):
        raise PermissionError(13, "read-only")

    monkeypatch.setattr(anr_files, "atomic_write", broken)
    before = apex.files()
    assert run(rig)["state"] == "failed" and apex.files() == before


def test_what_a_cut_off_run_left_is_cleared_away(rig, apex):  # noqa: F811
    rig.world.write(apex.home / "anr.autoopt-new/half.nrx", "half")
    rig.world.write(apex.home / "anr.autoopt-old/anr.ini", "older")
    assert run(rig)["state"] == "updated"
    files = apex.files()
    assert not [name for name in files if "autoopt" in name or "half" in name] and files["anr/anr.ini"] == apex.settings


@pytest.mark.parametrize("missing", ["anr_package.json", "game/_nvngx.dll"])
def test_an_incomplete_package_changes_nothing(rig, apex, missing):  # noqa: F811
    data = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(package())) as full, zipfile.ZipFile(data, "w") as part:
        for name in full.namelist():
            if name != missing:
                part.writestr(name, full.read(name))
    apex.zip = data.getvalue()
    before = apex.files()
    assert run(rig)["state"] == "failed" and apex.files() == before


def test_a_full_disk_changes_nothing(rig, apex, monkeypatch):  # noqa: F811
    monkeypatch.setattr(anr_files.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 3}))
    before = apex.files()
    result = run(rig)
    assert result["state"] == "failed" and "space" in result["note"] and apex.files() == before


def test_anr_waits_while_a_game_runs(rig, apex):  # noqa: F811
    rig.running.add("1")
    before = apex.files()
    assert [run(rig)["state"] for _ in range(4)] == ["waiting"] * 4  # waiting is no attempt
    assert apex.files() == before


def test_anr_without_its_installers_record_is_not_ours(rig, apex):  # noqa: F811
    (apex.home / "anr" / anr_files.RECORD).unlink()
    assert run(rig) is None and not apex.downloads


def test_anr_behind_a_link_is_not_touched(rig, apex, tmp_path):  # noqa: F811
    (apex.home / "anr").rename(tmp_path / "elsewhere")
    (apex.home / "anr").symlink_to(tmp_path / "elsewhere")
    assert run(rig) is None


def test_anr_next_to_an_anti_cheat_is_not_touched(rig, apex):  # noqa: F811
    rig.world.write(rig.world.install / "EasyAntiCheat/EasyAntiCheat_Setup.exe", "MZ")
    scan = rig.world.scan()
    scan.swaps = [apex.ini]
    assert scan.anticheat and anr_files.folders(rig.world.install, scan) == []
    scan.anticheat = False
    assert anr_files.folders(rig.world.install, scan) == [apex.home]


def test_an_anr_file_behind_a_link_is_not_touched(rig, apex, tmp_path):  # noqa: F811
    (apex.home / "_nvngx.dll").rename(tmp_path / "shared.dll")
    (apex.home / "_nvngx.dll").symlink_to(tmp_path / "shared.dll")
    assert run(rig) is None and (tmp_path / "shared.dll").read_bytes() == OLD


def test_anr_without_an_answer_from_github(rig, apex):  # noqa: F811
    rig.web.routes[updates.ANR] = net.HttpError(403, "limit")
    assert run(rig)["state"] == "unknown"


# ---------------------------------------------------------------- the download


@pytest.fixture
def served(monkeypatch):
    class Opener:
        def open(self, request, timeout):
            assert not {"authorization", "x-goog-api-key"} & {name.lower() for name in request.headers}
            return io.BytesIO(b"content")

    monkeypatch.setattr(net.urllib.request, "build_opener", lambda *_: Opener())


def test_a_download_needs_its_checksum(served, tmp_path):
    asyncio.run(net.download("https://x", tmp_path / "a", hashlib.sha256(b"content").hexdigest()))
    assert (tmp_path / "a").read_bytes() == b"content"
    with pytest.raises(net.NetworkError, match="checksum"):
        asyncio.run(net.download("https://x", tmp_path / "b", SHA))


def test_a_download_that_breaks_off_is_a_network_error(tmp_path, monkeypatch):
    class Opener:
        def open(self, *_, **__):
            raise OSError("connection reset")

    monkeypatch.setattr(net.urllib.request, "build_opener", lambda *_: Opener())
    with pytest.raises(net.NetworkError, match="connection reset"):
        asyncio.run(net.download("https://x", tmp_path / "a", SHA))


def test_a_download_has_a_limit(served, tmp_path, monkeypatch):
    monkeypatch.setattr(net, "MAX_FILE", 3)
    with pytest.raises(net.NetworkError, match="too large"):
        asyncio.run(net.download("https://x", tmp_path / "a", hashlib.sha256(b"content").hexdigest()))


# ---------------------------------------------------------------- the engine decides


def test_nothing_is_updated_while_a_game_runs(rig):  # noqa: F811
    rig.running.add("1")
    assert asyncio.run(rig.engine.update_plan([], False)) == {}
    assert "Close your game" in asyncio.run(rig.engine.update_plan([], True))["message"]
    assert asyncio.run(rig.engine.update_start("mako", "2")) == "later" and not rig.engine.updates.tries


def test_the_switch_stops_it_but_not_the_button(rig, world):  # noqa: F811
    assert "installed" in asyncio.run(rig.engine.update_plan([], False))
    assert asyncio.run(rig.engine.update_plan([], False)) == {}  # not due again
    rig.engine.updates.next = 0.0
    rig.engine.settings.updates = False
    rig.engine.settings.save()
    assert Settings(world.settings).updates is False
    assert asyncio.run(rig.engine.update_plan([], False)) == {}
    assert "installed" in asyncio.run(rig.engine.update_plan([], True))


def test_attempts_run_out(rig):  # noqa: F811
    assert [asyncio.run(rig.engine.update_start("mako", "2")) for _ in range(4)] == ["yes", "yes", "yes", "no"]


# ---------------------------------------------------------------- the calls of the UI, one after the other


@pytest.fixture
def ui(rig):  # noqa: F811
    """What src/updates.ts calls. Everything crosses Decky as JSON."""
    backend = Plugin()
    backend.engine = rig.engine

    def call(name, *args):
        return json.loads(json.dumps(asyncio.run(getattr(backend, name)(*json.loads(json.dumps(args))))))

    return call


def test_a_whole_run_as_the_ui_does_it(ui, rig, world, apex):  # noqa: F811
    plugin(world, updates.MAKO, "1")
    plugin(world, updates.LSFG, "0.14")
    rig.web.routes["eugeniosegala/MAKO"] = [release("eugeniosegala/MAKO", "plugin-v2")]
    rig.engine.installed = {"1": world.game()}
    assert ui("update_plan", [updates.LSFG], False) == {"installed": {updates.MAKO: "1"}, "optiscaler": None, "lsfg": False}
    assert ui("update_start", "mako", "2.2") == "yes"
    result = ui("update_anr")
    assert result["state"] == "updated" and apex.files()["_nvngx.dll"] == NEW
    news = ui("update_report", [tool("updated", version="2.2"), result])
    assert "Updated: MAKO 2.2, Apex Neural Rendering 0.3.0." in news and f"New: {updates.MAKO} 2." in news
    shown = ui("get_state")["updates"]
    assert [(item["id"], item["state"]) for item in shown["tools"]] == [("mako", "current"), ("anr", "current")]
    offer = ui("update_plugins")
    assert offer == shown["plugins"] and {"name", "current", "latest", "url", "sha256"} <= set(offer[0])


def test_the_switch_in_the_panel(ui, rig, world):  # noqa: F811
    assert ui("get_state")["settings"]["updates"] is True
    assert ui("set_toggle", "updates", False)["settings"]["updates"] is False
    assert Settings(world.settings).updates is False and ui("update_plan", [], False) == {}
    assert ui("set_toggle", "updates", True)["settings"]["updates"] is True
    assert "installed" in ui("update_plan", [], False)


def test_without_anr_there_is_nothing_to_tell(ui):
    assert ui("update_anr") is None
