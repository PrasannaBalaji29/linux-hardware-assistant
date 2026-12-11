import sys

import pytest

from hwassist import parsers as P
from hwassist import runner as R
from hwassist.fixture_runner import FixtureRunner, list_profiles


def test_profiles_exist():
    assert {"laptop", "soldered", "locked_down"} <= set(list_profiles())


def test_unknown_profile_rejected_including_path_tricks():
    for bad in ["nope", "../laptop", "", "laptop/../../etc"]:
        with pytest.raises(ValueError):
            FixtureRunner(bad)


def test_fixture_runner_enforces_the_same_allowlist():
    r = FixtureRunner("laptop")
    with pytest.raises(R.DisallowedCommand):
        r.run("rm -rf /")
    with pytest.raises(R.DisallowedCommand):
        r.read_file("/etc/passwd")
    with pytest.raises(R.DisallowedCommand):
        r.read_file("/sys/class/dmi/id/product_serial")


def test_locked_down_profile_behaviour(locked):
    assert locked.run("dmidecode_memory").error_type == R.PERMISSION_DENIED
    assert locked.run("lspci").error_type == R.MISSING_TOOL
    assert locked.read_file("/sys/class/dmi/id/product_name").error_type == R.NOT_FOUND
    assert locked.run("lscpu").ok
    caps = locked.capabilities()
    assert caps["commands"]["lspci"] is False and caps["commands"]["lscpu"] is True


def test_calls_are_recorded(laptop):
    laptop.run("lscpu")
    laptop.read_file("/proc/meminfo")
    assert laptop.calls == ["lscpu", "/proc/meminfo"]


# --- the parsers also work on REAL output from the machine running the tests ---
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
def test_parsers_on_real_live_output():
    live = R.LiveRunner()
    cpu = P.parse_lscpu(live.run("lscpu").stdout)
    assert cpu["logical_cpus"] and cpu["logical_cpus"] >= 1 and cpu["model_name"]
    mem = P.parse_free(live.run("free").stdout)
    assert mem["total_bytes"] > 100 * 1024 ** 2
    mem2 = P.parse_meminfo(live.read_file("/proc/meminfo").stdout)
    assert abs(mem["total_bytes"] - mem2["total_bytes"]) < mem["total_bytes"] * 0.2
    disks = P.parse_lsblk(live.run("lsblk").stdout)
    assert isinstance(disks, list)
    for d in disks:
        assert d["size_bytes"] > 0 and d["kind"]
    assert P.parse_proc_cpuinfo(live.read_file("/proc/cpuinfo").stdout)["logical_cpus"] >= 1
    assert P.parse_os_release(live.read_file("/etc/os-release").stdout)["pretty_name"]
