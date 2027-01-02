"""Apex Neural Rendering for the picture, MAKO for the frames.

ANR brings three tasks: super resolution (sr), ray reconstruction (rr) and frame generation (fg). Its makers let each be
switched alone. MAKO adds frames to whatever the game shows, so with both at work, one guesses from the other's guesses.
Switching ANR's frames off leaves its picture to ANR and the frames to MAKO.

This is the only place where AutoOpt writes into the settings of another tool: one value, which goes back when MAKO is
no longer used for the game. Everything else in the file stays as it is, byte for byte.
"""
from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from . import detector
from .store import atomic_write

NAME = "apex neural rendering"


@dataclass(frozen=True)
class Switch:
    """One value in a settings file. ``section`` is empty in a file without sections."""

    path: Path
    section: str
    key: str
    old: str
    new: str


def switches(scan: detector.Scan) -> list[Switch]:
    """ANR's frame generation, wherever it is on next to ANR's own picture. Without that, nothing of ANR would be left."""
    found = []
    for path in scan.optiscaler:
        if path.name.lower() != "optiscaler.ini":
            continue
        setup = detector._ini(path)
        scales = any(setup.get(f"upscalers.{api}upscaler", "").lower().startswith(NAME) for api in ("dx12", "dx11", "vulkan"))
        frames = setup.get("framegen.fgnvngxreplacement", "").lower().startswith(NAME)
        source = setup.get("framegen.fginput", "")
        if scales and frames and source.lower() == "nvngxfg" and setup.get("framegen.enabled", "").lower() != "false":
            found.append(Switch(path, "framegen", "fginput", source, "NoFG"))
    if scan.optiscaler:  # it brings ANR along, and a second one next to it is not loaded
        return found
    for path in scan.swaps:
        if path.name.lower() != "anr.ini" or path.parent.name.lower() != "anr" or not (path.parent.parent / "_nvngx.dll").exists():
            continue
        setup = detector._ini(path)
        if setup.get("fg", "0") != "0" and any(setup.get(task, "1") != "0" for task in ("sr", "rr")):
            found.append(Switch(path, "", "fg", setup["fg"], "0"))
    return found


def makes_picture(active: dict[str, dict]) -> bool:
    """Does ANR scale the picture of this game? ``active``: the tools in use, as ``detect_stack`` tells them, by their id."""
    return bool(active.get("anr", {}).get("upscaler")) or NAME in active.get("optiscaler", {}).get("uses", "").lower()


_LINE = re.compile(rb"^[ \t]*(?:\[([^\]\r\n]+)\]|(\w+)[ \t]*=[ \t]*([^;\r\n]*?)[ \t]*(?=[;\r\n]|\Z))", re.M)


def replace(data: bytes, section: str, key: str, old: str, new: str) -> bytes:
    """``data`` with the value ``old`` of this setting replaced. Unchanged if it has another value by now."""
    here, spans = "", []
    for line in _LINE.finditer(data):
        if line[1] is not None:
            here = line[1].decode("latin-1").lower()
        elif (here, line[2].decode("latin-1").lower()) == (section, key):
            spans.append((line.span(3), line[3].decode("latin-1")))
    if not spans or spans[-1][1] != old:  # the last one counts
        return data
    start, end = spans[-1][0]
    return data[:start] + new.encode("latin-1") + data[end:]


def undo(root: Path, item: dict) -> bool:
    """Give ANR its frames back. Not if it was removed since: its uninstaller has restored OptiScaler's setting already."""
    path = root / item["file"]
    if item["section"] and not detector._ini(path).get("framegen.fgnvngxreplacement", "").lower().startswith(NAME):
        return False
    return write(root, path, item["section"], item["key"], item["new"], item["old"])


def write(root: Path, path: Path, section: str, key: str, old: str, new: str) -> bool:
    """Was the value changed? The game has to be closed. Raises OSError if the file cannot be written."""
    if not detector.safe_target(root, path):
        return False
    data = path.read_bytes()
    updated = replace(data, section, key, old, new)
    if updated == data:
        return False
    if not os.access(path, os.W_OK):
        raise PermissionError(13, "read-only", str(path))
    atomic_write(path, updated, stat.S_IMODE(path.stat().st_mode))
    return True
