#!/usr/bin/env python

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _interpreter() -> str:
    for candidate in (
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / ".venv" / "bin" / "python",
    ):
        if candidate.exists():
            return str(candidate)
    return sys.executable


def main() -> int:
    lint = subprocess.call(
        [_interpreter(), "-m", "ruff", "check", "."],
        cwd=str(ROOT),
    )
    if lint != 0:
        return lint
    cmd = [_interpreter(), "-m", "pytest", "-q", *sys.argv[1:]]
    return subprocess.call(cmd, cwd=str(ROOT))


if __name__ == "__main__":
    raise SystemExit(main())
