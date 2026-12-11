"""Security tests: these prove the AI cannot run anything outside the allow-list."""
import os
import stat
import subprocess
import sys

import pytest

from hwassist import runner as R


def test_unknown_command_key_is_rejected():
    r = R.LiveRunner()
    for bad in ["rm", "lscpu; rm -rf /", "bash", "", None, "lscpu && id", "../../bin/sh"]:
        with pytest.raises(R.DisallowedCommand):
            r.run(bad)


def test_allowlist_has_no_shell_tricks_and_only_dmidecode_needs_root():
    for spec in R.ALLOWED_COMMANDS.values():
        assert all(isinstance(a, str) for a in spec.argv)
        assert spec.binary.isidentifier() or spec.binary in ("nvidia-smi",)
        for arg in spec.argv:
            assert not any(ch in arg for ch in ";|&$`><\n"), arg
    assert [k for k, s in R.ALLOWED_COMMANDS.items() if s.needs_root] == ["dmidecode_memory"]


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "/etc/shadow",
        "/sys/class/dmi/id/product_serial",
        "/sys/class/dmi/id/product_uuid",
        "/proc/meminfo/../../etc/passwd",
        "/proc/meminfo\x00.txt",
        "/sys/class/power_supply/BAT0/../../../etc/passwd",
        "/root/.ssh/id_rsa",
        "relative/path",
        "",
        None,
        123,
    ],
)
def test_forbidden_files_are_rejected(path):
    with pytest.raises(R.DisallowedCommand):
        R.LiveRunner().read_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "/proc/meminfo",
        "/proc/cpuinfo",
        "/etc/os-release",
        "/sys/class/dmi/id/product_name",
        "/sys/class/dmi/id/bios_version",
        "/sys/class/power_supply/BAT0/capacity",
    ],
)
def test_allowed_files_pass_the_check(path):
    R.check_file_allowed(path)  # must not raise


def test_commands_run_without_shell_with_clean_env(monkeypatch):
    captured = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, stdout="ok", stderr="")

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    monkeypatch.setattr(R.LiveRunner, "_resolve", staticmethod(lambda b: "/usr/bin/" + b))
    res = R.LiveRunner().run("lscpu")
    assert res.ok and res.stdout == "ok"
    kw = captured["kwargs"]
    assert kw["shell"] is False
    assert kw["env"]["PATH"] == R.SAFE_PATH
    assert kw["env"]["LC_ALL"] == "C"
    assert kw["timeout"] == R.DEFAULT_TIMEOUT_S
    assert captured["argv"] == ["/usr/bin/lscpu"]


def test_root_command_uses_sudo_n_only_for_exact_command(monkeypatch):
    seen = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="x", stderr="")

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    monkeypatch.setattr(R.LiveRunner, "_resolve", staticmethod(lambda b: "/usr/bin/" + b))
    monkeypatch.setattr(R.LiveRunner, "is_root", staticmethod(lambda: False))
    R.LiveRunner().run("dmidecode_memory")
    assert seen["argv"] == ["/usr/bin/sudo", "-n", "/usr/bin/dmidecode", "-t", "memory"]

    monkeypatch.setattr(R.LiveRunner, "is_root", staticmethod(lambda: True))
    R.LiveRunner().run("dmidecode_memory")
    assert seen["argv"] == ["/usr/bin/dmidecode", "-t", "memory"]

    # Non-root commands never get sudo, even if we are not root.
    monkeypatch.setattr(R.LiveRunner, "is_root", staticmethod(lambda: False))
    R.LiveRunner().run("lscpu")
    assert seen["argv"] == ["/usr/bin/lscpu"]


def test_password_required_maps_to_permission_denied(monkeypatch):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="sudo: a password is required")

    monkeypatch.setattr(R.subprocess, "run", fake_run)
    monkeypatch.setattr(R.LiveRunner, "_resolve", staticmethod(lambda b: "/usr/bin/" + b))
    monkeypatch.setattr(R.LiveRunner, "is_root", staticmethod(lambda: False))
    res = R.LiveRunner().run("dmidecode_memory")
    assert not res.ok and res.error_type == R.PERMISSION_DENIED


def test_timeout_and_missing_and_failure(monkeypatch):
    monkeypatch.setattr(R.LiveRunner, "_resolve", staticmethod(lambda b: None))
    res = R.LiveRunner().run("lspci")
    assert not res.ok and res.error_type == R.MISSING_TOOL

    monkeypatch.setattr(R.LiveRunner, "_resolve", staticmethod(lambda b: "/usr/bin/" + b))

    def boom_timeout(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 1)

    monkeypatch.setattr(R.subprocess, "run", boom_timeout)
    assert R.LiveRunner().run("lscpu").error_type == R.TIMEOUT

    def fails(argv, **kw):
        return subprocess.CompletedProcess(argv, 2, stdout="", stderr="weird failure")

    monkeypatch.setattr(R.subprocess, "run", fails)
    res = R.LiveRunner().run("lscpu")
    assert res.error_type == R.FAILED and "weird failure" in res.message


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
def test_path_hijack_is_ignored(tmp_path, monkeypatch):
    """A fake 'lscpu' earlier in the user's PATH must NOT be executed."""
    fake = tmp_path / "lscpu"
    fake.write_text("#!/bin/sh\necho HIJACKED\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    res = R.LiveRunner().run("lscpu")
    assert "HIJACKED" not in res.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")
def test_live_commands_really_work_here():
    r = R.LiveRunner()
    out = r.run("lscpu")
    assert out.ok and "Architecture" in out.stdout
    assert r.run("free").ok
    assert r.read_file("/proc/meminfo").ok
    missing = r.read_file("/sys/class/dmi/id/product_name")
    assert missing.ok or missing.error_type in (R.NOT_FOUND, R.PERMISSION_DENIED)


def test_sudoers_snippet_is_scoped():
    snippet = R.build_sudoers_snippet("prasanna")
    assert "prasanna ALL=(root) NOPASSWD: " in snippet
    assert snippet.count("NOPASSWD") == 1
    assert "dmidecode -t memory" in snippet
    assert "ALL=(ALL)" not in snippet and "NOPASSWD: ALL" not in snippet
    for bad in ["root; rm -rf /", "a b", "BAD", "x\ny", ""]:
        with pytest.raises(ValueError):
            R.build_sudoers_snippet(bad)
