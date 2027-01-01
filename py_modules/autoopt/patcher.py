"""Validate the AI's plan and apply it without disturbing the rest of a file.

Nothing is re-serialised: every edit replaces the exact characters of one value,
so comments, ordering, spacing, line endings and encoding survive untouched.
"""
from __future__ import annotations

import codecs
import json
import os
import re
import stat
import struct
import time
import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from . import clarity
from .detector import REGISTRY, ConfigFile, is_protected, registry_lines, safe_target, words
from .store import atomic_write, load_json

MAX_EDITS = 80
MAX_XML_DEPTH = 40


class PlanError(ValueError):
    """The AI's answer is not the strict JSON plan that was asked for."""


class PatchError(Exception):
    """A file could not be patched safely; nothing was written."""


class Reject(Exception):
    """One edit is not acceptable; the rest of the plan may still be."""


# ---------------------------------------------------------------- the AI's plan

DRIVER_SCHEMA = {
    "type": "array",
    "items": {
        "type": "object",
        "additionalProperties": False,
        "required": ["name", "reason"],
        "properties": {"name": {"type": "string"}, "reason": {"type": "string"}},
    },
}

PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["edits", "driver", "summary", "tested", "sources"],
    "properties": {
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["file", "section", "key", "value", "reason"],
                "properties": {
                    name: {"type": "string"} for name in ("file", "section", "key", "value", "reason")
                },
            },
        },
        "driver": DRIVER_SCHEMA,
        "summary": {"type": "string"},
        "tested": {"type": "boolean"},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
}


def json_answer(text: str, wanted: str) -> dict:
    text = text.strip()
    fence = re.fullmatch(r"```(?:json)?\s*\n(.*)\n```", text, re.S)
    try:
        plan = json.loads(fence.group(1) if fence else text)
    except (ValueError, RecursionError):
        raise PlanError("answer is not valid JSON") from None
    if not isinstance(plan, dict) or not isinstance(plan.get(wanted), list):
        raise PlanError(f"answer has no {wanted} list")
    return plan


def _summary(plan: dict) -> dict:
    sources, driver = plan.get("sources"), plan.get("driver")
    return {
        "driver": [
            {"name": item["name"], "reason": str(item.get("reason") or "")[:200]}
            for item in (driver if isinstance(driver, list) else []) if isinstance(item, dict) and isinstance(item.get("name"), str)
        ],
        "summary": str(plan.get("summary") or "")[:500],
        "tested": plan.get("tested") is True,
        "sources": [s for s in sources if isinstance(s, str)][:20] if isinstance(sources, list) else [],
    }


def parse_plan(text: str) -> dict:
    plan = json_answer(text, "edits")
    if len(plan["edits"]) > MAX_EDITS:
        raise PlanError("answer has too many edits")
    edits = []
    for item in plan["edits"]:
        if not isinstance(item, dict):
            raise PlanError("edit is not an object")
        edit = {name: item.get(name, "") for name in ("file", "section", "key", "value", "reason")}
        if isinstance(edit["value"], bool):
            edit["value"] = "true" if edit["value"] else "false"
        elif isinstance(edit["value"], (int, float)):
            edit["value"] = str(edit["value"])
        if not all(isinstance(value, str) for value in edit.values()) or not edit["file"] or not edit["key"]:
            raise PlanError("edit has missing or invalid fields")
        edits.append(edit)
    return {"edits": edits, **_summary(plan)}


MAX_ADVICE = 25
ADVICE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["settings", "driver", "summary", "tested", "sources"],
    "properties": {
        "settings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "value", "reason"],
                "properties": {name: {"type": "string"} for name in ("name", "value", "reason")},
            },
        },
        "driver": DRIVER_SCHEMA,
        "summary": {"type": "string"},
        "tested": {"type": "boolean"},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
}


def parse_advice(text: str) -> dict:
    """Settings for the player to choose in the game's own menu."""
    plan = json_answer(text, "settings")
    settings = []
    for item in plan["settings"][:MAX_ADVICE]:
        fields = [item.get(name) if isinstance(item, dict) else None for name in ("name", "value", "reason")]
        if not all(isinstance(value, str) for value in fields) or not fields[0].strip() or not fields[1].strip():
            raise PlanError("setting has missing or invalid fields")
        settings.append({"key": fields[0].strip()[:80], "new": fields[1].strip()[:80], "reason": fields[2].strip()[:200]})
    return {"settings": settings, **_summary(plan)}


