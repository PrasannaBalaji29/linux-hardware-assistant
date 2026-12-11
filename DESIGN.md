# Design notes

This document answers the "things to think about" from the brief, and explains why the code looks the way it does.

## 1. Tool-calling design (the core)

The LLM gets a list of **8 tool schemas** and nothing else: no shell, no file access, no free-text commands.

| Tool | Reads | Needs root? |
|---|---|---|
| `get_system_overview` | `/sys/class/dmi/id/*`, `/etc/os-release`, `uname -sr` | no |
| `get_cpu_info` | `lscpu` (fallback `/proc/cpuinfo`) | no |
| `get_memory_info` | `free -b` (fallback `/proc/meminfo`), `dmidecode` if allowed | optional |
| `get_memory_upgrade_info` | `dmidecode -t memory` | **yes** |
| `get_storage_info` | `lsblk -J -b` | no |
| `get_gpu_info` | `lspci -mm`, `nvidia-smi` | no |
| `get_battery_info` | `/sys/class/power_supply/BAT*` | no |
| `get_capabilities` | which tools exist here | no |

Every tool returns the same **envelope**: `{tool, ok, data, notes, sources, error{type,message,hint}}`.
The LLM never sees raw command output, only this envelope.

**Maths is done in code, not by the LLM.** For "can I add RAM?" `compute_memory_upgrade()` works out used/free slots,
headroom to the BIOS maximum, and the largest standard module that fits (splitting headroom across free slots).
The LLM just reads `largest_module_gb: 32`. LLMs are unreliable at arithmetic, so we don't ask them to do any.

## 2. Safety: read-only and allow-listed, no arbitrary shell

1. **No command strings from the LLM, ever.** Tools take only validated scalar arguments (the only one is a boolean), and those are *never* placed into a command line. Argument injection is impossible by construction.
2. **Fixed argv per command key** in `ALLOWED_COMMANDS`. Unknown key -> `DisallowedCommand`.
3. `subprocess.run(..., shell=False)`, `stdin=DEVNULL`, 8 s timeout, output size cap, clean environment (`LC_ALL=C` so output is parseable in any language).
4. **Trusted PATH only** (`/usr/sbin:/usr/bin:...`), so a fake `lscpu` placed earlier in the user's PATH is never run (tested).
5. **Files are allow-listed by regex.** `product_serial`, `product_uuid`, SSH keys, `/etc/passwd` and `..` tricks are rejected (tested). Serial numbers/asset tags from `dmidecode` are dropped by the parser.
6. **Tool output is treated as untrusted data.** Strings from the machine are stripped of control characters and length-capped before reaching the LLM, they are passed as JSON (never as instructions), and the system prompt says to ignore instructions found inside tool results.
7. Hard limits: 5 LLM round-trips and 6 tool executions per question.
8. A hallucinated tool name or bad arguments return an error to the LLM; nothing runs (tested with a fake model that tries `rm -rf /`).

## 3. Permissions: `dmidecode` needs root

Options considered: (a) run everything as root, (b) a root helper daemon, (c) a scoped sudo rule, (d) fallbacks without root.

We use **(c) + (d)**:
* `python -m hwassist --print-sudoers` prints a rule allowing **exactly** `dmidecode -t memory` as root, nothing more.
* The runner calls `sudo -n <exact command>` (`-n` = never prompt, just fail). If that fails we get a clean `permission_denied` and a hint, never a hang.
* Without root, everything else still works, and the RAM-upgrade tool says plainly what it can't know. We never guess the slot count or maximum.

A privileged daemon (b) is stronger for a shipped product but too heavy to install for this scope; noted under "next steps".

## 4. Accuracy: no hallucinated specs, and "I don't know"

* Facts come only from tool envelopes; the system prompt forbids outside knowledge about this machine.
* Failures are explicit (`ok:false`, `error.type`, `hint`) and the answer path says "I can't determine that".
* Uncertainty is kept: GPU "integrated vs discrete" is labelled *likely* (inferred from vendor), AMD is reported as undetermined rather than over-claimed, "usable RAM" is distinguished from "installed RAM", and the BIOS maximum carries a caveat.
* Soldered RAM (LPDDR / "Row Of Chips") is detected so we don't tell someone to buy a stick that can't fit.
* Offline rules mode **cannot hallucinate at all**; it only formats tool results.

## 5. Portability: distros and missing tools

* Startup/`--doctor` capability discovery with `shutil.which` on the trusted PATH; the system prompt lists tools that are unavailable so the model doesn't try them.
* Fallbacks: `free` -> `/proc/meminfo`, `lscpu` -> `/proc/cpuinfo`, `lspci` missing -> `nvidia-smi` for NVIDIA GPUs.
* Missing tools return install hints (apt/dnf).
* Parsers tolerate version differences: `lsblk` booleans/strings, `mountpoint` vs `mountpoints`, `free` without an `available` column, hybrid CPUs repeating `lscpu` keys, dmidecode sizes in MB or GB.
* VMs/WSL/containers: no DMI/SMBIOS data -> a clear message instead of a crash.

## 6. Privacy: does data leave the machine?

No, with the default design. All commands run locally, and the LLM is a **local Ollama model** reached over `localhost`. The offline rules mode uses no model at all. There is no telemetry and no cloud dependency; the only network call is to the local Ollama URL you configure. Serial numbers/UUIDs are never read into the LLM context.

## 7. Conversation and follow-ups

The agent keeps the message history (trimmed safely so it never starts with an orphan tool message) and caches tool results with a per-tool TTL (battery 5 s, RAM 30 s, static hardware 10 min). "And what about the GPU?" reuses context and calls only the tool it needs. Failed results are *not* cached, so fixing a sudoers rule takes effect on the next question.

## 8. Testing strategy

* **Pure parsers** are tested on recorded real-format output plus nasty edge cases (empty, garbage, "No Module Installed", MB vs GB, string vs bool, 2 free slots, unknown max, at-max, soldered).
* **Security tests** prove the allow-list, no-shell execution, PATH-hijack immunity, sudo scoping.
* **Agent tests** use a scripted fake LLM (incl. one that attempts `rm -rf /`).
* **Ollama client** is tested against a local fake server that follows the documented `/api/chat` tool-calling format.
* **Live tests** run the real `lscpu`, `free`, `lsblk` and `/proc` parsers on the machine running the tests.
* A regression test exists for a real bug found while testing (size rounding truncated 2 GB to "1 GB").

## 9. Known limits / next steps

* `dmidecode`, `lspci`, `nvidia-smi` parsers are tested against realistic recorded samples, not against many real laptops. `scripts/record_fixture.py` makes it easy to add more.
* Small local models can still pick the wrong tool; the strict tool gate contains the damage, and the rules engine is the safe fallback.
* The "maximum RAM" is whatever the BIOS reports, which is sometimes wrong; the answer says so.
* Next: privileged helper daemon over a Unix socket, more tools (network, USB, temperatures), `jc`-style structured parsing, an answer-grounding check that flags numbers not present in tool data.
