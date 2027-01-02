"""New versions of Apex Neural Rendering that was put into a game with its own installer.

No Decky plugin looks after these files, so AutoOpt does what ANR's install.sh does: replace ``_nvngx.dll`` and ``anr/``,
and keep ``anr.ini``, the record of the installation and the game's own file for the uninstaller. The new folder is
complete before it takes the place of the old one, so a full disk or an error leaves the old version working.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path, PurePosixPath

from . import detector
from .store import atomic_write

DLL = "_nvngx.dll"
RECORD = "anr_standalone_install.json"
KEPT = ("anr.ini", RECORD, "anr_backup")


class Unusable(Exception):
    """The download is not what it should be."""


def folders(root: Path, scan: detector.Scan) -> list[Path]:
    """Where ANR's own installer has put it into this game. Nothing is replaced next to an anti-cheat."""
    found = []
    if scan.anticheat:
        return found
    for path in scan.swaps:
        home = path.parent
        if path.name.lower() == "anr.ini" and home.name == "anr" and (home / RECORD).is_file() and (home.parent / DLL).is_file():
            if not home.is_symlink() and detector.safe_target(root, path) and detector.safe_target(root, home.parent / DLL):
                found.append(home.parent)
    return found


def build(folder: Path) -> str:
    """Tells one version of ANR from another."""
    return hashlib.sha256((folder / DLL).read_bytes()).hexdigest()


def check(archive: zipfile.ZipFile, version: str) -> str:
    """The build inside ANR's ZIP."""
    try:
        about = json.loads(archive.read("anr_package.json"))
        core = hashlib.sha256(archive.read(f"game/{DLL}")).hexdigest()
    except (KeyError, ValueError) as error:
        raise Unusable(f"unexpected content: {error}") from None
    if not isinstance(about, dict) or (about.get("kind"), about.get("version"), about.get("core_sha256")) != ("standalone", version, core):
        raise Unusable("unexpected content")
    return core


def replace(archive: zipfile.ZipFile, folder: Path) -> None:
    """Put the new version into a closed game."""
    now, new, old = folder / "anr", folder / "anr.autoopt-new", folder / "anr.autoopt-old"
    files = [item for item in archive.infolist() if item.filename.startswith("game/anr/") and not item.is_dir()]
    if not files or any(".." in PurePosixPath(item.filename).parts or "\\" in item.filename for item in files):
        raise Unusable("unexpected file names")
    for left in (new, old):  # from a run that was cut off
        shutil.rmtree(left, ignore_errors=True)
    if shutil.disk_usage(folder).free < sum(item.file_size for item in files) * 1.2:
        raise OSError(28, "not enough free space")
    dll = folder / DLL
    try:
        for item in files:
            target = new / PurePosixPath(item.filename).relative_to("game/anr")
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)
        for name in KEPT:
            if (now / name).is_dir():
                shutil.copytree(now / name, new / name, dirs_exist_ok=True)
            elif (now / name).exists():
                shutil.copy2(now / name, new / name)
        os.rename(now, old)
        try:
            os.rename(new, now)
            atomic_write(dll, archive.read(f"game/{DLL}"), stat.S_IMODE(dll.stat().st_mode))
        except BaseException:
            shutil.rmtree(now, ignore_errors=True)
            os.rename(old, now)
            raise
    finally:
        shutil.rmtree(new, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)
