"""The tools the LLM may call.

Each tool is a plain Python function that (1) runs one or more allow-listed
commands through the runner, (2) parses the output, and (3) returns a small
JSON-friendly "envelope":

    {"tool": ..., "ok": bool, "data": {...}, "notes": [...], "sources": [...],
     "error": None | {"type": ..., "message": ..., "hint": ...}}

The LLM sees ONLY this envelope, never raw command output.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

from . import parsers as P
from .runner import (
    DisallowedCommand, FAILED, MISSING_TOOL, NOT_FOUND, PERMISSION_DENIED, TIMEOUT,
)

INSTALL_HINTS = {
    "lspci": "Install it with `sudo apt install pciutils` (Debian/Ubuntu) or `sudo dnf install pciutils` (Fedora).",
    "dmidecode": "Install it with `sudo apt install dmidecode` (Debian/Ubuntu) or `sudo dnf install dmidecode` (Fedora).",
    "lsblk": "Install it with `sudo apt install util-linux`.",
    "lscpu": "Install it with `sudo apt install util-linux`.",
    "nvidia-smi": "It comes with the NVIDIA proprietary driver; without it only basic GPU info is available.",
}
ROOT_HINT = (
    "dmidecode needs root. Run `python -m hwassist --print-sudoers`, add the printed line with "
    "`sudo visudo -f /etc/sudoers.d/hwassist`, then ask again (or start the assistant with sudo)."
)


# ------------------------------------------------------------------ envelopes
def ok(tool: str, data: Dict[str, Any], sources: List[str], notes: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"tool": tool, "ok": True, "data": data, "notes": notes or [], "sources": sources, "error": None}


def fail(tool: str, error_type: str, message: str, hint: Optional[str] = None,
         data: Optional[Dict[str, Any]] = None, sources: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"tool": tool, "ok": False, "data": data or {}, "notes": [], "sources": sources or [],
            "error": {"type": error_type, "message": message, "hint": hint}}


def _hint_for(res, binary: str) -> Optional[str]:
    if res.error_type == MISSING_TOOL:
        return INSTALL_HINTS.get(binary)
    if res.error_type == PERMISSION_DENIED and binary == "dmidecode":
        return ROOT_HINT
    return None


def _fail_from(tool: str, res, binary: str, data=None) -> Dict[str, Any]:
    return fail(tool, res.error_type or FAILED, res.message, _hint_for(res, binary), data, [res.command] if res.command else [])


# ---------------------------------------------------------------------- tools
def get_system_overview(runner, args) -> Dict[str, Any]:
    name = "get_system_overview"
    sources: List[str] = []
    notes: List[str] = []

    def f(path: str) -> Optional[str]:
        r = runner.read_file(path)
        if r.ok:
            sources.append(path)
            return P.real_value(r.stdout.strip())
        return None

    d = "/sys/class/dmi/id/"
    chassis_raw = f(d + "chassis_type")
    data: Dict[str, Any] = {
        "manufacturer": f(d + "sys_vendor"),
        "model": f(d + "product_name"),
        "product_version": f(d + "product_version"),
        "bios_vendor": f(d + "bios_vendor"),
        "bios_version": f(d + "bios_version"),
        "bios_date": f(d + "bios_date"),
        "form_factor": P.CHASSIS.get(chassis_raw or "", None),
    }
    osr = runner.read_file("/etc/os-release")
    if osr.ok:
        sources.append("/etc/os-release")
        data["os"] = P.parse_os_release(osr.stdout)["pretty_name"]
    un = runner.run("uname")
    if un.ok:
        sources.append(un.command)
        data["kernel"] = P.clean(un.stdout)
    if not any(data.get(k) for k in ("manufacturer", "model", "bios_version")):
        notes.append("Manufacturer, model and BIOS details are not exposed on this machine (common in VMs, containers and WSL).")
    if not any(v for v in data.values()):
        return fail(name, NOT_FOUND, "No system information could be read.", sources=sources)
    return ok(name, data, sources, notes)


def get_cpu_info(runner, args) -> Dict[str, Any]:
    name = "get_cpu_info"
    res = runner.run("lscpu")
    if res.ok:
        try:
            return ok(name, P.parse_lscpu(res.stdout), [res.command])
        except P.ParseError as exc:
            return fail(name, "parse_error", str(exc), sources=[res.command])
    fb = runner.read_file("/proc/cpuinfo")
    if fb.ok:
        try:
            return ok(name, P.parse_proc_cpuinfo(fb.stdout), ["/proc/cpuinfo"],
                      ["lscpu was unavailable, so core counts and clock speed are not known."])
        except P.ParseError:
            pass
    return _fail_from(name, res, "lscpu")


def _memory_from_os(runner):
    res = runner.run("free")
    if res.ok:
        try:
            return P.parse_free(res.stdout), res.command, None
        except P.ParseError:
            pass
    fb = runner.read_file("/proc/meminfo")
    if fb.ok:
        try:
            return P.parse_meminfo(fb.stdout), "/proc/meminfo", None
        except P.ParseError:
            pass
    return None, None, res


def get_memory_info(runner, args) -> Dict[str, Any]:
    name = "get_memory_info"
    mem, source, err = _memory_from_os(runner)
    if mem is None:
        return _fail_from(name, err, "free")
    data: Dict[str, Any] = {
        "usable_total_human": P.human_mem(mem["total_bytes"]),
        "used_human": P.human_mem(mem["used_bytes"]),
        "available_human": P.human_mem(mem["available_bytes"]),
        "swap_total_human": P.human_mem(mem["swap_total_bytes"]) if mem["swap_total_bytes"] else None,
        "usable_total_bytes": mem["total_bytes"],
    }
    sources = [source]
    notes: List[str] = []
    dmi = runner.run("dmidecode_memory")
    if dmi.ok:
        try:
            up = P.compute_memory_upgrade(P.parse_dmidecode_memory(dmi.stdout))
            data.update({
                "physically_installed_human": up["installed_total_human"],
                "slots_used": up["slots_used"], "slots_total": up["slots_total"],
                "memory_type": up["memory_type"], "speed_mts": up["speed_mts"],
            })
            sources.append(dmi.command)
        except P.ParseError:
            pass
    if "physically_installed_human" not in data:
        notes.append("The OS reports usable memory, which can be a little lower than the RAM physically installed. "
                     "Exact installed module sizes need dmidecode (root).")
    return ok(name, data, sources, notes)


def get_memory_upgrade_info(runner, args) -> Dict[str, Any]:
    name = "get_memory_upgrade_info"
    res = runner.run("dmidecode_memory")
    if not res.ok:
        mem, _, _ = _memory_from_os(runner)
        partial = {"usable_total_human": P.human_mem(mem["total_bytes"])} if mem else {}
        out = _fail_from(name, res, "dmidecode", data=partial)
        out["error"]["message"] += " Without it the slot count and the maximum supported RAM cannot be determined."
        return out
    try:
        up = P.compute_memory_upgrade(P.parse_dmidecode_memory(res.stdout))
    except P.ParseError as exc:
        return fail(name, "parse_error", str(exc), sources=[res.command],
                    hint="Virtual machines and WSL usually do not expose RAM slot information.")
    if not args.get("include_empty_slots"):
        up.pop("empty_slots", None)
    return ok(name, up, [res.command], up["notes"])


def get_storage_info(runner, args) -> Dict[str, Any]:
    name = "get_storage_info"
    res = runner.run("lsblk")
    if not res.ok:
        return _fail_from(name, res, "lsblk")
    try:
        disks = P.parse_lsblk(res.stdout)
    except P.ParseError as exc:
        return fail(name, "parse_error", str(exc), sources=[res.command])
    data = {
        "disk_count": len(disks),
        "has_nvme": any(d["is_nvme"] for d in disks),
        "has_ssd": any(d["is_ssd"] for d in disks),
        "disks": disks,
    }
    notes = [] if disks else ["No physical disks were reported."]
    if any(d["kind"] == "virtual disk" for d in disks):
        notes.append("Virtual disks cannot tell whether the host storage is SSD or HDD.")
    return ok(name, data, [res.command], notes)


def get_gpu_info(runner, args) -> Dict[str, Any]:
    name = "get_gpu_info"
    sources: List[str] = []
    gpus: List[Dict[str, Any]] = []
    lspci = runner.run("lspci")
    nvidia = runner.run("nvidia_smi")
    if lspci.ok:
        sources.append(lspci.command)
        gpus = P.parse_lspci_gpus(lspci.stdout)
    nv_list = P.parse_nvidia_smi(nvidia.stdout) if nvidia.ok else []
    if nvidia.ok:
        sources.append(nvidia.command)
    if not lspci.ok and not nv_list:
        return _fail_from(name, lspci, "lspci")
    if not gpus and nv_list:  # lspci missing but the NVIDIA driver answered
        gpus = [{"vendor": "NVIDIA Corporation", "name": g["name"], "likely_type": "discrete (dedicated graphics card) - likely"} for g in nv_list]
    nv_iter = iter(nv_list)
    for g in gpus:
        if "nvidia" in (g.get("vendor") or "").lower():
            extra = next(nv_iter, None)
            if extra:
                g["vram_human"] = extra["vram_human"]
                g["driver_version"] = extra["driver_version"]
    notes = ["'Integrated' vs 'discrete' is inferred from the vendor name, so treat it as likely rather than certain."]
    if not gpus:
        notes = ["No graphics device was listed (normal inside a VM or container)."]
    return ok(name, {"gpu_count": len(gpus), "gpus": gpus}, sources, notes)


def _num(runner, base: str, fname: str) -> Optional[int]:
    r = runner.read_file("%s/%s" % (base, fname))
    return P._to_int(r.stdout.strip()) if r.ok else None


def get_battery_info(runner, args) -> Dict[str, Any]:
    name = "get_battery_info"
    batteries, sources = [], []
    for i in range(3):
        base = "/sys/class/power_supply/BAT%d" % i
        status = runner.read_file(base + "/status")
        if not status.ok:
            continue
        sources.append(base)
        full = _num(runner, base, "energy_full") or _num(runner, base, "charge_full")
        design = _num(runner, base, "energy_full_design") or _num(runner, base, "charge_full_design")
        tech = runner.read_file(base + "/technology")
        batteries.append({
            "id": "BAT%d" % i,
            "status": P.clean(status.stdout),
            "charge_percent": _num(runner, base, "capacity"),
            "cycle_count": _num(runner, base, "cycle_count"),
            "health_percent": round(full / design * 100, 1) if full and design else None,
            "technology": P.clean(tech.stdout) if tech.ok else None,
        })
    notes = [] if batteries else ["No battery was found (desktop PC, VM, or the OS does not expose it)."]
    return ok(name, {"has_battery": bool(batteries), "batteries": batteries}, sources, notes)


def get_capabilities(runner, args) -> Dict[str, Any]:
    caps = runner.capabilities()
    unavailable = sorted(k for k, v in caps["commands"].items() if not v)
    hints = [INSTALL_HINTS[b] for b in ("lspci", "dmidecode") if any(k.startswith(b.replace("-", "_")) for k in unavailable) and b in INSTALL_HINTS]
    if not caps["running_as_root"]:
        hints.append("Root-only data (RAM slots) needs the scoped sudo rule: `python -m hwassist --print-sudoers`.")
    return ok("get_capabilities", {**caps, "unavailable_commands": unavailable}, [], hints)


# ------------------------------------------------------------------- registry
@dataclass
class Tool:
    name: str
    description: str
    func: Callable[[Any, Dict[str, Any]], Dict[str, Any]]
    properties: Dict[str, Dict[str, Any]]
    cache_ttl: int = 600  # seconds the agent may reuse the result

    def schema(self) -> Dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {"type": "object", "properties": self.properties, "required": []},
            },
        }


TOOLS: Dict[str, Tool] = {t.name: t for t in (
    Tool("get_system_overview",
         "Laptop/PC manufacturer, model, BIOS version, form factor, Linux distribution and kernel version.",
         get_system_overview, {}),
    Tool("get_cpu_info",
         "CPU model name, physical cores, threads, max clock speed, cache and whether it is a virtual machine.",
         get_cpu_info, {}),
    Tool("get_memory_info",
         "How much RAM the computer has (usable/available/used, swap). Use for 'how much RAM do I have' questions.",
         get_memory_info, {}, cache_ttl=30),
    Tool("get_memory_upgrade_info",
         "RAM slots (used/free), installed module types and speeds, the maximum RAM the BIOS supports, "
         "and how large a module could be added. Use for any RAM upgrade / slots / maximum question.",
         get_memory_upgrade_info,
         {"include_empty_slots": {"type": "boolean", "description": "Also list the names of unused slots."}}),
    Tool("get_storage_info",
         "Physical disks: size, model, whether each is an NVMe SSD, SATA SSD or HDD, and mount points.",
         get_storage_info, {}, cache_ttl=60),
    Tool("get_gpu_info",
         "Graphics cards: vendor, model, integrated vs discrete (likely), and VRAM/driver for NVIDIA cards.",
         get_gpu_info, {}),
    Tool("get_battery_info",
         "Battery charge percent, charging status, cycle count and health (laptops only).",
         get_battery_info, {}, cache_ttl=5),
    Tool("get_capabilities",
         "Which system tools are installed/usable on this machine and whether root access is available. "
         "Use to explain why some information cannot be determined.",
         get_capabilities, {}),
)}


def tool_schemas() -> List[Dict[str, Any]]:
    return [t.schema() for t in TOOLS.values()]


def validate_args(tool: Tool, args: Any) -> Dict[str, Any]:
    """Strictly validate LLM-supplied arguments. Raises ValueError on anything odd."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    unknown = sorted(set(args) - set(tool.properties))
    if unknown:
        raise ValueError("unknown argument(s): %s" % ", ".join(map(str, unknown)))
    clean_args: Dict[str, Any] = {}
    for key, value in args.items():
        kind = tool.properties[key]["type"]
        if kind == "boolean":
            if isinstance(value, str) and value.lower() in ("true", "false"):
                value = value.lower() == "true"  # small local models often send "true" as text
            if not isinstance(value, bool):
                raise ValueError("argument %r must be true or false" % key)
        clean_args[key] = value
    return clean_args


def execute_tool(runner, name: Any, args: Any) -> Dict[str, Any]:
    """The ONLY way the LLM reaches the system. Never raises; always returns an envelope."""
    tool = TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        return fail(str(name)[:60], "unknown_tool", "There is no tool with that name.",
                    hint="Available tools: %s" % ", ".join(TOOLS))
    try:
        clean_args = validate_args(tool, args)
    except ValueError as exc:
        return fail(tool.name, "bad_arguments", str(exc))
    try:
        return tool.func(runner, clean_args)
    except DisallowedCommand as exc:  # a bug or an attack; never execute, just report
        return fail(tool.name, "blocked", "Blocked by the safety allow-list: %s" % exc)
    except Exception as exc:  # keep the chat alive no matter what
        return fail(tool.name, "internal_error", "Unexpected error while reading the system (%s)." % type(exc).__name__)


def envelope_to_json(envelope: Dict[str, Any], max_chars: int = 8000) -> str:
    text = json.dumps(envelope, ensure_ascii=True, separators=(",", ":"))
    if len(text) > max_chars:
        text = text[: max_chars - 40] + '..."truncated":true}'
    return text
