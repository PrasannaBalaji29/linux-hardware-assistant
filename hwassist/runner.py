"""Safe, read-only execution of system-inspection commands.

Security model (the important part of this project):

* The LLM never writes a shell command. It can only pick a *tool name*; the
  tool then asks this module to run a command by *key* (e.g. "lscpu").
* Every key maps to a fixed argv list in ALLOWED_COMMANDS. No user or LLM text
  is ever placed into an argv, so argument injection is impossible by design.
* Commands run with shell=False, a fixed trusted PATH, a clean environment,
  a timeout and an output-size cap.
* Files can only be read if their path matches a small allow-list of regexes
  (no serial numbers, no UUIDs, no arbitrary paths).
* Root-only commands (dmidecode) are never run by escalating the whole app.
  We use `sudo -n` on one exact command, which a scoped sudoers rule allows.
"""
from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from typing import Dict, List, Optional

SAFE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
DEFAULT_TIMEOUT_S = 8
MAX_OUTPUT_CHARS = 500_000
MAX_FILE_BYTES = 65_536

# Error types a ToolResult can carry.
MISSING_TOOL = "missing_tool"
PERMISSION_DENIED = "permission_denied"
TIMEOUT = "timeout"
FAILED = "failed"
NOT_FOUND = "not_found"


class DisallowedCommand(Exception):
    """Raised when code asks for a command or file that is not allow-listed."""


@dataclass(frozen=True)
class CommandSpec:
    key: str
    argv: tuple
    needs_root: bool = False
    description: str = ""

    @property
    def binary(self) -> str:
        return self.argv[0]

    @property
    def display(self) -> str:
        return " ".join(self.argv)