# ---------------------------------------------------------------- reading files


@dataclass
class Entry:
    section: str
    key: str
    value: str
    start: int
    end: int
    kind: str  # "text" (ini/cfg), the JSON type: "string", "number", "bool", or the registry type: "dword", "double"
    name: str  # what the setting is about, for rule matching


def decode(data: bytes) -> tuple[str, str, bytes]:
    """Return text, encoding and BOM such that BOM + text.encode(encoding) == data."""
    for bom, encoding in (
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if data.startswith(bom):
            try:
                return data[len(bom):].decode(encoding), encoding, bom
            except UnicodeDecodeError:
                raise PatchError("damaged text encoding") from None
    if data.startswith(b"<\0"):  # Elden Ring writes UTF-16 XML without a byte order mark
        try:
            return data.decode("utf-16-le"), "utf-16-le", b""
        except UnicodeDecodeError:
            raise PatchError("damaged text encoding") from None
    if b"\0" in data:
        raise PatchError("not a text file")
    try:
        return data.decode("utf-8"), "utf-8", b""
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1", b""


_LINE = re.compile(r"[^\r\n]+")
_SECTION = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:[;#].*)?$")
_KEY_VALUE = re.compile(r"^(\s*)([^\s=;#/\[\]\"'+!-][^=]*?)(\s*=\s*)(.*)$")
_VALUE = re.compile(r"^(?P<q>[\"']?)(?P<v>.*?)(?P=q)(?:\s*[,;])?(?:\s+(?:;|#|//).*)?\s*$")
_CFG_LINE = re.compile(
    r'^(\s*(?:(?:seta|sets|setu|set)\s+)?"?)([A-Za-z_][\w.\-]*)("?\s+"?)([^"]+?)("?\s*(?:(?://|#|;).*)?)$'
)


def _ini_entries(text: str, cfg: bool) -> list[Entry]:
    entries, section = [], ""
    for line_match in _LINE.finditer(text):
        line, base = line_match.group(), line_match.start()
        if len(line) > 2000:
            continue
        header = _SECTION.match(line)
        if header:
            section = header.group(1).strip()
            continue
        match = _KEY_VALUE.match(line)
        if match:
            key, start = match.group(2).strip(), match.start(4)
            inner = _VALUE.match(match.group(4))
            value, start = inner.group("v"), start + inner.start("v")
        elif cfg and (match := _CFG_LINE.match(line)):
            key, value, start = match.group(2), match.group(4), match.start(4)
        else:
            continue
        entries.append(Entry(section, key, value, base + start, base + start + len(value), "text", key))
    return entries


def _json_entries(text: str) -> list[Entry]:
    """List every scalar with its exact position. ``text`` is already known to be valid."""
    space = re.compile(r"[ \t\r\n]*")
    decoder = json.JSONDecoder()
    entries: list[Entry] = []

    def skip(i: int) -> int:
        return space.match(text, i).end()

    def walk(i: int, pointer: str) -> int:
        i = skip(i)
        if text[i] in "{[":
            is_object, close, index = text[i] == "{", "}" if text[i] == "{" else "]", 0
            first = len(entries)
            i = skip(i + 1)
            while text[i] != close:
                if is_object:
                    key, i = decoder.raw_decode(text, i)
                    i = skip(i) + 1  # past the colon
                    part = key.replace("~", "~0").replace("/", "~1")
                else:
                    part, index = str(index), index + 1
                i = skip(walk(i, f"{pointer}/{part}"))
                if text[i] == ",":
                    i = skip(i + 1)
            # {"name": "MotionBlur", "value": 1} is about motion blur, not about "value".
            own = [e for e in entries[first:] if e.section == pointer]
            label = next((e.value for e in own if e.key.lower() in ("name", "id", "key") and e.kind == "string"), "")
            for entry in own if label else ():
                if entry.key.lower() in ("value", "current", "currentvalue", "index"):
                    entry.name = f"{label} {entry.key}"
            return i + 1
        value, end = decoder.raw_decode(text, i)
        if value is not None:
            kind = "bool" if isinstance(value, bool) else "string" if isinstance(value, str) else "number"
            section, _, key = pointer.rpartition("/")
            key = key.replace("~1", "/").replace("~0", "~")
            shown = value if kind == "string" else text[i:end]
            entries.append(Entry(section, key, shown, i, end, kind, key))
        return end

    walk(0, "")
    return entries


_XML_TOKEN = re.compile(
    r"<!--.*?-->|<\?.*?\?>|"
    r"<(?P<close>/?)(?P<tag>[A-Za-z_][\w:.\-]*)"
    r"(?P<attributes>(?:\s+[\w:.\-]+\s*=\s*(?:\"[^\"<]*\"|'[^'<]*'))*)\s*(?P<empty>/?)>",
    re.S,
)
_XML_ATTRIBUTE = re.compile(r"([\w:.\-]+)\s*=\s*([\"'])(.*?)\2", re.S)


def _xml_entries(text: str) -> list[Entry]:
    """List every value with its exact position. Handles the three common layouts:
    ``<Shadow>HIGH</Shadow>``, ``<Shadow value="2"/>`` and ``<Property name="Shadow" value="2"/>``.
    Doctypes, CDATA and anything malformed are refused."""
    entries: list[Entry] = []
    # path, tag, label, start of the content, has child elements, how often each child tag appeared, first own entry
    stack: list[list] = [["", "", "", 0, True, {}, 0]]
    position = 0
    while (start := text.find("<", position)) >= 0:
        if len(stack) == 1 and text[position:start].strip("\ufeff \t\r\n"):
            raise PatchError("not standard XML")
        token = _XML_TOKEN.match(text, start)
        if not token:
            raise PatchError("not standard XML")
        position, tag = token.end(), token["tag"]
        if not tag:
            continue
        if token["close"]:
            path, opened, label, content, has_children, _, first = stack.pop()
            if not stack or opened != tag or token["attributes"] or token["empty"]:
                raise PatchError("not standard XML")
            raw = text[content:start]
            if not has_children and raw.strip() and "<" not in raw:
                value, key = raw.strip(), label or tag
                offset = content + raw.index(value)
                entries.append(Entry(stack[-1][0], key, value, offset, offset + len(value), "text", key))
            # Larian: <attribute id="MapKey" value="ShadowQuality"/> names its neighbour <attribute id="Value" .../>
            own = [entry for entry in entries[first:] if entry.section == path]
            about = next((entry.value for entry in own if entry.key == "MapKey"), "")
            for entry in own if about else ():
                if entry.key == "Value":
                    entry.name = f"{about} Value"
            continue
        parent = stack[-1]
        parent[4] = True
        count = parent[5][tag] = parent[5].get(tag, 0) + 1
        path = f"{parent[0]}/{tag}" + (f"[{count}]" if count > 1 else "")
        base = token.start("attributes")
        attributes = [
            (match[1], match[3], base + match.start(3)) for match in _XML_ATTRIBUTE.finditer(token["attributes"])
        ]
        label = next((value for name, value, _ in attributes if name.lower() in ("name", "id", "key")), "")
        values = [item for item in attributes if item[0].lower() in ("value", "val")]
        for name, value, offset in values or attributes:
            section, key = (parent[0], label or tag) if values else (path, name)
            entries.append(Entry(section, key, value, offset, offset + len(value), "text", key))
        if not token["empty"]:
            if len(stack) > MAX_XML_DEPTH:  # every level stores its path, so this also bounds memory
                raise PatchError("XML is nested too deeply")
            stack.append([path, tag, label, position, False, {}, len(entries)])
    if len(stack) != 1 or not entries or text[position:].strip("\0 \t\r\n"):
        raise PatchError("not standard XML")
    return sorted(entries, key=lambda entry: entry.start)


_REGISTRY_VALUE = re.compile(r'dword:([0-9a-f]{8})|hex\(4\):((?:[0-9a-f]{2},){7}[0-9a-f]{2})|"([^"\\]*)"')


def _registry_entries(text: str) -> list[Entry]:
    """Graphics values of Wine's user.reg. Unity stores fractions as eight bytes labelled as a number."""
    entries = []
    for section, name, line in registry_lines(text):
        match = _REGISTRY_VALUE.fullmatch(line["value"])
        if not match:
            continue
        start, end = line.span("value")
        if match[1]:
            kind, value = "dword", str(int(match[1], 16))
        elif match[2]:
            kind, value = "double", repr(struct.unpack("<d", bytes.fromhex(match[2].replace(",", "")))[0])
        else:
            kind, value, start, end = "text", match[3], start + 1, end - 1
        key = re.sub(r"_h\d+$", "", name)  # Unity appends a checksum of the name
        entries.append(Entry(section, key, value, start, end, kind, key))
    return entries


def read_entries(text: str, filename: str) -> list[Entry]:
    if filename == REGISTRY:
        return _registry_entries(text)
    suffix, first = Path(filename).suffix.lower(), text.lstrip("\ufeff \t\r\n")[:1]
    if suffix == ".json" or first == "{":
        try:
            json.loads(text)
            return _json_entries(text)
        except (ValueError, RecursionError):
            raise PatchError("not standard JSON") from None
    if first == "<" and suffix not in (".ini", ".cfg"):
        return _xml_entries(text)
    return _ini_entries(text, suffix in (".cfg", ".txt"))


# ---------------------------------------------------------------- rules


@dataclass
class Context:
    """Facts the guardrails depend on. Enforced here, whatever the AI says."""

    stack: list[dict] = field(default_factory=list)
    refresh_hz: int = 60
    pool_limit_mb: int = 2048
    allow_new_keys: bool = True
    own_framegen: bool = False  # the game's own frame generation is on
    pixels: int = 0  # of the screen, 0 if unknown

    @property
    def layered(self) -> bool:
        """Is a tool at work in this game? One that is only installed is no reason to change anything."""
        return any(
            item["active"] and (item["frame_gen"] or item["upscaler"]) and not item.get("builtin") for item in self.stack
        )

    @property
    def external_framegen(self) -> bool:
        return bool(clarity.adders(self.stack))

    @property
    def framegen_is_input(self) -> str:
        """The tool that takes the place of the game's own frame generation, so that must stay available."""
        tools = [] if self.external_framegen else [item["name"] for item in self.stack if item["active"] and item["fg_input"]]
        return tools[0] if tools else ""

    @property
    def upscaler_is_input(self) -> str:
        """The tool that takes the place of the game's own upscaler."""
        return next((item["name"] for item in self.stack if item["active"] and item.get("swaps")), "")


_FRAMEGEN = re.compile(r"frame ?gen|dlss ?g\b|dlss ?fg|(fsr|ffx)( ?\d)*( ?fg|.*frame ?interp)|xe ?(ss ?)?fg|frame ?(interpol|doubl|multipl)|multi ?frame|"
    r"\bm ?fg\b|\bafmf|fluid ?motion")
_GHOSTING = re.compile(
    r"motion ?blur|film ?grain|\bgrain(?! ?quant)|chromatic ?aberr|color ?fringe|depth ?of ?field|\bdof\b"
)
_BLUR = re.compile(r"motion ?blur")
_PART = re.compile(r"sharp|dilate")  # belongs to an upscaler, but 0 does not switch the upscaler off
_ULTRA = re.compile(r"\bultra ?perf")
_VSYNC = re.compile(r"\bv ?sync|vertical ?sync")
_FPS_CAP = re.compile(
    r"(frame ?rate|\bfps|frames?) ?(limit|cap\b)|(max|limit|target|cap) ?(fps|frame ?rate)|frame ?limit"
)
_UPSCALER = re.compile(r"dlss|\bfsr|fidelity ?fx|xe ?ss|upscal|super ?(res|sampling)|\btsr\b|\btaau\b|\banr\b|neural ?render")
_NEVER = re.compile(
    r"resolution ?(size )?(x|y|width|height)\b|\bres ?[xy]\b|(screen|window|display|desired) ?(width|height)|"
    r"^(width|height|resolution|screen ?resolution|set|r set res)$|full ?screen|\bwindow|monitor|adapter|"
    r"display ?(index|id|mode)|\bdevice ?id|vendor ?id|language|locale|password|token|secret|credential|e ?mail|"
    r"(user|player|account|profile|steam|xbox|epic|gog|psn|machine|hardware|session) ?(name|id)\b|nick|"
    r"(display|character|host|save|file|computer) ?name|^(name|id|type|label|template)$|preferred ?display|"
    r"difficulty|subtitle|brightness|gamma|\bhud\b|\bui\b|\bfov\b|field ?of ?view|colou?r ?blind|vibrat|rumble|invert|"
    r"server|address|\burl\b|\bpaths?\b(?! ?trac)|director|folder|bind|\bkey\b|"
    r"screen ?mode|render(er)? ?backend|card ?desc|\bapi\b|config ?source|version|\bexec\b|\balias\b|\bcloud ?(save|sync)|\bvolume$|audio|sound|music|mouse|sensitiv|gamepad|"
    r"controller|\bsave|^default (value|index)|^values?/|screen ?percentage|"
    r"grain ?quant"  # dithering, often mistaken for film grain; turning it off causes colour banding
)
# New console variables may only be added to Unreal's own per-user Engine.ini.
_UE_SECTIONS = {
    "systemsettings", "consolevariables", "/script/engine.renderersettings",
    "/script/engine.streamingsettings", "/script/engine.garbagecollectionsettings",
}
_UE_KEY = re.compile(r"^(r|s|gc|fx|foliage|grass|D3D12)\.[A-Za-z][\w.]*$")
_HISTORY = {  # how much Unreal's anti-aliasing trusts earlier frames: too much ghosts, too little shimmers
    "r.temporalaacurrentframeweight": (0.04, 0.12),
    "r.tsr.velocity.weightclampingsamplecount": (2, 8),
}
_OPAQUE = re.compile(r"(?=.*[A-Fa-f])[0-9A-Fa-f\-]{16,}")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_PLAIN_STRING = re.compile(r"^[A-Za-z0-9][\w .+\-]{0,63}$")
_SWITCHES = {"true": "false", "on": "off", "yes": "no", "enabled": "disabled", "enable": "disable"}


def is_private(entry: Entry) -> bool:
    """Settings that are neither edited nor sent to the AI provider."""
    if entry.section.endswith("/values"):
        return True  # the list of options a setting offers, not a setting
    if _OPAQUE.fullmatch(entry.value.strip()):
        return True  # an account, machine or network ID, whatever its name is
    return bool(_NEVER.search(words(entry.name)) or _NEVER.search(words(entry.key)))


def is_editable(entry: Entry) -> bool:
    """Values this plugin could change at all: numbers, switches and simple words."""
    value = entry.value.strip()
    return not is_private(entry) and bool(entry.kind == "bool" or _NUMBER.match(value) or _PLAIN_STRING.match(value))


def options_for(entry: Entry, entries: list[Entry]) -> list[str]:
    """Some JSON configs list the valid values next to the current one."""
    if entry.kind != "string" or entry.key.lower() != "value":
        return []
    return [e.value for e in entries if e.section == f"{entry.section}/values"]


def as_bool(value: str) -> bool | None:
    value = value.strip().lower()
    if value in _SWITCHES or (_NUMBER.match(value) and float(value) == 1):
        return True
    if value in _SWITCHES.values() or value == "none" or (_NUMBER.match(value) and float(value) == 0):
        return False
    return None


def _match_case(sample: str, value: str) -> str:
    if len(sample) > 1 and sample.isupper():
        return value.upper()
    if sample.islower():
        return value.lower()
    if sample[:1].isupper() and value.islower():
        return value[:1].upper() + value[1:]
    return value


def coerce(entry: Entry, new: str) -> str:
    """Convert ``new`` to the type and style already used in the file, or reject it."""
    old, new = entry.value.strip(), new.strip()
    if entry.kind == "bool" or (entry.kind == "text" and old.lower() in {*_SWITCHES, *_SWITCHES.values()}):
        wanted = as_bool(new)
        if wanted is None:
            raise Reject("expected an on/off value")
        for on, off in _SWITCHES.items():
            if old.lower() in (on, off):
                return _match_case(old, on if wanted else off)
    if entry.kind in ("number", "dword", "double") or (entry.kind == "text" and _NUMBER.match(old)):
        if new.lower() in ("true", "false") and old in ("0", "1"):
            new = "1" if new.lower() == "true" else "0"
        if not _NUMBER.match(old) or not _NUMBER.match(new):
            raise Reject("expected a number")
        if entry.kind == "double":
            return repr(float(new))
        if entry.kind == "dword" and not 0 <= float(new) < 2**31:
            raise Reject("does not fit a registry number")
        if "." not in old:
            if float(new) != int(float(new)):
                raise Reject("expected a whole number")
            return str(int(float(new)))
        return new if "." in new else f"{int(new)}.{'0' * len(old.partition('.')[2])}"
    if not old:
        raise Reject("setting has no value to compare with")
    if not _PLAIN_STRING.match(old) or not _PLAIN_STRING.match(new) or _NUMBER.match(new):
        raise Reject("value does not fit this setting")
    return _match_case(old, new)


def _raw(entry: Entry, value: str) -> str:
    if entry.kind == "dword":
        return f"dword:{int(value):08x}"
    if entry.kind == "double":
        return "hex(4):" + struct.pack("<d", float(value)).hex(",")
    return json.dumps(value, ensure_ascii=False) if entry.kind == "string" else value


def _wants_off(name: str) -> bool | None:
    """True if this effect must be turned off, given that the key may be phrased negatively."""
    return not re.search(r"\b(disable|disabled|no|skip)\b", words(name))


def check(name: str, old: str, new: str, context: Context) -> None:
    """Raise Reject if a value breaks a safety rule."""
    label = words(name)
    if _NEVER.search(label):
        raise Reject("this setting is off limits")
    enabled = as_bool(new)
    active = _wants_off(name) == (enabled is not False)  # does the new value switch the feature on?
    if _FRAMEGEN.search(label):
        if context.external_framegen and active:
            raise Reject("external frame generation is in use")
        if context.framegen_is_input and not active:
            raise Reject(f"{context.framegen_is_input} needs the game's frame generation")
    elif context.layered and (_GHOSTING.search(label) or _VSYNC.search(label)):
        if active:
            raise Reject("conflicts with the detected upscaler or frame generator")
    elif context.own_framegen and _BLUR.search(label):
        if active:
            raise Reject("generated frames smear motion blur")
    elif context.upscaler_is_input and _UPSCALER.search(label) and not _PART.search(label) and not active:
        raise Reject(f"{context.upscaler_is_input} needs the game's upscaler")
    if 0 < context.pixels < 3840 * 2160 and _ULTRA.search(words(new)):
        raise Reject("too few pixels for a clean picture below 4K")
    cap = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:fps|hz)?\s*$", new, re.I)  # menus say "40 FPS"
    if cap and _FPS_CAP.search(label) and 1 < float(cap[1]) < context.refresh_hz:
        raise Reject("FPS cap below the display refresh rate")
    number = float(new) if _NUMBER.match(new) else None
    if number is not None:
        if label == "unity graphics quality" and _NUMBER.match(old) and number > float(old):
            raise Reject("the highest quality level of this game is unknown")
        if label.endswith("pool size") and number > context.pool_limit_mb:
            raise Reject("texture pool larger than the VRAM budget")
        low, high = _HISTORY.get(name.lower(), (number, number))
        if not low <= number <= high:
            raise Reject("would make the picture ghost or shimmer")
        if name.lower().startswith("sg.") and "resolution" not in label and not 0 <= number <= 4:
            raise Reject("outside Unreal's 0-4 scalability range")


def framegen_on(entry: Entry) -> bool:
    """Is this the switch of the game's own frame generation, and is it on?"""
    label, value = words(entry.name), entry.value.strip()
    if not _FRAMEGEN.search(label) or re.search(r"support|available|warn|allow", label) or not is_editable(entry):
        return False
    return _wants_off(entry.name) and (as_bool(value) is True or bool(_NUMBER.match(value)) and float(value) > 1)


def forced_value(entry: Entry, options: list[str], context: Context) -> str | None:
    """The value a conflicting setting must have, or None if there is nothing to enforce."""
    label = words(entry.name)
    if _NEVER.search(label):
        return None
    if _FRAMEGEN.search(label):
        wrong = context.external_framegen
    elif context.layered:
        wrong = _GHOSTING.search(label) or _VSYNC.search(label)
    else:
        wrong = context.own_framegen and _BLUR.search(label)
    if not wrong:
        return None
    if options:
        value = next((option for option in options if as_bool(option) is False), entry.value)
        return value if value != entry.value else None
    try:
        value = coerce(entry, "0" if _wants_off(entry.name) else "1")
    except Reject:
        return None  # named presets: the valid "off" word is unknown, so leave it to the AI
    return value if value != entry.value else None


# ---------------------------------------------------------------- patching


@dataclass
class Patch:
    text: str
    applied: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)


