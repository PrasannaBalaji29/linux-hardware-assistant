import json

import pytest

from hwassist import tools as T
from hwassist.fixture_runner import FixtureRunner


def run(profile, name, args=None):
    return T.execute_tool(FixtureRunner(profile), name, args or {})


def test_every_tool_works_on_the_laptop_profile():
    for name in T.TOOLS:
        out = run("laptop", name)
        assert out["ok"], (name, out["error"])
        assert out["tool"] == name and out["error"] is None
        json.dumps(out)  # must be JSON serialisable


def test_schemas_are_valid_for_ollama_and_openai_style_apis():
    schemas = T.tool_schemas()
    assert len(schemas) == len(T.TOOLS)
    for s in schemas:
        assert s["type"] == "function"
        fn = s["function"]
        assert fn["name"] in T.TOOLS and len(fn["description"]) > 20
        assert fn["parameters"]["type"] == "object"


def test_overview_cpu_storage_gpu_battery_values():
    ov = run("laptop", "get_system_overview")["data"]
    assert ov["manufacturer"] == "Dell Inc." and ov["model"] == "Inspiron 5502"
    assert ov["form_factor"] == "Notebook" and ov["os"] == "Ubuntu 22.04.4 LTS" and ov["kernel"] == "Linux 6.5.0-44-generic"
    assert ov["product_version"] is None  # "Not Specified" is filtered out
    assert run("laptop", "get_cpu_info")["data"]["physical_cores"] == 4
    st = run("laptop", "get_storage_info")["data"]
    assert st["has_nvme"] is True and st["disk_count"] == 2
    gpu = run("laptop", "get_gpu_info")["data"]
    assert gpu["gpu_count"] == 2
    nv = [g for g in gpu["gpus"] if "NVIDIA" in g["vendor"]][0]
    assert nv["vram_human"] == "2 GB" and nv["driver_version"] == "535.183.01"
    bat = run("laptop", "get_battery_info")["data"]["batteries"][0]
    assert bat["charge_percent"] == 78 and bat["health_percent"] == 88.0 and bat["cycle_count"] == 212


def test_memory_info_uses_dmidecode_when_allowed():
    d = run("laptop", "get_memory_info")["data"]
    assert d["usable_total_human"] == "15.5 GB" and d["physically_installed_human"] == "16 GB"
    assert d["slots_used"] == 1 and d["slots_total"] == 2


def test_memory_upgrade_matches_assignment_example():
    out = run("laptop", "get_memory_upgrade_info")
    assert out["ok"]
    assert out["data"]["largest_module_gb"] == 32
    assert "empty_slots" not in out["data"]
    assert run("laptop", "get_memory_upgrade_info", {"include_empty_slots": True})["data"]["empty_slots"] == ["DIMM B"]


# ---------------- honest failure paths: the "I don't know" behaviour ----------------
def test_without_root_upgrade_info_fails_honestly_and_does_not_guess(locked):
    out = T.execute_tool(locked, "get_memory_upgrade_info", {})
    assert out["ok"] is False and out["error"]["type"] == "permission_denied"
    assert "print-sudoers" in out["error"]["hint"]
    assert out["data"] == {"usable_total_human": "7.6 GB"}
    assert "maximum" in out["error"]["message"].lower()
    assert "max_capacity_human" not in out["data"] and "slots_total" not in out["data"]


def test_memory_info_still_works_without_root_and_says_so(locked):
    out = T.execute_tool(locked, "get_memory_info", {})
    assert out["ok"] and "physically_installed_human" not in out["data"]
    assert any("dmidecode" in n for n in out["notes"])


def test_missing_lspci_gives_install_hint(locked):
    out = T.execute_tool(locked, "get_gpu_info", {})
    assert out["ok"] is False and out["error"]["type"] == "missing_tool"
    assert "pciutils" in out["error"]["hint"]


