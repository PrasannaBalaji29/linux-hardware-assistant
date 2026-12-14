# Linux Hardware Q&A Assistant

A chatbot that runs **locally** on a Linux laptop and answers questions about its hardware in plain language:

```
you> Can I add more RAM, and how much?
  [tool] get_memory_upgrade_info -> ok
assistant> You have 16 GB in 1 of 2 slots. The BIOS reports a maximum of 64 GB, so you can add a
           module of up to 32 GB in the free slot. Buy modules that match: DDR4 SODIMM at about 3200 MT/s.
```

(That output is from the built-in **sample** machine, see [`docs/demo_transcript.txt`](docs/demo_transcript.txt) for more real runs.)

## The idea in 30 seconds

* The AI **never touches the computer**. It can only ask for one of 8 named tools (`get_cpu_info`, `get_memory_upgrade_info`, ...).
* Each tool runs a **fixed, read-only, allow-listed** command, parses the messy output into clean JSON, and does the maths in code.
* The AI answers **only from that JSON**. If the data is missing (tool not installed, no root, running in a VM) it says **"I can't determine that"** and explains why and how to fix it.

```
 you ──> Agent loop ──> LLM (local Ollama, or offline rules engine)
              │               │  "call get_memory_upgrade_info"
              │               ▼
              │        Tool gate: name + arguments validated, nothing else can run
              │               ▼
              │        Runner: fixed argv, shell=False, trusted PATH, timeout, sudo -n only for dmidecode
              │               ▼
              │        Parsers -> clean JSON (+ upgrade maths in code, serial numbers dropped)
              ◄───────────────┘  answer built only from that JSON
```

More detail and the reasoning behind each choice: [`DESIGN.md`](DESIGN.md).

## Quick start (any computer, even Windows: uses sample data)

In **the VS Code terminal** (PowerShell), from the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
if ($env:VIRTUAL_ENV) { pip install -e ".[dev]" } else { Write-Host "Activate the venv first: .\.venv\Scripts\Activate.ps1" }
python -m hwassist --demo
```

On Linux/macOS use `python3 -m venv .venv && source .venv/bin/activate`, then the same `pip install` and run.

Then try: `How much RAM do I have?`, `Can I add more RAM, and how much?`, `Is my SSD NVMe?`, `and what about the GPU?`.
Type `/help` for commands, `/quit` to leave.

Three sample machines are built in: `python -m hwassist --demo laptop` (default), `--demo soldered` (RAM can't be upgraded), `--demo locked_down` (shows the "I can't determine that" behaviour).

> **Demo mode answers are about the sample machine, not your computer.** The banner says so every time.

## Run on a real Linux laptop

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e .
python -m hwassist                 # live, read-only
python -m hwassist --doctor        # which system tools are available here?
```

Most questions work without root. **RAM slots and the maximum RAM** come from `dmidecode`, which needs root.
Don't run the whole assistant as root; allow that *one exact command* instead:

```bash
python -m hwassist --print-sudoers          # prints a one-line rule
sudo visudo -f /etc/sudoers.d/hwassist      # paste the rule, save
```

## Use a real local AI model (optional, still 100% private)

1. Install [Ollama](https://ollama.com) and run `ollama pull llama3.2`
2. `python -m hwassist --demo --backend ollama` (or without `--demo` on Linux)

`--backend auto` (default) uses Ollama if it is running and falls back to the offline rules engine if not.
Pick another model with `--model qwen2.5:7b`. Tool calling uses Ollama's `/api/chat` `tools` format.

## Project layout

| File | Job |
|---|---|
| `hwassist/runner.py` | The allow-list and the safe executor (the security core) |
| `hwassist/parsers.py` | Raw command output -> clean data; RAM-upgrade maths |
| `hwassist/tools.py` | The 8 tools the AI can call, argument validation, honest errors |
| `hwassist/agent.py` | Conversation loop, caching, loop limits, system prompt |
| `hwassist/backends.py` | Ollama client + offline rules engine |
| `hwassist/fixture_runner.py`, `hwassist/fixtures/` | Fake machines for demo mode and tests |
| `hwassist/cli.py` | The chat interface |
| `scripts/record_fixture.py` | Record your own laptop as a demo profile (serial numbers scrubbed) |
| `tests/` | Security, parser, tool, agent, backend and CLI tests |

## Tests

```powershell
python -m pytest -q
```

See [`PROGRESS.md`](PROGRESS.md) for exactly what was tested, where, and what was **not** tested.

## License

MIT, see [LICENSE](LICENSE).
