"""Distinguish dependency advisories from unavailable audit evidence."""

import subprocess
import sys
from pathlib import Path


def audit(directory: Path) -> int:
    try:
        result = subprocess.run(["uv", "audit", "--locked"], cwd=directory, timeout=180)
    except (OSError, subprocess.TimeoutExpired):
        print("Lock audit unavailable. Check uv and OSV connectivity.", file=sys.stderr)
        return 2
    if result.returncode == 1:
        print("Lock audit reported advisories. Review the report above.", file=sys.stderr)
        return 1
    if result.returncode:
        print(
            "Lock audit could not complete. Check the lock and OSV connectivity.", file=sys.stderr
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(audit(Path.cwd()))
