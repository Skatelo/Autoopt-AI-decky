"""The helper in Rust has to answer exactly like the Python code it stands in for, and the plugin has to work without it."""
import asyncio
import os
import random
import shutil
import threading
import zipfile
from pathlib import Path

import pytest
from test_engine import rig  # noqa: F401

from autoopt import detector, native

BIN = Path(__file__).resolve().parent.parent / "bin/autoopt-scan"
needs_helper = pytest.mark.skipif(not BIN.exists() and not os.environ.get("CI"), reason="run: pnpm run build:rust")


def script(tmp_path, text):
    path = tmp_path / "helper"
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o755)
    return native.Helper(path)


def process(proc, pid, comm="x", cmdline=b"", environ=b"", threads=(), cwd=None):
    folder = proc / str(pid)
    for number, name in enumerate(threads):
        (folder / f"task/{number}").mkdir(parents=True)
        (folder / f"task/{number}/comm").write_text(name + "\n")
    folder.mkdir(exist_ok=True)
    (folder / "comm").write_text(comm + "\n")
    (folder / "cmdline").write_bytes(cmdline)
    (folder / "environ").write_bytes(environ)
    if cwd:
        (folder / "cwd").symlink_to(cwd)


@pytest.fixture
def both(tmp_path, monkeypatch):
    """Asks Rust and Python the same about the same processes."""
    helper = native.Helper(BIN, str(tmp_path / "proc"))
    (tmp_path / "proc").mkdir()

    def ask(question, *arguments):
        monkeypatch.setattr(native, "helper", helper)
        monkeypatch.setattr(detector, "_PROC", tmp_path / "proc")
        rust = question(*arguments, tmp_path / "proc")
        assert helper._process, "Rust was not asked"
        monkeypatch.setattr(detector, "_PROC", None)
        assert rust == question(*arguments, tmp_path / "proc")
        return rust

    yield tmp_path / "proc", ask
    helper.close()


@needs_helper
def test_known_answers(both, tmp_path):
    proc, ask = both
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    info = prefix.stat()
    config = tmp_path / "mango hud.conf"
    config.write_text("no_display\n")
    assert ask(detector.running_games) == set() and ask(detector.fps_counter) == (False, set(), "")
    assert ask(detector.generator, "7") == "" and ask(detector.wine_running, prefix) is False
    process(proc, 10, "reaper", b"/x/reaper\0SteamLaunch\0AppId=7\0--\0game\0")
    process(proc, 11, "reaper", b"/x/reaper\0SteamLaunch\0AppId=12\0")
    process(proc, 12, "other", b"other\0AppId=99\0")
    process(proc, 13, "game.exe", environ=b"A=1\0SteamAppId=7\0", threads=["game.exe", "AMD FSR Interpo"])
    process(proc, 14, "game.exe", environ=b"SteamGameId=12\0", threads=["XeSS-FG Present"])
    process(proc, 15, "gamescope-wl")
    process(proc, 16, "mangoapp", b"mangoapp\0", b"MANGOHUD_CONFIGFILE=%s\0" % str(config).encode())
    process(proc, 17, "mangoapp")
    process(proc, 18, "wineserver", cwd=f"/tmp/.wine-1000/server-{info.st_dev:x}-{info.st_ino:x}")
    assert ask(detector.running_games) == {"7", "12"}
    assert (ask(detector.generator, "7"), ask(detector.generator, "12"), ask(detector.generator, "1")) == ("FSR", "XeSS", "")
    assert ask(detector.fps_counter) == (True, {"16"}, "no_display")
    assert ask(detector.wine_running, prefix) is True


@needs_helper
@pytest.mark.parametrize("size", [0, 1, 16383, 16384, 16385, 32768, 100_000])
def test_long_environments_are_read_to_the_end(both, size):
    """Proton games have many variables."""
    proc, ask = both
    process(proc, 13, "game.exe", environ=b"A" * size + b"\0SteamAppId=7\0", threads=["AMD FSR Interpo"])
    process(proc, 14, "game.exe", environ=b"SteamAppId=8\0", threads=["XeSS-FG Present"])
    assert ask(detector.generator, "7") == "FSR" and ask(detector.generator, "8") == "XeSS"


