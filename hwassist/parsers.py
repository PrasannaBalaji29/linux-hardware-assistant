"""Turn messy command output into clean, validated Python dicts.

Pure functions: text in, data out. No command is run here, so they are easy to
test with recorded output. Every string that came from the machine goes through
clean() so control characters / huge strings can't reach the LLM.
"""
from __future__ import annotations

import json
import re
import shlex
from typing import Any, Dict, List, Optional

GIB = 1024 ** 3
MIB = 1024 ** 2
STANDARD_STICK_GB = (1, 2, 4, 8, 16, 32, 64, 128, 256)


class ParseError(ValueError):
    """The text did not look like the output we expected."""


# --------------------------------------------------------------------- helpers
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")


def clean(value: Any, limit: int = 120) -> Optional[str]:
    """Strip control chars, collapse whitespace, cap length. Returns None if empty."""
    if value is None:
        return None
    text = _CTRL.sub(" ", str(value))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    return text[:limit]


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    m = re.search(r"-?\d+", str(value))
    return int(m.group()) if m else None


def _to_float(value: Any) -> Optional[float]:
    if value is None:
        return None
    m = re.search(r"-?\d+(?:\.\d+)?", str(value))
    return float(m.group()) if m else None


def _to_bool(value: Any) -> Optional[bool]:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    s = str(value).strip().lower()
    if s in ("1", "true", "yes"):
        return True
    if s in ("0", "false", "no"):
        return False
    return None


def human_mem(n: Optional[int]) -> Optional[str]:
    """RAM is binary: 17179869184 bytes -> '16 GB'."""
    if n is None:
        return None
    if n >= GIB:
        v = n / GIB
        return ("%d GB" % round(v)) if abs(v - round(v)) < 0.05 else ("%.1f GB" % v)
    return "%d MB" % round(n / MIB)


def human_disk(n: Optional[int]) -> Optional[str]:
    """Disks are sold in decimal units: 512110190592 bytes -> '512 GB'."""
    if n is None:
        return None
    if n >= 10 ** 12:
        v = n / 10 ** 12
        return ("%d TB" % round(v)) if abs(v - round(v)) < 0.05 else ("%.1f TB" % v)
    if n >= 10 ** 9:
        return "%d GB" % round(n / 10 ** 9)
    return "%d MB" % round(n / 10 ** 6)


# ------------------------------------------------------------------------ CPU
def parse_lscpu(text: str) -> Dict[str, Any]:
    kv: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kv.setdefault(k.strip(), v.strip())  # first one wins (hybrid CPUs repeat keys)
    if "CPU(s)" not in kv and "Model name" not in kv:
        raise ParseError("Not lscpu output")
    sockets = _to_int(kv.get("Socket(s)"))
    cps = _to_int(kv.get("Core(s) per socket"))
    max_mhz = _to_float(kv.get("CPU max MHz"))
    hypervisor = clean(kv.get("Hypervisor vendor"))
    return {
        "model_name": clean(kv.get("Model name")) or clean(kv.get("Vendor ID")),
        "vendor": clean(kv.get("Vendor ID")),
        "architecture": clean(kv.get("Architecture")),
        "logical_cpus": _to_int(kv.get("CPU(s)")),
        "physical_cores": sockets * cps if sockets and cps else None,
        "threads_per_core": _to_int(kv.get("Thread(s) per core")),
        "sockets": sockets,
        "max_ghz": round(max_mhz / 1000, 2) if max_mhz else None,
        "l2_cache": clean(kv.get("L2 cache")),
        "l3_cache": clean(kv.get("L3 cache")),
        "virtualization_support": clean(kv.get("Virtualization")),
        "is_virtual_machine": bool(hypervisor),
        "hypervisor": hypervisor,
    }


def parse_proc_cpuinfo(text: str) -> Dict[str, Any]:
    model = None
    count = 0
    for line in text.splitlines():
        if line.startswith("processor"):
            count += 1
        elif line.startswith("model name") and model is None and ":" in line:
            model = clean(line.split(":", 1)[1])
    if not count:
        raise ParseError("Not /proc/cpuinfo")
    return {"model_name": model, "logical_cpus": count}


# ---------------------------------------------------------------------- memory
def parse_free(text: str) -> Dict[str, Any]:
    mem = swap = None
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[0] == "Mem:":
            mem = [int(x) for x in parts[1:] if x.isdigit()]
        elif parts and parts[0] == "Swap:":
            swap = [int(x) for x in parts[1:] if x.isdigit()]
    if not mem or len(mem) < 3:
        raise ParseError("Not `free -b` output")
    return {
        "total_bytes": mem[0],
        "used_bytes": mem[1],
        "available_bytes": mem[5] if len(mem) >= 6 else None,
        "swap_total_bytes": swap[0] if swap else None,
    }


