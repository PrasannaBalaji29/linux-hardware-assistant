# Progress tracker

Deadline for the assignment: Dec 14, 10:00 AM. Problem 2 (this project) built first.

## Build log (one commit per piece)

- [x] **Piece 1: safe runner**: allow-list, no-shell execution, trusted PATH, file allow-list, scoped sudo helper
- [x] **Piece 2: parsers + sample machines**: lscpu, free, /proc/meminfo, lsblk, lspci, nvidia-smi, dmidecode; RAM-upgrade maths in code
- [x] **Piece 3: tools**: 8 tools, strict argument validation, honest error paths and fallbacks
- [x] **Piece 4: agent + brains**: tool-calling loop, caching, loop limits, Ollama client, offline rules engine
- [x] **Piece 5: CLI + packaging**: chat, `--ask`, `--doctor`, `--demo`, `--print-sudoers`, pip-installable
- [x] **Piece 6: docs**: README, DESIGN, this file, real demo transcript

## Test results (numbers are from the build sandbox, a Linux VM, not from your laptop)

- **136 automated tests passed**, 0 failed, on two consecutive full runs (Python 3.12).
- A clean-environment install (`pip install .` in a fresh venv, run from another folder) worked, including the bundled sample data.
- Real `lscpu`, `free`, `lsblk`, `/proc/meminfo`, `/proc/cpuinfo`, `/etc/os-release` output from the sandbox itself was parsed by the live tests.
- Bugs found by testing and fixed: empty sudoers username fell back silently; fake machine reported "denied" commands as "missing"; RAM/disk sizes were truncated instead of rounded (2 GB swap printed as "1 GB").

## What was NOT tested (be honest about this in the interview)

- `dmidecode`, `lspci`, `nvidia-smi` were not installable in the sandbox, so those parsers were tested against realistic recorded samples, **not live output from a real laptop**. Run `python -m hwassist --doctor` and `python -m hwassist --ask "tell me everything"` on a real Linux laptop to confirm, and use `scripts/record_fixture.py` to add it as a sample profile.
- The Ollama client was tested against a local fake server that follows Ollama's documented tool-calling format, **not against a real model**. Model quality (does llama3.2 pick the right tool?) is unverified; the tool gate keeps wrong picks harmless.
- Only Python 3.12 was available; the code was syntax-checked for Python 3.9+ but not run on 3.9-3.11.
- PowerShell commands in the README were not run in the sandbox (no PowerShell there).

## Next
- [ ] Push to GitHub
- [ ] Run on a real Linux laptop (or WSL/VM) and record it as a profile
- [ ] Submit the Asama.ai form
- [ ] Problem 1 (social network for AI agents)