def _find(entries: list[Entry], edit: dict) -> Entry | None:
    key, section = edit["key"].strip().lower(), edit["section"].strip().strip("[]").lower()
    same_key = [e for e in entries if e.key.lower() == key]
    matches = [e for e in same_key if e.section.lower() == section]
    if not matches and not section:
        matches = same_key
    if len(matches) > 1:
        raise Reject("setting appears more than once")
    return matches[0] if matches else None


def patch_text(text: str, filename: str, edits: list[dict], context: Context, unreal: bool = False) -> Patch:
    """Apply edits plus the enforced rules, then prove that nothing else changed."""
    entries = read_entries(text, filename)
    result = Patch(text)
    changes: dict[int, tuple[Entry, str, str]] = {}  # start offset -> entry, value, reason
    additions: dict[str, dict[str, tuple[str, str]]] = {}

    for edit in edits:
        try:
            entry = _find(entries, edit)
            if entry:
                if is_private(entry):
                    raise Reject("this setting is off limits")
                value = coerce(entry, edit["value"])
                check(entry.name, entry.value, value, context)
                options = options_for(entry, entries)
                if options and value not in options:
                    raise Reject("not one of the listed options")
                changes[entry.start] = (entry, value, edit["reason"])
            else:
                section, key, value = edit["section"].strip().strip("[]"), edit["key"].strip(), edit["value"].strip()
                if not (unreal and context.allow_new_keys):
                    raise Reject("setting does not exist in this file")
                if section.lower() not in _UE_SECTIONS or not _UE_KEY.match(key) or not _NUMBER.match(value):
                    raise Reject("not an allowed Unreal console variable")
                check(key, "", value, context)
                additions.setdefault(section, {})[key] = (value, edit["reason"])
        except Reject as error:
            result.rejected.append({**edit, "why": str(error)})

    for entry in entries:
        value = forced_value(entry, options_for(entry, entries), context)
        if value is not None:
            changes[entry.start] = (entry, value, "Prevents ghosting with the upscaler / frame generator in use")

    # Where a config also stores the position of the chosen option, keep both in step.
    for entry, value, _ in list(changes.values()):
        options = options_for(entry, entries)
        index = next((e for e in entries if e.section == entry.section and e.key == "index"), None)
        if index and options.count(entry.value) == 1 and index.value == str(options.index(entry.value)):
            changes[index.start] = (index, str(options.index(value)), "Matches the new value")

    expected = [entry.value for entry in entries]
    for position, entry in reversed(list(enumerate(entries))):
        if entry.start in changes:
            _, value, reason = changes[entry.start]
            if value != entry.value:
                result.text = result.text[: entry.start] + _raw(entry, value) + result.text[entry.end:]
                expected[position] = value
                result.applied.append(
                    {"section": entry.section, "key": entry.key, "old": entry.value, "new": value, "reason": reason}
                )
    result.applied.reverse()

    before = read_entries(result.text, filename)
    if [(e.section, e.key, e.value) for e in before] != [
        (e.section, e.key, value) for e, value in zip(entries, expected)
    ]:
        raise PatchError("edit would have changed unrelated settings")

    for section, values in additions.items():
        result.text = _insert(result.text, section, {key: value for key, (value, _) in values.items()})
        for key, (value, reason) in values.items():
            result.applied.append({"section": section, "key": key, "old": None, "new": value, "reason": reason})
    if additions:
        after = [(e.section, e.key, e.value) for e in read_entries(result.text, filename)]
        added = {(s.lower(), k, v) for s, values in additions.items() for k, (v, _) in values.items()}
        rest = [item for item in after if (item[0].lower(), item[1], item[2]) not in added]
        if rest != [(e.section, e.key, e.value) for e in before] or len(after) - len(rest) != len(added):
            raise PatchError("new settings could not be added cleanly")
    return result