def parse_meminfo(text: str) -> Dict[str, Any]:
    vals: Dict[str, int] = {}
    for line in text.splitlines():
        m = re.match(r"^(\w+):\s+(\d+)\s*kB", line)
        if m:
            vals[m.group(1)] = int(m.group(2)) * 1024
    if "MemTotal" not in vals:
        raise ParseError("Not /proc/meminfo")
    total = vals["MemTotal"]
    avail = vals.get("MemAvailable")
    return {
        "total_bytes": total,
        "used_bytes": (total - avail) if avail is not None else None,
        "available_bytes": avail,
        "swap_total_bytes": vals.get("SwapTotal"),
    }


_UNIT = {"B": 1, "KB": 1024, "MB": MIB, "GB": GIB, "TB": 1024 ** 4}


def parse_dmi_size(value: Optional[str]) -> Optional[int]:
    """'16 GB' -> bytes. 'No Module Installed' / 'Unknown' / '0 GB' -> None."""
    if not value:
        return None
    m = re.match(r"^\s*(\d+)\s*([kKMGT]?i?B)\s*$", value)
    if not m:
        return None
    unit = m.group(2).upper().replace("I", "")
    n = int(m.group(1)) * _UNIT.get(unit, 0)
    return n or None


_DIMM_FORMS = {"dimm", "sodimm", "so-dimm", "fb-dimm", "simm", "camm", "camm2"}
_SOLDERED_FORMS = {"row of chips", "chip", "tsop", "soj", "die"}
_NOT_REAL = {"unknown", "not specified", "none", "to be filled by o.e.m.", "[redacted]"}


def _real(value: Optional[str]) -> Optional[str]:
    v = clean(value)
    return None if v is None or v.lower() in _NOT_REAL else v


def parse_dmidecode_memory(text: str) -> Dict[str, Any]:
    """Parse `dmidecode -t memory` into memory arrays (slots) and devices (modules).

    Serial numbers and asset tags are deliberately NOT extracted.
    """
    arrays: List[Dict[str, Any]] = []
    devices: List[Dict[str, Any]] = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "")):
        title = None
        fields: Dict[str, str] = {}
        for line in block.splitlines():
            if not line.strip():
                continue
            if line[0] not in " \t":
                if title is None and not re.match(r"^(Handle |#|Getting |SMBIOS |Table at|\w+ dmidecode)", line):
                    title = line.strip()
                continue
            if ":" in line:
                k, v = line.strip().split(":", 1)
                fields.setdefault(k.strip(), v.strip())
        if title == "Physical Memory Array":
            use = fields.get("Use", "System Memory")
            if use.lower() == "system memory":
                arrays.append({
                    "max_capacity_bytes": parse_dmi_size(fields.get("Maximum Capacity")),
                    "slots": _to_int(fields.get("Number Of Devices")),
                    "ecc": clean(fields.get("Error Correction Type")),
                })
        elif title == "Memory Device":
            size_raw = fields.get("Size", "")
            installed: Optional[bool]
            if size_raw.lower().startswith("no module"):
                installed = False
            else:
                installed = True if parse_dmi_size(size_raw) else None
            form = clean(fields.get("Form Factor"))
            mtype = _real(fields.get("Type"))
            soldered = bool(installed) and (
                (form or "").lower() in _SOLDERED_FORMS
                or (bool(mtype) and mtype.upper().startswith("LPDDR") and (form or "").lower() not in _DIMM_FORMS)
            )
            devices.append({
                "slot": clean(fields.get("Locator")),
                "installed": installed,
                "size_bytes": parse_dmi_size(size_raw),
                "type": mtype,
                "form_factor": form,
                "speed_mts": _to_int(fields.get("Speed")) if _real(fields.get("Speed")) else None,
                "configured_speed_mts": _to_int(fields.get("Configured Memory Speed") or fields.get("Configured Clock Speed"))
                if _real(fields.get("Configured Memory Speed") or fields.get("Configured Clock Speed")) else None,
                "manufacturer": _real(fields.get("Manufacturer")),
                "part_number": _real(fields.get("Part Number")),
                "soldered_likely": soldered,
            })
    if not arrays and not devices:
        raise ParseError("dmidecode printed no memory tables (normal inside a VM or WSL)")
    return {"arrays": arrays, "devices": devices}


