"""Look for cores that are switched off and for cut-down graphics links.

Read-only: nothing here writes to sysfs, to the firmware or to a graphics card.
Switching cores on happens before SteamOS starts, at boot, so a plugin cannot
do it; this module says what this PC has, what is off, and what (if anything)
can be done about it.

Sources: the nv-uefi-unlocker compatibility table (docs/compatibility.en.md),
its FAQ, and the BC-250 CU live manager's README.
"""
from __future__ import annotations

import re
from pathlib import Path

from .detector import _read, gpu_name

NVIDIA_TOOL = "https://github.com/physicsdolphin/nv-uefi-unlocker"
BC250_TOOL = "https://github.com/WinnieLV/bc250-cu-live-manager"

# PCI device-ID families of the cards whose graphics cores nv-uefi-unlocker can reach.
_NVIDIA = [
    (0x1E02, 0x1F80, "20", "RTX 20"),
    (0x1F81, 0x1FFF, "16", "GTX 16"),
    (0x2182, 0x21D1, "16", "GTX 16"),
    (0x2200, 0x223F, "30", "RTX 30"),
    (0x2400, 0x25FF, "30", "RTX 30"),
    (0x2600, 0x28FF, "40", "RTX 40"),
]

_NVIDIA_NOTES = {
    "20": (
        "nv-uefi-unlocker (free, open source) can switch whole TPCs and GPCs on: "
        "RTX 2080 Ti 68 to 72 SMs, RTX 2060 TU104 30 to 44 SMs, GTX 1650 TU106 14 to 36 SMs. "
        "Most RTX 20 cards gain nothing. It runs from a USB stick at boot, before the NVIDIA driver loads, "
        "so it cannot be done from inside SteamOS or by this plugin."
    ),
    "16": (
        "nv-uefi-unlocker (free, open source) can switch whole TPCs on: a GTX 1650 TU106 went 14 to 36 SMs "
        "(+157% CUDA cores) and a TU116 GTX 1650 14 to 16 SMs. It runs from a USB stick at boot, before the "
        "NVIDIA driver loads, so it cannot be done from inside SteamOS or by this plugin."
    ),
    "30": (
        "RTX 30 cores cannot be switched on: NVIDIA locked them a different way and nv-uefi-unlocker has "
        "no silicon success on them yet. Nothing is off on your card that can be enabled."
    ),
    "40": (
        "nv-uefi-unlocker can switch on healthy left-off SM blocks on some RTX 40 cards (one RTX 4080 76 to "
        "80 SMs, an RTX 4050 laptop 20 to 24 SMs). It runs from a USB stick at boot, before the driver loads, "
        "so it cannot be done from inside SteamOS or by this plugin. Measured gains are usually 0-3%."
    ),
}

_COMMON_COST = (
    " Every boot repeats it; Secure Boot must be off or the tool's key trusted; a bad block can crash a "
    "game, and a full power-off restores the card."
)


def _threads(text: str) -> list[int]:
    """Expand a CPU list such as "0-3,6" into numbers."""
    out: list[int] = []
    for part in text.split(","):
        if "-" in part:
            low, _, high = part.partition("-")
            if low.isdigit() and high.isdigit() and int(high) - int(low) < 1024:
                out.extend(range(int(low), int(high) + 1))
        elif part.isdigit():
            out.append(int(part))
    return out


def _finding(state: str, label: str, detail: str = "", url: str = "") -> dict:
    """state: on | possible | none | blocked (blocked = off and fixable)."""
    return {"state": state, "label": label, "detail": detail, "url": url}


def cpu(sys: Path) -> list[dict]:
    cpu_root = sys / "devices/system/cpu"
    present = _threads(_read(cpu_root / "present"))
    online = _threads(_read(cpu_root / "online"))
    if not present:
        return []
    cores = set()
    for index in present:
        core = _read(cpu_root / f"cpu{index}/topology/core_id")
        package = _read(cpu_root / f"cpu{index}/topology/physical_package_id")
        if core.isdigit():
            cores.add((package, core))
    count = len(cores) if cores else len(present)
    smt_control = _read(cpu_root / "smt/control").lower()
    findings = []

    if 0 < len(online) < len(present) and smt_control != "off":  # with SMT off, its threads are the offline ones
        findings.append(
            _finding(
                "blocked",
                f"CPU: {len(present) - len(online)} of {len(present)} threads are offline",
                "SteamOS has them switched off. A reboot usually brings them back; "
                "turning one on by hand needs root (echo 1 > /sys/devices/system/cpu/cpuN/online).",
            )
        )
    if smt_control == "off":
        findings.append(
            _finding(
                "blocked",
                f"CPU: multithreading (SMT) is off, hiding {len(present) - len(online)} threads",
                "The system switched it off, not the BIOS. To switch it on, run this in Desktop Mode (needs your "
                "password): echo on | sudo tee /sys/devices/system/cpu/smt/control. Some games run faster with SMT "
                "off, so compare the FPS.",
            )
        )
    elif smt_control in {"forceoff", "notsupported", "notimplemented"}:
        findings.append(
            _finding(
                "none",
                f"CPU: {count} cores, multithreading not available",
                "It was switched off with a boot option (nosmt=force), and only changing that brings it back."
                if smt_control == "forceoff"
                else "Every core is on. Either this processor has no multithreading, or it is off in the BIOS/UEFI "
                "setup: look there for SMT or Hyper-Threading.",
            )
        )
    elif not findings:
        threads = "hyperthreading on" if len(present) > count else "one thread per core"
        findings.append(
            _finding(
                "on",
                f"CPU: all {len(present)} threads are on ({count} cores, {threads})",
                "Modern CPUs have extra cores burnt off at the factory and no tool can switch them on.",
            )
        )
    return findings


