"""'Brains' the agent can use.

* OllamaBackend: a local LLM through Ollama (nothing leaves the machine).
* RulesBackend: a tiny offline router that needs NO model. It picks tools with
  keyword rules and writes answers from templates. Used for demos, tests and
  as a fallback; it can't hallucinate because it only formats tool results.
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .agent import AssistantTurn, BackendError, ToolCall

DEFAULT_OLLAMA_URL = "http://localhost:11434"
DEFAULT_MODEL = "llama3.2"


# ============================================================ Ollama (local LLM)
class OllamaBackend:
    def __init__(self, model: str = DEFAULT_MODEL, base_url: str = DEFAULT_OLLAMA_URL, timeout: int = 180):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.name = "ollama:%s" % model

    def chat(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> AssistantTurn:
        payload = {"model": self.model, "messages": messages, "tools": tools,
                   "stream": False, "options": {"temperature": 0}}
        req = urllib.request.Request(
            self.base_url + "/api/chat", data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = json.loads(exc.read().decode("utf-8")).get("error", "")
            except Exception:
                pass
            if exc.code == 400 and "support tools" in detail.lower():
                raise BackendError("The model '%s' cannot do tool calling, which this project needs. "
                                   "Run: ollama pull llama3.2   then start with --model llama3.2 (or use --backend rules)." % self.model)
            if exc.code == 404:
                raise BackendError("Ollama does not have the model '%s'. Run: ollama pull %s" % (self.model, self.model))
            raise BackendError("Ollama returned an error (%s) %s" % (exc.code, detail))
        except urllib.error.URLError:
            raise BackendError("Could not reach Ollama at %s. Start it, or use --backend rules." % self.base_url)
        except (ValueError, OSError) as exc:
            raise BackendError("Unusable reply from Ollama: %s" % exc)
        return parse_ollama_message(body)


def parse_ollama_message(body: Dict[str, Any]) -> AssistantTurn:
    msg = body.get("message") if isinstance(body, dict) else None
    if not isinstance(msg, dict):
        raise BackendError("Ollama reply had no 'message'.")
    calls: List[ToolCall] = []
    for tc in msg.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        args = fn.get("arguments", {})
        if isinstance(args, str):  # some versions send JSON text
            try:
                args = json.loads(args or "{}")
            except ValueError:
                args = {"_unparsed": args}
        calls.append(ToolCall(str(fn.get("name", "")), args if isinstance(args, dict) else {"_unparsed": args}))
    return AssistantTurn(content=msg.get("content") or "", tool_calls=calls)


def ollama_ready(base_url: str = DEFAULT_OLLAMA_URL, model: str = DEFAULT_MODEL) -> Tuple[bool, str, str]:
    """Returns (ready, resolved_model_name, message)."""
    try:
        with urllib.request.urlopen(base_url.rstrip("/") + "/api/tags", timeout=2) as resp:
            names = [m.get("name", "") for m in json.loads(resp.read().decode("utf-8")).get("models", [])]
    except Exception:
        return False, model, "Ollama is not running at %s." % base_url
    for n in names:
        if n == model or (":" not in model and n.split(":")[0] == model):
            return True, n, "Ollama is ready."
    return False, model, "Ollama is running but model '%s' is not installed (run: ollama pull %s)." % (model, model)


# ================================================================ offline rules
_ROUTES: List[Tuple[str, str]] = [
    ("get_memory_upgrade_info", r"upgrad|add (more )?(ram|memory)|more (ram|memory)|expand|max(imum)?\b.*\b(ram|memory)|(ram|memory)\b.*\bmax|slot|dimm|soldered"),
    ("get_memory_info", r"\b(ram|memory|ddr\d?)\b"),
    ("get_cpu_info", r"\b(cpu|processor|cores?|threads?|ghz|clock)\b"),
    ("get_storage_info", r"\b(ssd|nvme|hdd|disks?|storage|drives?|sata|hard ?disk|hard ?drive)\b"),
    ("get_gpu_info", r"\b(gpu|graphics?|video ?card|nvidia|geforce|radeon|vram|display adapter)\b"),
    ("get_battery_info", r"\b(battery|charge|charging|cycles?)\b"),
    ("get_system_overview", r"\b(bios|model|manufacturer|vendor|brand|distro|distribution|kernel|ubuntu|fedora|debian|linux|os|operating system|which laptop|what laptop)\b"),
    ("get_capabilities", r"\b(missing|not available|permission|root|sudo|can'?t you|why can'?t|installed tools)\b"),
]
_ALL = ["get_system_overview", "get_cpu_info", "get_memory_info", "get_storage_info", "get_gpu_info", "get_battery_info"]
_OVERVIEW = r"\b(everything|overview|summary|full specs?|all (the )?specs?|all about|tell me about (my|this))\b"
_HELP = r"^\s*(hi|hello|hey|help)\b|what can you|what do you|your tools|what tools"

HELP_TEXT = ("I can answer questions about this computer's hardware: CPU, RAM (including upgrades and slots), "
             "storage (SSD/NVMe/HDD), graphics, battery, and the system/BIOS/OS. "
             "Try: \"How much RAM do I have?\", \"Can I add more RAM, and how much?\", \"Is my SSD NVMe?\" "
             "or \"What GPU do I have?\".")


def route(question: str) -> Optional[List[str]]:
    q = question.lower()
    if re.search(_HELP, q):
        return None
    if re.search(_OVERVIEW, q):
        return list(_ALL)
    names: List[str] = []
    for tool, pattern in _ROUTES:
        if re.search(pattern, q) and tool not in names:
            names.append(tool)
    if "get_memory_upgrade_info" in names and "get_memory_info" in names:
        names.remove("get_memory_info")
    return names


def _kind(likely: Optional[str]) -> str:
    l = (likely or "").lower()
    if l.startswith("discrete"):
        return "likely a dedicated graphics card"
    if l.startswith("integrated"):
        return "likely integrated into the CPU"
    return "can't tell if it is integrated or dedicated"


def _cant(env: Dict[str, Any]) -> str:
    e = env.get("error") or {}
    parts = ["I can't determine that: %s" % (e.get("message") or "the information is not available.")]
    if e.get("hint"):
        parts.append(e["hint"])
    usable = (env.get("data") or {}).get("usable_total_human")
    if usable:
        parts.append("What I can see is %s of usable RAM." % usable)
    return " ".join(parts)


def _join(*bits: Optional[str]) -> str:
    return " ".join(b for b in bits if b)


def fmt_overview(d: Dict[str, Any], notes: List[str]) -> str:
    who = _join(d.get("manufacturer"), d.get("model"))
    if d.get("product_version"):
        who += " (%s)" % d["product_version"]
    if who:
        first = "This is a %s%s." % (who, (" " + d["form_factor"].lower()) if d.get("form_factor") else "")
    else:
        first = "The manufacturer and model are not exposed on this machine."
    os_bit = "It runs %s%s." % (d["os"], " (%s)" % d["kernel"] if d.get("kernel") else "") if d.get("os") else (
        "Kernel: %s." % d["kernel"] if d.get("kernel") else "")
    bios = "BIOS version %s%s." % (d["bios_version"], " from %s" % d["bios_date"] if d.get("bios_date") else "") if d.get("bios_version") else ""
    return _join(first, os_bit, bios)


def fmt_cpu(d: Dict[str, Any], notes: List[str]) -> str:
    s = "Your CPU is %s." % (d.get("model_name") or "not identified")
    cores = []
    if d.get("physical_cores"):
        cores.append("%d physical core%s" % (d["physical_cores"], "" if d["physical_cores"] == 1 else "s"))
    if d.get("logical_cpus"):
        cores.append("%d thread%s" % (d["logical_cpus"], "" if d["logical_cpus"] == 1 else "s"))
    if cores:
        s += " It has " + " and ".join(cores)
    if d.get("max_ghz"):
        s += (", " if cores else " It runs ") + "up to %s GHz" % d["max_ghz"]
    if cores or d.get("max_ghz"):
        s += "."
    if d.get("is_virtual_machine"):
        s += " This looks like a virtual machine (%s)." % (d.get("hypervisor") or "hypervisor")
    return s


def fmt_memory(d: Dict[str, Any], notes: List[str]) -> str:
    if d.get("physically_installed_human"):
        s = "You have %s of RAM installed in %s of %s slots" % (d["physically_installed_human"], d["slots_used"], d["slots_total"])
        if d.get("memory_type"):
            s += " (%s%s)" % (d["memory_type"], ", %s MT/s" % d["speed_mts"] if d.get("speed_mts") else "")
        s += ". The system can use %s of it, and %s is free right now." % (d["usable_total_human"], d["available_human"])
        return s
    s = "The system reports %s of usable RAM, with %s available right now." % (d["usable_total_human"], d.get("available_human") or "an unknown amount")
    if d.get("swap_total_human"):
        s += " Swap is %s." % d["swap_total_human"]
    return s + " (This is the usable amount, which can be slightly below the physically installed RAM.)"


def fmt_upgrade(d: Dict[str, Any], notes: List[str]) -> str:
    base = "You have %s in %s of %s slots." % (d["installed_total_human"], d["slots_used"], d["slots_total"])
    v = d["can_add_ram"]
    mx = d.get("max_capacity_human")
    match = ""
    if d.get("memory_type"):
        match = " Buy modules that match: %s %s%s." % (d["memory_type"], d.get("form_factor") or "", " at about %s MT/s" % d["speed_mts"] if d.get("speed_mts") else "")
    if v == "yes":
        free = d["slots_free"]
        where = "the free slot" if free == 1 else "the %d free slots (up to that size each)" % free
        s = "%s The BIOS reports a maximum of %s, so you can add a module of up to %d GB in %s.%s" % (base, mx, d["largest_module_gb"], where, match)
    elif v == "no_free_slot":
        s = "%s Every slot is in use, so adding RAM means replacing modules" % base
        s += (" with larger ones (up to %d GB each; the BIOS maximum is %s)." % (d["largest_module_gb"], mx)) if d.get("largest_module_gb") and mx else "."
    elif v == "unknown_max":
        s = "%s There is a free slot, but the BIOS did not report a maximum, so I can't say how much it can take." % base
    else:
        s = "%s %s" % (base, d["reason"])
    return s + (" " + notes[0] if notes and v != "no" else "")


def _disk_desc(x: Dict[str, Any]) -> str:
    mounts = ", mounted at " + ", ".join(x["mountpoints"][:2]) if x["mountpoints"] else ""
    return "%s %s (%s%s)" % (x["size_human"], x["model"] or x["name"], x["kind"], mounts)


def fmt_storage(d: Dict[str, Any], notes: List[str], question: str = "") -> str:
    disks = d["disks"]
    if not disks:
        return "I didn't find any physical disks."
    q = question.lower()
    lead, hit = "", []
    if "nvme" in q:
        hit = [x for x in disks if x["is_nvme"]]
        lead = ("Yes, your %s %s is an NVMe SSD." % (hit[0]["size_human"], hit[0]["model"] or "drive")) if hit else "No, I didn't find an NVMe drive."
    elif re.search(r"\bssd\b", q):
        hit = [x for x in disks if x["is_ssd"]]
        lead = "Yes, you have an SSD (%s)." % hit[0]["kind"] if hit else "No, I didn't find an SSD."
    elif re.search(r"\bhdd\b|hard ?(disk|drive)|spinning", q):
        hit = [x for x in disks if x["is_ssd"] is False]
        lead = "Yes, there is a spinning hard disk." if hit else "No, I didn't find a spinning hard disk."
    if lead and hit:  # a "yes": just mention any other drives
        others = [x for x in disks if x is not hit[0]]
        return _join(lead, ("You also have: %s." % "; ".join(_disk_desc(x) for x in others)) if others else "")
    label = "Your storage" if len(disks) > 1 else "Your disk"
    return _join(lead, "%s: %s." % (label, "; ".join(_disk_desc(x) for x in disks)))


def fmt_gpu(d: Dict[str, Any], notes: List[str]) -> str:
    if not d["gpus"]:
        return "I didn't find a graphics device."
    bits = []
    for g in d["gpus"]:
        extra = [_kind(g.get("likely_type"))]
        if g.get("vram_human"):
            extra.append("%s VRAM" % g["vram_human"])
        bits.append("%s %s (%s)" % (g.get("vendor", "").split(" Corporation")[0].split(",")[0], g.get("name"), ", ".join(extra)))
    return "Graphics: " + "; ".join(bits) + "."


def fmt_battery(d: Dict[str, Any], notes: List[str]) -> str:
    if not d["has_battery"]:
        return "I didn't find a battery on this machine."
    parts = []
    for b in d["batteries"]:
        s = "Battery is at %s%% (%s)" % (b["charge_percent"], str(b["status"]).lower())
        if b.get("health_percent") is not None:
            s += ", holding about %s%% of its original capacity" % b["health_percent"]
        if b.get("cycle_count") is not None:
            s += " after %s charge cycles" % b["cycle_count"]
        parts.append(s + ".")
    return " ".join(parts)


def fmt_caps(d: Dict[str, Any], notes: List[str]) -> str:
    miss = d["unavailable_commands"]
    s = ("These tools are unavailable here: %s." % ", ".join(miss)) if miss else "All the tools I use are available."
    s += " I am %srunning as root." % ("" if d["running_as_root"] else "not ")
    return _join(s, *notes)


_FORMATTERS = {
    "get_system_overview": fmt_overview, "get_cpu_info": fmt_cpu, "get_memory_info": fmt_memory,
    "get_memory_upgrade_info": fmt_upgrade, "get_gpu_info": fmt_gpu, "get_battery_info": fmt_battery,
    "get_capabilities": fmt_caps,
}


def compose_answer(results: List[Dict[str, Any]], question: str = "") -> str:
    paragraphs = []
    for env in results:
        if not env.get("ok"):
            paragraphs.append(_cant(env))
            continue
        name = env["tool"]
        data, notes = env["data"], env.get("notes") or []
        if name == "get_storage_info":
            paragraphs.append(fmt_storage(data, notes, question))
        elif name in _FORMATTERS:
            paragraphs.append(_FORMATTERS[name](data, notes))
        else:
            paragraphs.append("I got data from %s but don't know how to describe it." % name)
    return "\n".join(p.strip() for p in paragraphs if p) or HELP_TEXT


class RulesBackend:
    name = "rules (offline, no AI model)"

    def chat(self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]]) -> AssistantTurn:
        last_user = max(i for i, m in enumerate(messages) if m["role"] == "user")
        question = messages[last_user]["content"]
        results = []
        for m in messages[last_user + 1:]:
            if m["role"] == "tool":
                try:
                    results.append(json.loads(m["content"]))
                except ValueError:
                    results.append({"ok": False, "tool": m.get("tool_name", "?"), "data": {},
                                    "error": {"message": "the result was too large to read", "hint": None}})
        if results:
            return AssistantTurn(content=compose_answer(results, question))
        names = route(question)
        if not names:
            return AssistantTurn(content=HELP_TEXT)
        return AssistantTurn(tool_calls=[ToolCall(n, {}) for n in names])


def pick_backend(kind: str = "auto", model: str = DEFAULT_MODEL, url: str = DEFAULT_OLLAMA_URL):
    """Returns (backend, message_for_the_user)."""
    if kind == "rules":
        return RulesBackend(), "Using the offline rules engine (no AI model)."
    ready, resolved, msg = ollama_ready(url, model)
    if ready:
        return OllamaBackend(resolved, url), "Using local AI model '%s' through Ollama (nothing leaves this computer)." % resolved
    if kind == "ollama":
        raise BackendError(msg)
    return RulesBackend(), "%s Falling back to the offline rules engine. (Install Ollama for full AI mode: see README.)" % msg