def compute_memory_upgrade(parsed: Dict[str, Any]) -> Dict[str, Any]:
    """Do ALL the arithmetic in code so the LLM never has to."""
    arrays, devices = parsed["arrays"], parsed["devices"]
    installed_devs = [d for d in devices if d["installed"]]
    empty_devs = [d for d in devices if d["installed"] is False]
    slots_total = len(devices) if devices else sum(a["slots"] or 0 for a in arrays)
    installed_bytes = sum(d["size_bytes"] or 0 for d in installed_devs)
    caps = [a["max_capacity_bytes"] for a in arrays if a["max_capacity_bytes"]]
    max_bytes = sum(caps) if caps else None
    all_soldered = bool(installed_devs) and all(d["soldered_likely"] for d in installed_devs)
    notes: List[str] = []
    verdict: str
    largest_gb: Optional[int] = None
    headroom = (max_bytes - installed_bytes) if max_bytes else None
    slots_free = len(empty_devs)

    if all_soldered and slots_free == 0:
        verdict, reason = "no", "The memory chips look soldered to the motherboard, so RAM cannot be added."
    elif slots_free == 0:
        verdict = "no_free_slot"
        reason = "All %d memory slots are already in use; to get more RAM you would replace modules with bigger ones." % slots_total
        if max_bytes and slots_total:
            per = max_bytes / slots_total
            fits = [s for s in STANDARD_STICK_GB if s * GIB <= per]
            largest_gb = fits[-1] if fits else None
    elif headroom is None:
        verdict, reason = "unknown_max", "A free slot exists, but the BIOS did not report a maximum capacity."
    elif headroom <= 0:
        verdict, reason = "no", "The installed memory is already at the maximum the BIOS reports."
    else:
        per = headroom / slots_free
        fits = [s for s in STANDARD_STICK_GB if s * GIB <= per]
        largest_gb = fits[-1] if fits else None
        verdict = "yes" if largest_gb else "no"
        reason = ("You can add memory in the free slot(s)." if largest_gb
                  else "Less than 1 GB of headroom remains.")

    types = sorted({d["type"] for d in installed_devs if d["type"]})
    speeds = sorted({d["configured_speed_mts"] or d["speed_mts"] for d in installed_devs if d["configured_speed_mts"] or d["speed_mts"]})
    forms = sorted({d["form_factor"] for d in installed_devs if d["form_factor"]})
    notes.append("The maximum is what the BIOS reports; the real limit also depends on the CPU, so check the laptop's service manual before buying.")
    if verdict in ("yes", "no_free_slot"):
        notes.append("New modules should match the existing type and speed.")
    if devices and arrays and sum(a["slots"] or 0 for a in arrays) not in (0, len(devices)):
        notes.append("The BIOS slot count and the module list disagree; slot numbers may be unreliable.")

    facts = []
    facts.append("Installed RAM: %s in %d of %d slots." % (human_mem(installed_bytes) or "unknown", len(installed_devs), slots_total))
    if max_bytes:
        facts.append("Maximum RAM reported by the BIOS: %s." % human_mem(max_bytes))
    if largest_gb:
        facts.append("Largest single module you could add or fit: %d GB." % largest_gb)
    facts.append(reason)

    return {
        "can_add_ram": verdict,
        "reason": reason,
        "installed_total_human": human_mem(installed_bytes),
        "installed_bytes": installed_bytes,
        "slots_total": slots_total,
        "slots_used": len(installed_devs),
        "slots_free": slots_free,
        "max_capacity_human": human_mem(max_bytes),
        "max_capacity_bytes": max_bytes,
        "headroom_human": human_mem(headroom) if headroom and headroom > 0 else None,
        "largest_module_gb": largest_gb,
        "memory_type": ", ".join(types) or None,
        "speed_mts": speeds[-1] if speeds else None,
        "form_factor": ", ".join(forms) or None,
        "soldered_likely": all_soldered,
        "modules": [
            {"slot": d["slot"], "size_human": human_mem(d["size_bytes"]), "type": d["type"],
             "speed_mts": d["configured_speed_mts"] or d["speed_mts"], "manufacturer": d["manufacturer"]}
            for d in installed_devs
        ],
        "empty_slots": [d["slot"] for d in empty_devs],
        "facts": facts,
        "notes": notes,
    }