@needs_helper
def test_a_line_break_in_a_path_does_not_end_the_answer(both, tmp_path):
    proc, _ = both
    process(proc, 16, "mangoapp", b"mangoapp\0", b"MANGOHUD_CONFIGFILE=/a\tb\nc\0")
    helper = native.Helper(BIN, str(proc))
    assert helper.ask("counter") == "0\t16\t/a b c" and helper.ask("games") == ""
    helper.close()


@needs_helper
@pytest.mark.parametrize("seed", range(60))
def test_rust_and_python_agree(both, tmp_path, seed):
    proc, ask = both
    dice = random.Random(seed)
    prefix = tmp_path / "pfx"
    prefix.mkdir()
    info = prefix.stat()
    place = f"server-{info.st_dev:x}-{info.st_ino:x}"
    (tmp_path / "conf").write_text("preset=1\n")
    pieces = [b"SteamLaunch", b"AppId=7", b"AppId=70", b"AppId=", b"AppId=7x", b"xAppId=7", b"SteamAppId=7", b"SteamGameId=70", b"SteamAppId=", b"\xff\xfe", b"",
              b"MANGOHUD_CONFIGFILE=" + str(tmp_path / "conf").encode(), b"MANGOHUD_CONFIGFILE=", b"MANGOHUD_CONFIGFILE=/nowhere", b"steamlaunch", b"A\nB"]
    names = ["gamescope-wl", "gamescope", "mangoapp", "mangoapp2", "wineserver", "wineserver64", "AMD FSR Interpo", "AMD ML Interpol", "XeSS-FG Present", "xess-fg present", "AMD FSR Present", "XeSS-FG", "winedevice.exe", "reaper", ""]

    def some():
        return b"\0".join(dice.choice(pieces) for _ in range(dice.randint(0, 5))) + b"\0" * dice.randint(0, 1)

    for pid in dice.sample(range(1, 5000), dice.randint(0, 12)):
        process(proc, pid, dice.choice(names), some(), some(), dice.choices(names, k=dice.randint(0, 3)),
                dice.choice([None, f"/tmp/{place}", "/tmp/server-1-1", f"/tmp/{place}0", "/"]))
        for name in dice.sample(["comm", "cmdline", "environ"], dice.choice([0, 0, 0, 1])):
            (proc / f"{pid}/{name}").unlink()  # it ended in between
    (proc / "self").mkdir()
    (proc / "12a").mkdir()
    ask(detector.running_games)
    ask(detector.wine_running, prefix)
    for appid in ("7", "70", "8"):
        ask(detector.generator, appid)
    ask(detector.fps_counter)


