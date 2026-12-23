#!/usr/bin/env python
"""Pre-push hook: run lint and tests with the project venv, not whatever `python` git put on PATH.
Stdlib only, so any interpreter can start it."""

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
    # No venv checked out (CI containers, a cloner running tests directly):
    # the current interpreter is the best guess.
    return sys.executable


def main() -> int:
    # Lint first so a violation fails before the slower test run.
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