def _nvidia_family(device: int) -> tuple[str, str]:
    for low, high, family, name in _NVIDIA:
        if low <= device <= high:
            return family, name
    return "", ""


def gpu(sys: Path, share: Path) -> list[dict]:
    findings = []
    for device_dir in sorted((sys / "bus/pci/devices").glob("*")):
        klass = _read(device_dir / "class").lower().removeprefix("0x")
        if not klass.startswith("03"):
            continue
        vendor = _read(device_dir / "vendor").lower().removeprefix("0x")
        device = _read(device_dir / "device").lower().removeprefix("0x")
        revision = _read(device_dir / "revision").lower().removeprefix("0x")
        if not (vendor and device):
            continue
        try:
            number = int(device, 16)
        except ValueError:
            continue
        name = gpu_name(vendor, device, revision, share)
        if vendor == "10de":
            family, series = _nvidia_family(number)
            if family == "30":
                findings.append(_finding("none", f"{name}: RTX 30, no cores can be switched on", _NVIDIA_NOTES["30"]))
            elif family:
                findings.append(
                    _finding(
                        "possible",
                        f"{name}: hidden {series} cores may be switchable on",
                        _NVIDIA_NOTES[family] + _COMMON_COST,
                        NVIDIA_TOOL,
                    )
                )
            elif 0x2C00 <= number <= 0x2FFF:
                findings.append(
                    _finding(
                        "none",
                        f"{name}: RTX 50, not supported",
                        "RTX 50 cards have no SEC2 stage in their boot chain, so nv-uefi-unlocker has nothing to "
                        "run on. No cores can be switched on.",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "none",
                        f"{name}: not in nv-uefi-unlocker's table",
                        "No way to switch cores on is known for this card.",
                        NVIDIA_TOOL,
                    )
                )
        elif vendor == "1002":
            if number == 0x13FE:
                findings.append(
                    _finding(
                        "possible",
                        f"{name}: BC-250, 24 of 40 CUs and 6 of 8 cores are on",
                        "bc250-cu-live-manager switches on all 40 compute units and the 2 missing CPU cores. "
                        "It needs root, UMR and a driver restart; a cold power-off restores stock. Not in this plugin.",
                        BC250_TOOL,
                    )
                )
            elif number == 0x163F:
                findings.append(
                    _finding(
                        "none",
                        f"{name}: Steam Deck chip, nothing switched off",
                        "Van Gogh has 8 compute units and 4 cores with hyperthreading; no way to switch more on is known.",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "none",
                        f"{name}: AMD graphics, nothing can be switched on",
                        "No published way to switch off AMD shader cores back on exists for Radeon cards.",
                    )
                )
        elif vendor == "8086":
            findings.append(
                _finding(
                    "none",
                    f"{name}: Intel graphics, nothing can be switched on",
                    "No way to switch off Intel graphics cores back on is known.",
                )
            )
        else:
            continue  # virtual or uncommon adapter: nothing to say

        current = _read(device_dir / "current_link_width")
        maximum = _read(device_dir / "max_link_width")
        if current.isdigit() and maximum.isdigit() and 0 < int(current) < int(maximum):
            findings.append(
                _finding(
                    "blocked",
                    f"{name}: PCIe link is x{current} of x{maximum}",
                    "The card is not getting all its lanes, usually because of the slot, a riser or a poor seating. "
                    "Reseat it or move it to the faster slot.",
                )
            )
    return findings


def report(sys: Path = Path("/sys"), share: Path = Path("/usr/share")) -> dict:
    """What is off on this PC and what could switch it on. Never raises."""
    findings: list[dict] = []
    for part in (lambda: cpu(sys), lambda: gpu(sys, share)):
        try:
            findings.extend(part())
        except (OSError, ValueError):
            continue
    return {"findings": findings}