# --------------------------------------------------------------------- storage
def _collect_mounts(dev: Dict[str, Any]) -> List[str]:
    found: List[str] = []
    mp = dev.get("mountpoint")
    if mp:
        found.append(clean(mp))
    for mp in dev.get("mountpoints") or []:
        if mp:
            found.append(clean(mp))
    for child in dev.get("children") or []:
        found.extend(_collect_mounts(child))
    seen, out = set(), []
    for m in found:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def classify_disk(name: str, tran: Optional[str], rota: Optional[bool]) -> Dict[str, Any]:
    n = name.lower()
    if tran == "nvme" or n.startswith("nvme"):
        return {"kind": "NVMe SSD", "is_nvme": True, "is_ssd": True}
    if tran == "usb":
        return {"kind": "USB external drive", "is_nvme": False, "is_ssd": None if rota is None else (not rota)}
    if n.startswith("mmcblk"):
        return {"kind": "eMMC / SD card", "is_nvme": False, "is_ssd": None}
    if tran == "virtio" or n.startswith(("vd", "xvd")):
        return {"kind": "virtual disk", "is_nvme": False, "is_ssd": None}
    if rota is False:
        return {"kind": "SATA SSD" if tran in ("sata", "ata") else "SSD", "is_nvme": False, "is_ssd": True}
    if rota is True:
        return {"kind": "HDD, a spinning hard disk", "is_nvme": False, "is_ssd": False}
    return {"kind": "unknown type", "is_nvme": False, "is_ssd": None}


def parse_lsblk(text: str) -> List[Dict[str, Any]]:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ParseError("lsblk output was not JSON: %s" % exc)
    if not isinstance(data, dict) or "blockdevices" not in data:
        raise ParseError("lsblk JSON has no 'blockdevices'")
    disks = []
    for d in data["blockdevices"] or []:
        name = clean(d.get("name"), 40)
        if not name or d.get("type") != "disk" or name.startswith(("loop", "zram", "ram", "sr", "fd")):
            continue
        size = _to_int(d.get("size"))
        if not size:
            continue
        tran = (clean(d.get("tran"), 20) or "").lower() or None
        rota = _to_bool(d.get("rota"))
        info = classify_disk(name, tran, rota)
        disks.append({
            "name": name,
            "model": clean(d.get("model")),
            "size_bytes": size,
            "size_human": human_disk(size),
            "kind": info["kind"],
            "is_nvme": info["is_nvme"],
            "is_ssd": info["is_ssd"],
            "connection": tran,
            "mountpoints": _collect_mounts(d),
            "partitions": sum(1 for c in d.get("children") or [] if c.get("type") == "part"),
        })
    return disks


# ------------------------------------------------------------------------- GPU
_GPU_CLASS = re.compile(r"VGA compatible controller|3D controller|Display controller", re.I)


def parse_lspci_gpus(text: str) -> List[Dict[str, Any]]:
    gpus = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            parts = shlex.split(line)
        except ValueError:
            continue
        if len(parts) < 4 or not _GPU_CLASS.search(parts[1]):
            continue
        vendor, device = parts[2], parts[3]
        low = vendor.lower()
        if "nvidia" in low:
            likely = "discrete (dedicated graphics card) - likely"
        elif "intel" in low:
            likely = "integrated (built into the CPU) - likely"
        else:
            likely = "unknown (AMD GPUs can be integrated or discrete)"
        gpus.append({
            "pci_slot": clean(parts[0], 20),
            "vendor": clean(vendor),
            "name": clean(device),
            "class": clean(parts[1]),
            "likely_type": likely,
        })
    return gpus


def parse_nvidia_smi(text: str) -> List[Dict[str, Any]]:
    out = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [p.strip() for p in line.rsplit(",", 2)]
        if len(parts) != 3:
            continue
        mem = _to_int(parts[1])
        out.append({
            "name": clean(parts[0]),
            "vram_human": ("%d GB" % round(mem / 1024)) if mem and mem >= 1024 and mem % 1024 == 0
            else ("%d MB" % mem if mem else None),
            "driver_version": clean(parts[2], 40),
        })
    return out


# ------------------------------------------------------------------ misc files
def parse_os_release(text: str) -> Dict[str, Optional[str]]:
    kv: Dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip().strip('"').strip("'")
    return {"pretty_name": clean(kv.get("PRETTY_NAME")) or clean(kv.get("NAME")), "id": clean(kv.get("ID"), 40)}


CHASSIS = {
    "3": "Desktop", "4": "Low-profile desktop", "6": "Mini tower", "7": "Tower",
    "8": "Portable", "9": "Laptop", "10": "Notebook", "13": "All-in-one",
    "14": "Sub-notebook", "30": "Tablet", "31": "Convertible", "32": "Detachable",
    "35": "Mini PC", "36": "Stick PC",
}

real_value = _real  # public alias used by tools.py