@needs_helper
def test_one_process_answers_everybody(monkeypatch):
    helper, answers = native.Helper(BIN), []
    monkeypatch.setattr(native, "helper", helper)
    detector.running_games()
    first = helper._process.pid

    def ask(number):
        answers.append((number % 2, helper.ask(*(("games",) if number % 2 else ("counter",))).count("\t")))

    threads = [threading.Thread(target=ask, args=(number,)) for number in range(40)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sorted(answers) == [(0, 2)] * 20 + [(1, 0)] * 20 and helper._process.pid == first
    assert helper.ask("nonsense") == "?" and helper.ask("games\ncounter") is None
    process = helper._process
    helper.close()
    assert process.returncode is not None and helper._process is None


def test_stopping_the_plugin_stops_the_helper(rig, tmp_path, monkeypatch):  # noqa: F811
    helper = script(tmp_path, "while read a; do echo yes; done")
    monkeypatch.setattr(native, "helper", helper)
    assert helper.ask("games") == "yes"
    asyncio.run(rig.engine.stop())
    assert helper._process is None


@needs_helper
def test_it_ends_with_the_plugin():
    helper = native.Helper(BIN)
    helper.ask("games")
    helper._process.stdin.close()
    assert helper._process.wait(5) == 0


@needs_helper
def test_an_update_can_overwrite_the_running_helper(tmp_path):
    """Decky 4.0.0 and older unpack a ZIP over the running plugin. Linux refuses to write to a running program, and then Decky hangs."""
    path = tmp_path / "plugin/helper"
    path.parent.mkdir()
    shutil.copy2(BIN, path)
    with zipfile.ZipFile(tmp_path / "update.zip", "w") as update:
        update.write(BIN, "helper")
    helper = native.Helper(path)
    for _ in range(3):  # also after each new start
        assert helper.ask("games") is not None
        process = helper._process
        assert list(path.parent.iterdir()) == [path] and path.read_bytes() == BIN.read_bytes() and os.access(path, os.X_OK)
        zipfile.ZipFile(tmp_path / "update.zip").extractall(path.parent)
        assert helper.ask("games") is not None and helper._process is process
        helper.close()


@needs_helper
@pytest.mark.parametrize("broken", ["copy2", "replace"])
def test_it_works_where_its_file_cannot_be_changed(tmp_path, monkeypatch, broken):
    path = tmp_path / "plugin/helper"
    path.parent.mkdir()
    shutil.copy2(BIN, path)

    def fail(*_):
        raise OSError("No space left on device")

    monkeypatch.setattr(native.shutil if broken == "copy2" else native.os, broken, fail)
    helper = native.Helper(path)
    assert helper.ask("games") is not None and list(path.parent.iterdir()) == [path]
    helper.close()


# ---------------------------------------------------------------- without it


@pytest.mark.parametrize("text", ["exit 1", "read a; printf half"])
def test_a_broken_helper_is_given_up(tmp_path, text):
    helper = script(tmp_path, f"echo x >> {tmp_path}/starts\n{text}")
    answers = [helper.ask("games") for _ in range(10)]
    assert set(answers) == {None} and (tmp_path / "starts").read_text().count("x") == native.TRIES and not helper._process


def test_a_hanging_helper_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "WAIT", 0.1)
    helper = script(tmp_path, "exec sleep 60")
    assert helper.ask("games") is None and not helper._process


def test_it_starts_again_after_a_crash(tmp_path):
    helper = script(tmp_path, "read a; echo one; exit 1")
    assert helper.ask("games") == "one"
    helper._process.wait(5)
    assert [helper.ask("games") for _ in range(2)] == [None, "one"] and helper._tries == native.TRIES
    helper.close()


def test_a_missing_helper_changes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(native, "helper", native.Helper(tmp_path / "nothing"))
    process(tmp_path, 10, "reaper", b"reaper\0SteamLaunch\0AppId=7\0")
    monkeypatch.setattr(detector, "_PROC", tmp_path)
    assert detector.running_games(tmp_path) == {"7"} and detector.fps_counter(tmp_path) == (False, set(), "")
    assert detector.generator("7", tmp_path) == "" and detector.wine_running(tmp_path, tmp_path) is False


def test_a_lost_permission_is_set_again(tmp_path):
    helper = script(tmp_path, "while read a; do echo yes; done")
    (tmp_path / "helper").chmod(0o644)
    assert helper.ask("games") == "yes"
    helper.close()


def test_the_plugin_looks_where_the_helper_is_built():
    """Otherwise Python would do its work, and nobody would notice."""
    assert native.helper._command == [str(BIN)]


def test_both_know_the_same_threads():
    source = (BIN.parent.parent / "rust/src/main.rs").read_text()
    assert all(f'(b"{comm}", "{name}")' in source for comm, name in detector._GENERATORS.items())
    assert source.count(', "FSR")') + source.count(', "XeSS")') == len(detector._GENERATORS)
