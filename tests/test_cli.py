import subprocess
import sys
from pathlib import Path

import pytest

from hwassist import cli

ROOT = Path(__file__).resolve().parent.parent


def run_cli(argv, capsys):
    code = cli.main(argv)
    return code, capsys.readouterr().out


def test_one_shot_question(capsys):
    code, out = run_cli(["--demo", "--backend", "rules", "--ask", "Can I add more RAM, and how much?"], capsys)
    assert code == 0 and "[tool] get_memory_upgrade_info -> ok" in out
    assert "16 GB in 1 of 2 slots" in out and "up to 32 GB" in out


def test_quiet_hides_tool_lines(capsys):
    code, out = run_cli(["--demo", "--backend", "rules", "--quiet", "--ask", "cpu?"], capsys)
    assert code == 0 and "[tool]" not in out and "i5-1135G7" in out


def test_each_demo_profile_runs_end_to_end(capsys):
    for profile in ["laptop", "soldered", "locked_down"]:
        code, out = run_cli(["--demo", profile, "--backend", "rules", "--ask", "tell me everything"], capsys)
        assert code == 0 and "CPU" in out


def test_unknown_demo_profile_is_a_clean_error(capsys):
    code, out = run_cli(["--demo", "nope", "--ask", "cpu"], capsys)
    assert code == 2 and "Unknown demo profile" in out


def test_list_tools_and_doctor_and_sudoers(capsys):
    code, out = run_cli(["--list-tools"], capsys)
    assert code == 0 and "get_memory_upgrade_info" in out
    code, out = run_cli(["--doctor", "--demo", "locked_down"], capsys)
    assert "[missing] lspci" in out and "[installed, needs root] dmidecode_memory" in out and "[ok] lscpu" in out
    code, out = run_cli(["--print-sudoers"], capsys)
    assert code == 0 and "NOPASSWD" in out and "dmidecode -t memory" in out


def test_non_linux_auto_switches_to_demo(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "platform", "win32")
    code, out = run_cli(["--backend", "rules", "--ask", "how much ram"], capsys)
    assert code == 0 and "not a Linux computer" in out and "GB" in out


def test_forced_ollama_when_not_running_is_a_clean_error(capsys):
    code, out = run_cli(["--demo", "--backend", "ollama", "--ollama-url", "http://127.0.0.1:1", "--ask", "cpu"], capsys)
    assert code == 2 and "not running" in out


def test_interactive_session(monkeypatch, capsys):
    inputs = iter(["", "/help", "How much RAM do I have?", "and what about the GPU?", "/tools", "/doctor", "/reset", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    code, out = run_cli(["--demo", "--backend", "rules"], capsys)
    assert code == 0
    assert "DEMO machine 'laptop'" in out and "NOT your real hardware" in out
    assert "assistant> You have 16 GB of RAM" in out and "NVIDIA" in out
    assert "Conversation cleared." in out and "Commands:" in out


def test_ctrl_d_exits_cleanly(monkeypatch, capsys):
    def boom(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", boom)
    assert run_cli(["--demo", "--backend", "rules"], capsys)[0] == 0


def test_backend_crash_mid_chat_does_not_kill_the_session(monkeypatch, capsys):
    from hwassist import backends as B
    from hwassist.agent import BackendError

    class Flaky:
        name = "flaky"
        calls = 0
        def chat(self, messages, tools):
            Flaky.calls += 1
            raise BackendError("model went away")

    monkeypatch.setattr(cli, "pick_backend", lambda *a, **k: (Flaky(), "flaky"))
    inputs = iter(["cpu?", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    code, out = run_cli(["--demo"], capsys)
    assert code == 0 and "model went away" in out


def test_real_module_entry_point_in_a_subprocess():
    r = subprocess.run([sys.executable, "-m", "hwassist", "--demo", "locked_down", "--backend", "rules", "--ask", "can I add more ram"],
                       cwd=str(ROOT), capture_output=True, text=True, timeout=30)
    assert r.returncode == 0 and "I can't determine that" in r.stdout


def test_real_live_run_on_this_machine_if_linux(capsys):
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux only")
    code, out = run_cli(["--backend", "rules", "--ask", "how many cpu cores do I have"], capsys)
    assert code == 0 and "[tool] get_cpu_info -> ok" in out