ALLOWED_COMMANDS: Dict[str, CommandSpec] = {
    spec.key: spec
    for spec in (
        CommandSpec("uname", ("uname", "-sr"), description="Kernel name and release"),
        CommandSpec("lscpu", ("lscpu",), description="CPU details"),
        CommandSpec("free", ("free", "-b"), description="Memory usage in bytes"),
        CommandSpec(
            "lsblk",
            ("lsblk", "-J", "-b", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,MODEL,ROTA,TRAN"),
            description="Disks and partitions as JSON",
        ),
        CommandSpec("lspci", ("lspci", "-mm"), description="PCI devices (machine-readable)"),
        CommandSpec(
            "nvidia_smi",
            (
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader,nounits",
            ),
            description="NVIDIA GPU name, VRAM and driver",
        ),
        CommandSpec(
            "dmidecode_memory",
            ("dmidecode", "-t", "memory"),
            needs_root=True,
            description="RAM slots and maximum capacity from BIOS tables (needs root)",
        ),
    )
}

# Only these files can be read. Note what is NOT here: product_serial,
# product_uuid, board_serial, MAC addresses... private data never gets read.
ALLOWED_FILE_PATTERNS = (
    re.compile(r"^/proc/meminfo$"),
    re.compile(r"^/proc/cpuinfo$"),
    re.compile(r"^/etc/os-release$"),
    re.compile(
        r"^/sys/class/dmi/id/"
        r"(sys_vendor|product_name|product_version|board_vendor|board_name|"
        r"bios_vendor|bios_version|bios_date|chassis_type)$"
    ),
    re.compile(
        r"^/sys/class/power_supply/BAT[0-9]/"
        r"(status|capacity|technology|manufacturer|model_name|cycle_count|"
        r"energy_full|energy_full_design|charge_full|charge_full_design)$"
    ),
)


@dataclass
class ToolResult:
    ok: bool
    stdout: str = ""
    error_type: Optional[str] = None
    message: str = ""
    command: str = ""


def get_spec(key: str) -> CommandSpec:
    try:
        return ALLOWED_COMMANDS[key]
    except (KeyError, TypeError):
        raise DisallowedCommand("Command %r is not on the allow-list." % (key,))


def check_file_allowed(path: str) -> None:
    if (
        not isinstance(path, str)
        or ".." in path
        or "\x00" in path
        or not any(p.match(path) for p in ALLOWED_FILE_PATTERNS)
    ):
        raise DisallowedCommand("File %r is not on the allow-list." % (path,))


class LiveRunner:
    """Runs allow-listed commands on the real machine."""

    def __init__(self, timeout: int = DEFAULT_TIMEOUT_S):
        self.timeout = timeout

    # -- environment ------------------------------------------------------
    @staticmethod
    def is_root() -> bool:
        return hasattr(os, "geteuid") and os.geteuid() == 0

    @staticmethod
    def _resolve(binary: str) -> Optional[str]:
        # Look only in trusted system dirs, never in the user's own PATH.
        return shutil.which(binary, path=SAFE_PATH)

    def available(self, key: str) -> bool:
        return self._resolve(get_spec(key).binary) is not None

    def capabilities(self) -> Dict[str, object]:
        return {
            "platform": "linux" if os.name == "posix" else os.name,
            "running_as_root": self.is_root(),
            "sudo_present": self._resolve("sudo") is not None,
            "commands": {k: self.available(k) for k in ALLOWED_COMMANDS},
        }

    # -- running ----------------------------------------------------------
    def run(self, key: str) -> ToolResult:
        spec = get_spec(key)  # raises DisallowedCommand for anything unknown
        exe = self._resolve(spec.binary)
        if exe is None:
            return ToolResult(
                False,
                error_type=MISSING_TOOL,
                message="'%s' is not installed on this machine." % spec.binary,
                command=spec.display,
            )
        argv: List[str] = [exe] + list(spec.argv[1:])
        if spec.needs_root and not self.is_root():
            sudo = self._resolve("sudo")
            if sudo is None:
                return ToolResult(
                    False,
                    error_type=PERMISSION_DENIED,
                    message="'%s' needs root and sudo is not available." % spec.binary,
                    command=spec.display,
                )
            argv = [sudo, "-n"] + argv  # -n: never prompt, fail instead

        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout,
                shell=False,
                stdin=subprocess.DEVNULL,
                env={"PATH": SAFE_PATH, "LC_ALL": "C", "LANG": "C"},
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ToolResult(
                False,
                error_type=TIMEOUT,
                message="'%s' took longer than %ss." % (spec.binary, self.timeout),
                command=spec.display,
            )
        except OSError as exc:
            return ToolResult(
                False, error_type=FAILED, message="Could not start '%s': %s" % (spec.binary, exc),
                command=spec.display,
            )

        if proc.returncode != 0:
            err = (proc.stderr or "").strip()
            low = err.lower()
            denied_words = (
                "password is required", "not allowed", "may not run sudo",
                "a terminal is required", "permission denied", "operation not permitted",
                "must be root", "need to be root",
            )
            if any(w in low for w in denied_words):
                return ToolResult(
                    False,
                    error_type=PERMISSION_DENIED,
                    message="'%s' needs root permission." % spec.binary,
                    command=spec.display,
                )
            return ToolResult(
                False,
                error_type=FAILED,
                message="'%s' failed: %s" % (spec.binary, err[:200] or "no error text"),
                command=spec.display,
            )
        return ToolResult(True, proc.stdout[:MAX_OUTPUT_CHARS], command=spec.display)

    def read_file(self, path: str) -> ToolResult:
        check_file_allowed(path)
        try:
            with open(path, "rb") as fh:
                raw = fh.read(MAX_FILE_BYTES)
        except FileNotFoundError:
            return ToolResult(False, error_type=NOT_FOUND, message="%s does not exist." % path, command=path)
        except PermissionError:
            return ToolResult(False, error_type=PERMISSION_DENIED, message="No permission to read %s." % path, command=path)
        except OSError as exc:
            return ToolResult(False, error_type=FAILED, message="Could not read %s: %s" % (path, exc), command=path)
        return ToolResult(True, raw.decode("utf-8", errors="replace"), command=path)


_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")


def build_sudoers_snippet(user: Optional[str] = None) -> str:
    """Return the scoped sudoers rule that lets `user` run ONLY our root command."""
    if user is None:
        user = getpass.getuser()
    if not _USER_RE.match(user):
        raise ValueError("Unusual user name %r; write the sudoers rule by hand." % user)
    lines = [
        "# Save as /etc/sudoers.d/hwassist using:  sudo visudo -f /etc/sudoers.d/hwassist",
        "# This allows ONE exact command as root, nothing else.",
    ]
    for spec in ALLOWED_COMMANDS.values():
        if spec.needs_root:
            exe = shutil.which(spec.binary, path=SAFE_PATH) or "/usr/sbin/" + spec.binary
            lines.append("%s ALL=(root) NOPASSWD: %s %s" % (user, exe, " ".join(spec.argv[1:])))
    return "\n".join(lines) + "\n"
