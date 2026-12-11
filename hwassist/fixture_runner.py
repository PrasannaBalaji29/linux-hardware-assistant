"""A fake machine: replays recorded command output from hwassist/fixtures/<profile>/.

Used for (1) --demo mode on Windows/macOS or any non-Linux computer and
(2) deterministic tests. It enforces the same allow-list as the real runner.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Dict, List, Optional

from .runner import (
    ALLOWED_COMMANDS, FAILED, MISSING_TOOL, NOT_FOUND, PERMISSION_DENIED,
    ToolResult, check_file_allowed, get_spec,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def list_profiles() -> List[str]:
    if not FIXTURES_DIR.is_dir():
        return []
    return sorted(p.name for p in FIXTURES_DIR.iterdir() if (p / "profile.json").is_file())


class FixtureRunner:
    def __init__(self, profile: str = "laptop", base: Optional[Path] = None):
        self.base = Path(base) if base else FIXTURES_DIR
        if profile not in list_profiles() and not (self.base / profile / "profile.json").is_file():
            raise ValueError("Unknown demo profile %r. Choose from: %s" % (profile, ", ".join(list_profiles())))
        self.profile = profile
        self.root = self.base / profile
        meta = json.loads((self.root / "profile.json").read_text(encoding="utf-8"))
        self.description = meta.get("description", "")
        self.missing = set(meta.get("missing_commands", []))
        self.denied = set(meta.get("denied_commands", []))
        self.calls: List[str] = []  # handy for tests: what was executed?

    @staticmethod
    def is_root() -> bool:
        return False

    def available(self, key: str) -> bool:
        get_spec(key)
        if key in self.missing:
            return False
        return key in self.denied or (self.root / "commands" / (key + ".txt")).is_file()

    def capabilities(self) -> Dict[str, object]:
        return {
            "platform": "demo (%s)" % self.profile,
            "running_as_root": False,
            "sudo_present": True,
            "commands": {k: self.available(k) for k in ALLOWED_COMMANDS},
        }

    def run(self, key: str) -> ToolResult:
        spec = get_spec(key)
        self.calls.append(key)
        if key in self.missing:
            return ToolResult(False, error_type=MISSING_TOOL,
                              message="'%s' is not installed on this machine." % spec.binary, command=spec.display)
        if key in self.denied:
            return ToolResult(False, error_type=PERMISSION_DENIED,
                              message="'%s' needs root permission." % spec.binary, command=spec.display)
        if not (self.root / "commands" / (key + ".txt")).is_file():
            return ToolResult(False, error_type=MISSING_TOOL,
                              message="'%s' is not installed on this machine." % spec.binary, command=spec.display)
        text = (self.root / "commands" / (key + ".txt")).read_text(encoding="utf-8")
        return ToolResult(True, text, command=spec.display)

    def read_file(self, path: str) -> ToolResult:
        check_file_allowed(path)
        self.calls.append(path)
        target = self.root / "files" / path.lstrip("/")
        if not target.is_file():
            return ToolResult(False, error_type=NOT_FOUND, message="%s does not exist." % path, command=path)
        return ToolResult(True, target.read_text(encoding="utf-8"), command=path)
