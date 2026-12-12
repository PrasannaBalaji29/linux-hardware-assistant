# Progress tracker

Assignment problem: **Linux Hardware Q&A Assistant** (runs locally, answers questions about the machine's hardware).
Submission deadline: Dec 14, 10:00 AM.

## Build log (one commit per piece)

- [x] **Piece 1: safe runner**: allow-list, no-shell execution, trusted PATH, file allow-list, scoped sudo helper
- [x] **Piece 2: parsers + sample machines**: lscpu, free, /proc/meminfo, lsblk, lspci, nvidia-smi, dmidecode; RAM-upgrade maths in code
- [x] **Piece 3: tools**: 8 tools, strict argument validation, honest error paths and fallbacks
- [x] **Piece 4: agent + brains**: tool-calling loop, caching, loop limits, Ollama client, offline rules engine
- [x] **Piece 5: CLI + packaging**: chat, `--ask`, `--doctor`, `--demo`, `--print-sudoers`, pip-installable
- [x] **Piece 6: docs**: README, DESIGN, this file, real demo transcript
- [x] **Polish**: singular/plural grammar; friendly error for Ollama models without tool calling (e.g. phi3:mini)

## Requirement checklist (from the brief)

Core flow
- [x] Ask: natural-language question in a CLI chat
- [x] Gather: the assistant picks tools; tools run allow-listed `lscpu`, `lsblk`, `free`, `lspci`, `dmidecode`, `/proc`, `/sys`
- [x] Answer: plain-language answer built only from the tool data

What to build
- [x] Chat interface (CLI)
- [x] LLM calls system-inspection tools instead of guessing (Ollama tool calling)
- [x] Parsing and normalising command output into structured data
- [x] Follow-ups ("and what about the GPU?")

Things to think about
- [x] Safety: read-only, allow-listed, no arbitrary shell
- [x] Permissions: `dmidecode` via one scoped sudo rule, clean fallback without root
- [x] Accuracy: grounded answers, explicit "I can't determine that"
- [x] Portability: missing tools, fallbacks, install hints, VM/WSL handling
- [x] Privacy: everything local; local model via Ollama or no model at all

## Test results (each number says whose machine it came from)

- **Build sandbox (Linux VM, Python 3.12): 136 tests passed, 0 failed**, on repeated full runs, including from a freshly unzipped copy and a clean-venv install.
- **Developer's Windows laptop (Python 3.13, PowerShell): 132 passed, 4 skipped, 0 failed.** The 4 skipped tests only run on real Linux (they parse the live system).
- **Real local AI model: `llama3.2` through Ollama, on the developer's Windows laptop, using the built-in sample laptop data.** It called the right tool for "How much RAM do I have?" and "Can I add more RAM, and how much?" and its answers matched the data (16 GB installed, 64 GB maximum, 32 GB largest module, 1 free slot).
- Real `lscpu`, `free`, `lsblk`, `/proc/meminfo`, `/proc/cpuinfo`, `/etc/os-release` output from the Linux sandbox was parsed by the live tests.
- Bugs found by testing and fixed: empty sudoers username fell back silently; fake machine reported "denied" commands as "missing"; RAM/disk sizes were truncated instead of rounded (2 GB swap printed as "1 GB").

## What was NOT tested

- **Real Linux laptop hardware.** `dmidecode`, `lspci` and `nvidia-smi` were not available in the sandbox, and Windows cannot run them, so those parsers were tested against realistic recorded samples, not live output. On a real Linux laptop, run `python -m hwassist --doctor` and `python -m hwassist --ask "tell me everything"`, and use `scripts/record_fixture.py` to record it as a sample profile.
- Live (non-demo) mode on the developer's own laptop (it is Windows, so it uses demo data).
- AI models other than `llama3.2`. Small models can pick a wrong tool; the tool gate keeps wrong picks harmless and `--backend rules` is the safe fallback.

## Not implemented (by design, see DESIGN.md)

- A privileged helper daemon for root-only data (the scoped sudo rule is used instead).
- An optional cloud-model fallback.