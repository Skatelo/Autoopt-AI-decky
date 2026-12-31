""""Hidden cores" report: what is switched off on this PC and what could switch it on."""
import sys as _sys
import types
from pathlib import Path

import pytest

stub = types.ModuleType("decky")
stub.logger = __import__("logging").getLogger("decky-stub")
_sys.modules.setdefault("decky", stub)

from py_modules.autoopt import cores  # noqa: E402

PCI_IDS = """\
1002  Advanced Micro Devices, Inc. [AMD/ATI]
\t13fe  BC-250
\t163f  VanGogh [Steam Deck]
10de  NVIDIA Corporation
\t1f0a  TU106 [GeForce GTX 1650]
\t2803  AD107 [GeForce RTX 4060]
\t2488  GA104 [GeForce RTX 3070]
\t2d04  GB206 [GeForce RTX 5060 Ti]
\t9999  Mystery card
8086  Intel Corporation
\t56a1  DG2 [Arc A750]
"""
AMDGPU_IDS = "13FE,\tC0,\tBC-250\n163F,\tC4,\tVanGogh\n"


def make_sys(tmp: Path, cpus="0-7", online="0-7", smt_control="on", smt_active="1", gpus=()):
    """Build a small /sys tree. gpus = [(vendor, device, width, max_width)]."""
    root = tmp / "sys"
    cpu_root = root / "devices/system/cpu"
    for name, value in (("present", cpus), ("online", online)):
        (cpu_root).mkdir(parents=True, exist_ok=True)
        (cpu_root / name).write_text(value + "\n")
    (cpu_root / "smt").mkdir(exist_ok=True)
    (cpu_root / "smt/control").write_text(smt_control + "\n")
    (cpu_root / "smt/active").write_text(smt_active + "\n")
    for index in cores._threads(cpus):
        topo = cpu_root / f"cpu{index}/topology"
        topo.mkdir(parents=True, exist_ok=True)
        (topo / "core_id").write_text(str(index % 4) + "\n")
        (topo / "physical_package_id").write_text("0\n")
    for position, (vendor, device, width, max_width) in enumerate(gpus):
        base = root / f"bus/pci/devices/0000:{position:02x}:00.0"
        base.mkdir(parents=True, exist_ok=True)
        (base / "class").write_text("0x030000\n")
        (base / "vendor").write_text(f"0x{vendor}\n")
        (base / "device").write_text(f"0x{device}\n")
        (base / "revision").write_text("0xa1\n")
        (base / "current_link_width").write_text(f"{width}\n")
        (base / "max_link_width").write_text(f"{max_width}\n")
    share = tmp / "share"
    (share / "hwdata").mkdir(parents=True, exist_ok=True)
    (share / "hwdata/pci.ids").write_text(PCI_IDS)
    (share / "libdrm").mkdir(parents=True, exist_ok=True)
    (share / "libdrm/amdgpu.ids").write_text(AMDGPU_IDS)
    return root, share


def check(tmp_path, **kwargs):
    root, share = make_sys(tmp_path, **kwargs)
    return cores.report(root, share)["findings"]


def find(findings, text):
    return next(item for item in findings if text in item["label"])


def test_a_steam_deck_has_nothing_switched_off(tmp_path):
    findings = check(tmp_path, gpus=[("1002", "163f", 16, 16)])
    cpu = find(findings, "CPU")
    assert cpu["state"] == "on" and "8 threads" in cpu["label"] and "4 cores" in cpu["label"]
    gpu = find(findings, "Steam Deck chip, nothing switched off")
    assert gpu["state"] == "none" and not gpu["url"]
    assert not any(item["state"] in {"possible", "blocked"} for item in findings)


def test_smt_switched_off_is_reported_with_what_to_do(tmp_path):
    findings = check(tmp_path, online="0-3", smt_control="off", smt_active="0")
    assert len(findings) == 1  # not a second time as offline threads
    assert findings[0]["state"] == "blocked"
    assert "hiding 4 threads" in findings[0]["label"]
    assert "smt/control" in findings[0]["detail"] and "not the BIOS" in findings[0]["detail"]


def test_threads_that_are_offline_are_reported(tmp_path):
    finding = find(check(tmp_path, online="0-3"), "offline")
    assert finding["state"] == "blocked"
    assert "4 of 8 threads" in finding["label"]


def test_processors_without_smt_are_not_a_problem(tmp_path):
    findings = check(tmp_path, smt_control="notsupported", smt_active="0")
    assert find(findings, "multithreading not available")["state"] == "none"
    assert not any(item["state"] == "blocked" for item in findings)
    assert "BIOS" in findings[0]["detail"]  # Linux reports the same when the BIOS has it off


def test_smt_forced_off_by_a_boot_option(tmp_path):
    assert "nosmt=force" in check(tmp_path, smt_control="forceoff", smt_active="0")[0]["detail"]