def test_no_dmi_no_battery_degrade_gracefully(locked):
    ov = T.execute_tool(locked, "get_system_overview", {})
    assert ov["ok"] and ov["data"]["os"] == "Debian GNU/Linux 12 (bookworm)"
    assert any("not exposed" in n for n in ov["notes"])
    bat = T.execute_tool(locked, "get_battery_info", {})
    assert bat["ok"] and bat["data"]["has_battery"] is False


def test_hdd_detected(locked):
    d = T.execute_tool(locked, "get_storage_info", {})["data"]
    assert d["has_ssd"] is False and d["disks"][0]["kind"].startswith("HDD")


def test_soldered_machine(soldered):
    out = T.execute_tool(soldered, "get_memory_upgrade_info", {})
    assert out["ok"] and out["data"]["can_add_ram"] == "no" and out["data"]["soldered_likely"]
    gpu = T.execute_tool(soldered, "get_gpu_info", {})["data"]["gpus"][0]
    assert gpu["likely_type"].startswith("unknown")  # AMD: we refuse to over-claim


def test_capabilities_tool(locked):
    d = T.execute_tool(locked, "get_capabilities", {})["data"]
    assert "lspci" in d["unavailable_commands"] and d["running_as_root"] is False


def test_fallback_to_proc_when_lscpu_and_free_missing(tmp_path):
    class NoCmds(FixtureRunner):
        def run(self, key):
            from hwassist.runner import ToolResult, MISSING_TOOL
            return ToolResult(False, error_type=MISSING_TOOL, message="missing", command=key)

    r = NoCmds("laptop")
    mem = T.execute_tool(r, "get_memory_info", {})
    assert mem["ok"] and mem["sources"][0] == "/proc/meminfo"
    cpu = T.execute_tool(r, "get_cpu_info", {})
    assert not cpu["ok"]  # fixture has no /proc/cpuinfo -> honest failure, not a guess


# ---------------- the LLM-facing gate ----------------
@pytest.mark.parametrize("name", ["rm -rf /", "run_command", "", None, 5, "get_cpu_info; id", "__import__"])
def test_unknown_tools_are_refused_and_nothing_runs(name):
    r = FixtureRunner("laptop")
    out = T.execute_tool(r, name, {})
    assert out["ok"] is False and out["error"]["type"] == "unknown_tool"
    assert r.calls == []


@pytest.mark.parametrize("args", [{"cmd": "rm -rf /"}, {"include_empty_slots": "maybe"}, {"include_empty_slots": 5}, "oops", ["x"]])
def test_bad_arguments_are_refused_and_nothing_runs(args):
    r = FixtureRunner("laptop")
    out = T.execute_tool(r, "get_memory_upgrade_info", args)
    assert out["ok"] is False and out["error"]["type"] == "bad_arguments"
    assert r.calls == []


def test_string_booleans_from_small_models_are_accepted():
    assert run("laptop", "get_memory_upgrade_info", {"include_empty_slots": "true"})["data"]["empty_slots"] == ["DIMM B"]


def test_tools_never_crash_on_internal_errors(monkeypatch):
    monkeypatch.setattr(T, "get_cpu_info", lambda r, a: 1 / 0)
    monkeypatch.setitem(T.TOOLS, "get_cpu_info", T.Tool("get_cpu_info", "x" * 30, lambda r, a: 1 / 0, {}))
    out = T.execute_tool(FixtureRunner("laptop"), "get_cpu_info", {})
    assert out["ok"] is False and out["error"]["type"] == "internal_error"
    assert "ZeroDivisionError" in out["error"]["message"] and "Traceback" not in json.dumps(out)


def test_envelope_truncation_keeps_size_bounded():
    big = {"x": "a" * 20000}
    assert len(T.envelope_to_json(big, 500)) <= 500


def test_serial_numbers_never_appear_in_any_tool_output():
    r = FixtureRunner("laptop")
    blob = " ".join(json.dumps(T.execute_tool(r, n, {})) for n in T.TOOLS)
    assert "REDACTED" not in blob and "Serial" not in blob