def _insert(text: str, section: str, values: dict[str, str]) -> str:
    """Add lines at the end of a section, creating the section if needed."""
    newline = "\r\n" if "\r\n" in text else "\n"
    lines = "".join(f"{key}={value}{newline}" for key, value in values.items())
    header_end = None
    position = None
    for match in _LINE.finditer(text):
        header = _SECTION.match(match.group())
        if header and header_end is not None:
            break
        if header and header.group(1).strip().lower() == section.lower():
            header_end = match.end()
        if header_end is not None and match.group().strip():
            position = match.end()
    if position is None:
        gap = "" if not text else newline if text.endswith(("\n", "\r")) else newline * 2
        return f"{text}{gap}[{section}]{newline}{lines}"
    return text[:position] + newline + lines[: -len(newline)] + text[position:]


# ---------------------------------------------------------------- backups and writing


def _restored_registry(original: bytes, current: bytes) -> bytes:
    """Games also keep progress in the registry, so only the graphics values go back."""
    before = decode(original)[0]
    text, encoding, bom = decode(current)
    old = {(e.section, e.key): before[e.start : e.end] for e in _registry_entries(before)}
    for entry in reversed(_registry_entries(text)):
        if is_editable(entry):
            text = text[: entry.start] + old.get((entry.section, entry.key), text[entry.start : entry.end]) + text[entry.end:]
    return bom + text.encode(encoding)