@pytest.mark.parametrize(
    "device, expected",
    [
        ("2803", "RTX 40"),  # RTX 4060, Ada
        ("1f0a", "GTX 16"),  # GTX 1650 on the TU106 die
    ],
)
def test_nvidia_cards_that_can_gain_cores_point_to_the_tool(tmp_path, device, expected):
    findings = check(tmp_path, gpus=[("10de", device, 16, 16)])
    finding = find(findings, expected)
    assert finding["state"] == "possible"
    assert finding["url"] == cores.NVIDIA_TOOL
    assert "USB stick" in finding["detail"]
    assert "power-off" in finding["detail"]


@pytest.mark.parametrize(
    "device, text",
    [("2488", "RTX 30, no cores"), ("2d04", "RTX 50, not supported"), ("9999", "not in nv-uefi-unlocker")],
)
def test_nvidia_cards_with_nothing_to_unlock_say_so(tmp_path, device, text):
    finding = find(check(tmp_path, gpus=[("10de", device, 16, 16)]), text)
    assert finding["state"] == "none"


def test_a_short_pcie_link_is_flagged(tmp_path):
    findings = check(tmp_path, gpus=[("10de", "2803", 8, 16)])
    link = find(findings, "PCIe link is x8 of x16")
    assert link["state"] == "blocked"
    assert "Reseat" in link["detail"]


def test_a_full_pcie_link_is_not_flagged(tmp_path):
    findings = check(tmp_path, gpus=[("10de", "2803", 16, 16)])
    assert not any("PCIe" in item["label"] for item in findings)


def test_bc250_points_to_its_own_tool(tmp_path):
    finding = find(check(tmp_path, gpus=[("1002", "13fe", 16, 16)]), "BC-250")
    assert finding["state"] == "possible" and finding["url"] == cores.BC250_TOOL
    assert "40 compute units" in finding["detail"]


def test_amd_radeon_and_intel_have_no_unlock(tmp_path):
    assert find(check(tmp_path, gpus=[("1002", "73bf", 16, 16)]), "AMD graphics")["state"] == "none"
    assert find(check(tmp_path, gpus=[("8086", "56a1", 16, 16)]), "Intel graphics")["state"] == "none"


def test_a_virtual_adapter_is_skipped(tmp_path):
    findings = check(tmp_path, gpus=[("1013", "00b8", 0, 0)])
    assert not any("PCIe" in item["label"] for item in findings)
    assert len([item for item in findings if "CPU" not in item["label"]]) == 0


def test_an_empty_system_does_not_raise(tmp_path):
    assert cores.report(tmp_path / "nothing", tmp_path) == {"findings": []}


def test_a_failing_part_does_not_hide_the_other(tmp_path, monkeypatch):
    root, share = make_sys(tmp_path, gpus=[("1002", "163f", 16, 16)])

    def boom(*args, **kwargs):
        raise OSError("no /sys here")

    monkeypatch.setattr(cores, "cpu", boom)
    findings = cores.report(root, share)["findings"]
    assert find(findings, "Steam Deck")["state"] == "none"


def test_a_single_number_in_a_cpu_list_works(tmp_path):
    findings = check(tmp_path, cpus="0", online="0", smt_control="on", smt_active="1")
    finding = find(findings, "CPU: all 1 threads are on")
    assert finding["state"] == "on" and "one thread per core" in finding["label"]


def test_one_thread_per_core_is_worded_as_such(tmp_path):
    findings = check(tmp_path, cpus="0-3", online="0-3", smt_control="on", smt_active="1")
    assert "one thread per core" in find(findings, "CPU")["label"]


def test_a_missing_online_list_still_reports_the_cpu(tmp_path):
    root, share = make_sys(tmp_path)
    (root / "devices/system/cpu/online").unlink()
    findings = cores.report(root, share)["findings"]
    assert find(findings, "CPU")["state"] == "on"


def test_non_graphics_pci_devices_and_bad_ids_are_skipped(tmp_path):
    root, share = make_sys(tmp_path, gpus=[("1002", "163f", 16, 16)])
    for name, files in {
        "0000:00:1f.3": {"class": "0x040300", "vendor": "0x8086", "device": "0x7ad0"},
        "0000:00:02.1": {"class": "0x030000", "vendor": "0x10de", "device": None},
        "0000:00:02.2": {"class": "0x030000", "vendor": "0x10de", "device": "0xzzzz"},
        "0000:00:02.3": {"class": "0x030000", "vendor": "0x1234", "device": "0x5678"},
    }.items():
        base = root / "bus/pci/devices" / name
        base.mkdir(parents=True, exist_ok=True)
        for key, value in files.items():
            if value:
                (base / key).write_text(value + "\n")
    findings = cores.report(root, share)["findings"]
    labels = [item["label"] for item in findings if "CPU" not in item["label"]]
    assert labels == ["AMD Steam Deck: Steam Deck chip, nothing switched off"]
