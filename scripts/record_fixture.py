"""Record YOUR machine as a new demo profile (Linux only).

    python scripts/record_fixture.py my_laptop

Creates hwassist/fixtures/my_laptop/ from real, allow-listed command output.
Serial numbers, asset tags and UUIDs are replaced with [REDACTED] before saving.
Review the files before you share them.
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hwassist.runner import ALLOWED_COMMANDS, LiveRunner  # noqa: E402

SECRET = re.compile(r"^(\s*(Serial Number|Asset Tag|UUID|SKU Number|Part Number):).*$", re.I | re.M)
FILES = [
    "/etc/os-release", "/proc/meminfo", "/proc/cpuinfo",
    *["/sys/class/dmi/id/" + n for n in ("sys_vendor", "product_name", "product_version", "bios_vendor", "bios_version", "bios_date", "chassis_type")],
    *["/sys/class/power_supply/BAT0/" + n for n in ("status", "capacity", "technology", "cycle_count", "energy_full", "energy_full_design", "charge_full", "charge_full_design")],
]


def scrub(text: str) -> str:
    return SECRET.sub(lambda m: m.group(1) + " [REDACTED]", text)


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"[a-z0-9_]{1,30}", sys.argv[1]):
        print("Usage: python scripts/record_fixture.py profile_name   (lowercase letters, digits, _)")
        return 2
    root = Path(__file__).resolve().parent.parent / "hwassist" / "fixtures" / sys.argv[1]
    (root / "commands").mkdir(parents=True, exist_ok=True)
    live = LiveRunner()
    missing, denied = [], []
    for key in ALLOWED_COMMANDS:
        res = live.run(key)
        if res.ok:
            (root / "commands" / (key + ".txt")).write_text(scrub(res.stdout), encoding="utf-8")
        elif res.error_type == "permission_denied":
            denied.append(key)
        else:
            missing.append(key)
    for path in FILES:
        res = live.read_file(path)
        if res.ok:
            target = root / "files" / path.lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(scrub(res.stdout), encoding="utf-8")
    (root / "profile.json").write_text(json.dumps({"description": "Recorded from a real machine", "missing_commands": missing, "denied_commands": denied}, indent=2) + "\n")
    print("Saved profile to", root, "| missing:", missing, "| denied (needs root):", denied)
    return 0


if __name__ == "__main__":
    sys.exit(main())