class Backups:
    """Pristine originals under ``backups/<appid>/<label>/<relative path>``."""

    def __init__(self, folder: Path):
        self.folder = folder

    def _folder(self, appid: str) -> Path:
        if not (appid.isascii() and appid.isdigit()):
            raise PatchError("invalid AppID")
        return self.folder / appid

    def files(self, appid: str) -> dict[str, str]:
        """Backed-up file ids and the SHA-256 of each original."""
        files = load_json(self._folder(appid) / "manifest.json").get("files")
        return files if isinstance(files, dict) else {}

    def add(self, appid: str, config_id: str, data: bytes) -> None:
        """Store the original once. A later call for the same file changes nothing."""
        files = self.files(appid)
        if config_id in files:
            return
        base = self._folder(appid)
        target = base / config_id
        if not target.resolve().is_relative_to(base.resolve()):
            raise PatchError("backup path leaves the backup folder")
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            atomic_write(target, data)
        # Interrupted before the manifest was written? The file on disk is still the original.
        stored = target.read_bytes()
        files[config_id] = hashlib.sha256(stored).hexdigest()
        atomic_write(base / "manifest.json", json.dumps({"files": files}, indent=2).encode())

    def restore(self, appid: str, roots: dict[str, Path]) -> tuple[list[str], list[str]]:
        """Put every original back. Returns restored ids and problems."""
        restored, problems = [], []
        for config_id, digest in self.files(appid).items():
            label, _, relative = config_id.partition("/")
            root = roots.get(label)
            try:
                if root is None:
                    raise PatchError("game folder not found")
                target = root / relative
                if is_protected(Path(relative)) or ".." in Path(relative).parts:
                    raise PatchError("protected file")
                data = (self._folder(appid) / config_id).read_bytes()
                if hashlib.sha256(data).hexdigest() != digest:
                    raise PatchError("backup is damaged")
                target.parent.mkdir(parents=True, exist_ok=True)
                if os.path.lexists(target) and not safe_target(root, target):
                    raise PatchError("target is not a regular file")
                if not target.parent.resolve().is_relative_to(root.resolve()):
                    raise PatchError("target left the game folder")
                if label == "registry":
                    data = _restored_registry(data, target.read_bytes())
                mode = stat.S_IMODE(target.stat().st_mode) if target.exists() else 0o644
                atomic_write(target, data, mode)
                restored.append(config_id)
            except (OSError, PatchError) as error:
                problems.append(f"{relative}: {error}")
        return restored, problems


@dataclass
class Change:
    config: ConfigFile
    original: bytes
    updated: bytes


def commit(appid: str, changes: list[Change], backups: Backups) -> None:
    """Back up and write all files, or leave every one of them as it was."""
    for change in changes:
        path = change.config.path
        if is_protected(Path(change.config.relative)) or not safe_target(change.config.root, path):
            raise PatchError(f"{path.name} is protected")
        if not os.access(path, os.W_OK):
            raise PatchError(f"{path.name} is read-only")
        if path.read_bytes() != change.original:
            raise PatchError(f"{path.name} changed while it was being optimized")
    for change in changes:
        backups.add(appid, change.config.id, change.original)
    written = []
    try:
        for change in changes:
            path = change.config.path
            mode = stat.S_IMODE(path.stat().st_mode)
            written.append((path, change.original, mode))
            atomic_write(path, change.updated, mode)
            if path.read_bytes() != change.updated:
                raise PatchError(f"{path.name} could not be verified after writing")
    except BaseException:
        for path, original, mode in written:
            if path.read_bytes() != original:
                atomic_write(path, original, mode)
        raise


def now() -> int:
    return int(time.time())
