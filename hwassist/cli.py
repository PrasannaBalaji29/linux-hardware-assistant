"""Command-line chat interface."""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from . import __version__
from . import tools as T
from .agent import Agent, BackendError
from .backends import DEFAULT_MODEL, DEFAULT_OLLAMA_URL, pick_backend
from .fixture_runner import FixtureRunner, list_profiles
from .runner import ALLOWED_COMMANDS, LiveRunner, build_sudoers_snippet

BANNER = """Linux Hardware Assistant v%s
Machine : %s
Brain   : %s
Ask about your CPU, RAM (and upgrades), storage, GPU, battery or system. Type /help for commands, /quit to leave.
"""

HELP = """Commands:
  /tools   list what I am allowed to check
  /doctor  show which system tools are available here
  /reset   forget the conversation
  /quit    leave
Example questions: "How much RAM do I have?"  "Can I add more RAM, and how much?"  "Is my SSD NVMe?"  "and what about the GPU?"
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hwassist", description="Ask questions about this computer's hardware in plain language. Read-only and local.")
    p.add_argument("--demo", nargs="?", const="laptop", metavar="PROFILE",
                   help="use built-in sample machine data instead of this computer (profiles: %s)" % ", ".join(list_profiles()))
    p.add_argument("--backend", choices=["auto", "ollama", "rules"], default="auto",
                   help="auto = use Ollama if it is running, else the offline rules engine")
    p.add_argument("--model", default=DEFAULT_MODEL, help="Ollama model name (default: %(default)s)")
    p.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    p.add_argument("--ask", metavar="QUESTION", help="answer one question and exit")
    p.add_argument("--quiet", action="store_true", help="hide the [tool] lines")
    p.add_argument("--doctor", action="store_true", help="check which system tools are available, then exit")
    p.add_argument("--list-tools", action="store_true", help="list the tools the assistant may use, then exit")
    p.add_argument("--print-sudoers", action="store_true", help="print the scoped sudo rule that enables RAM-slot info, then exit")
    p.add_argument("--version", action="version", version="hwassist " + __version__)
    return p


def _out(text: str = "") -> None:
    print(text)


def doctor_text(runner) -> str:
    caps = runner.capabilities()
    lines = ["Platform: %s | root: %s | sudo: %s" % (caps["platform"], "yes" if caps["running_as_root"] else "no", "yes" if caps["sudo_present"] else "no"), ""]
    for key, present in caps["commands"].items():
        needs_root = ALLOWED_COMMANDS[key].needs_root and not caps["running_as_root"]
        status = "missing" if not present else ("installed, needs root" if needs_root else "ok")
        lines.append("  [%s] %s" % (status, key))
    lines.append("")
    lines.append("RAM slot info (dmidecode_memory) needs root. Enable it safely with: python -m hwassist --print-sudoers")
    return "\n".join(lines)


def make_runner(args, say=_out):
    if args.demo is not None:
        try:
            r = FixtureRunner(args.demo)
        except ValueError as exc:
            say(str(exc))
            return None, None
        return r, "DEMO machine '%s' (sample data, NOT your real hardware). %s" % (args.demo, r.description)
    if not sys.platform.startswith("linux"):
        say("This is not a Linux computer, so I will use the built-in demo laptop (sample data, not your real hardware).")
        r = FixtureRunner("laptop")
        return r, "DEMO machine 'laptop' (sample data, NOT your real hardware). %s" % r.description
    return LiveRunner(), "this computer (live, read-only)"


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")  # old Windows consoles
        except Exception:
            pass
    args = build_parser().parse_args(argv)

    if args.print_sudoers:
        try:
            if sys.platform.startswith("linux"):
                _out(build_sudoers_snippet())
            else:
                _out("(You are not on Linux, so this is just an example. On your Linux laptop, run this command there.)")
                _out(build_sudoers_snippet("yourname"))
        except ValueError as exc:
            _out(str(exc))
            return 2
        return 0
    if args.list_tools:
        for t in T.TOOLS.values():
            _out("%-26s %s" % (t.name, t.description))
        return 0

    runner, machine = make_runner(args)
    if runner is None:
        return 2
    if args.doctor:
        _out(doctor_text(runner))
        return 0

    try:
        backend, brain = pick_backend(args.backend, args.model, args.ollama_url)
    except BackendError as exc:
        _out("Error: %s" % exc)
        return 2

    def on_event(kind, info):
        if kind == "tool" and not args.quiet:
            _out("  [tool] %s -> %s%s" % (info["name"], "ok" if info["ok"] else "could not read", " (cached)" if info.get("cached") else ""))

    agent = Agent(backend, runner, on_event=on_event)

    if args.ask:
        try:
            _out(agent.ask(args.ask))
        except BackendError as exc:
            _out("Error: %s" % exc)
            return 2
        return 0

    _out(BANNER % (__version__, machine, brain))
    while True:
        try:
            line = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            _out("")
            return 0
        if not line:
            continue
        low = line.lower()
        if low in ("/quit", "/exit", "quit", "exit"):
            return 0
        if low == "/help":
            _out(HELP)
        elif low == "/tools":
            for t in T.TOOLS.values():
                _out("  %-26s %s" % (t.name, t.description))
        elif low == "/doctor":
            _out(doctor_text(runner))
        elif low == "/reset":
            agent.reset()
            _out("Conversation cleared.")
        else:
            try:
                _out("\nassistant> " + agent.ask(line) + "\n")
            except BackendError as exc:
                _out("\nError: %s\n(Try again, or restart with --backend rules.)\n" % exc)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
