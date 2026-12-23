"""PostToolUse hook (Edit|Write): compile an edited .py with the project .venv interpreter.
An unparsable file crash-loops the bot under run.bat: exit 2; no interpreter found exits 0."""

import os
import subprocess
import sys
from pathlib import Path

from _hook_util import block, log_block, read_payload

# compile, not ast.parse: ast.parse accepts `return` outside a function, which only fails at compile time.
PARSE = "import sys; p = sys.argv[1]; compile(open(p, encoding='utf-8').read(), p, 'exec')"


def _nearest_venv(path: str) -> list:
    """Interpreter of the closest ancestor folder that has a .venv, or []."""
    for folder in Path(path).resolve().parents:
        venv = folder / ".venv"
        for exe in (venv / "Scripts" / "python.exe", venv / "bin" / "python"):
            if exe.is_file():
                return [[str(exe)]]
    return []


def _interpreters(path: str) -> list:
    candidates = _nearest_venv(path)
    root = os.environ.get("CLAUDE_PROJECT_DIR", "")
    if root:
        candidates.append([os.path.join(root, ".venv", "Scripts", "python.exe")])
        candidates.append([os.path.join(root, ".venv", "bin", "python")])
    candidates.append([sys.executable])
    return candidates


def parse_file(path: str) -> tuple:
    """(ok, error_text). ok=True also when no interpreter could be run."""
    for cmd in _interpreters(path):
        try:
            run = subprocess.run(
                [*cmd, "-c", PARSE, path], capture_output=True, text=True, timeout=30
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if run.returncode == 0:
            return True, ""
        if "Traceback" in run.stderr or "SyntaxError" in run.stderr:
            return False, run.stderr.strip()[-1500:]
    return True, ""


def check(payload: dict) -> tuple:
    """Pure decision: (exit_code, message or None). Internal errors fail open."""
    try:
        if payload.get("tool_name") not in ("Edit", "Write"):
            return 0, None
        path = payload.get("tool_input", {}).get("file_path", "")
        if not path.endswith(".py") or not os.path.isfile(path):
            return 0, None
        ok, err = parse_file(path)
        if ok:
            return 0, None
        return 2, f"Python cannot parse {path} (run.bat would crash-loop the bot):\n{err}"
    except Exception as e:
        sys.stderr.write(f"[hook] {Path(__file__).name} internal error: {type(e).__name__}: {e}\n")
        return 0, None


def main() -> int:
    payload = read_payload()
    if payload is None:
        return 0
    code, msg = check(payload)
    if code != 2:
        return 0
    log_block("check_py_syntax", payload, payload.get("tool_input", {}).get("file_path", ""))
    return block(msg)


if __name__ == "__main__":
    sys.exit(main())
