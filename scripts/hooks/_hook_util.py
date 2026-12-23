"""Shared helpers for the Claude Code hooks in this directory.
Stdlib only: hooks run under the system `py` launcher, so a third-party import dies silently."""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

# `git -C <path> commit` is the usual shape here, so global options between
# git and commit are allowed.
_GIT_COMMIT = re.compile(r"\bgit\s+(?:-\S+\s+(?:\S+\s+)?)*commit\b")
_HEREDOC_BODY = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?\n.*?\n\1\s*$", re.S | re.M)
HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
GUARD_LOG = Path(os.environ.get("CLAUDE_GUARD_LOG", "C:/DEV/.claude/guard_log.jsonl"))


def strip_git_commit_heredoc(command: str) -> str:
    """Replace a `git commit` heredoc body (data, not code) with a placeholder."""
    if _GIT_COMMIT.search(command):
        return _HEREDOC_BODY.sub("<<HEREDOC_STRIPPED", command)
    return command


def read_payload() -> dict | None:
    """Parse the hook JSON from stdin; None on any error (fail-open)."""
    try:
        return json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception as e:
        sys.stderr.write(f"[hook] {Path(__file__).name} internal error: {type(e).__name__}: {e}\n")
        return None


def log_block(hook: str, payload: dict, summary: str) -> None:
    """Append one JSON line per block to GUARD_LOG; skip if its folder is missing; never raise."""
    try:
        if not GUARD_LOG.parent.is_dir():
            return
        entry = {
            "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
            "hook": hook,
            "cwd": payload.get("cwd", ""),
            "summary": str(summary)[:200],
        }
        with GUARD_LOG.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:  # noqa: S110 - a failed audit line must not change the hook's verdict
        pass


def block(message: str) -> int:
    """Write the reason to stderr as UTF-8 and return the blocking exit code."""
    sys.stderr.buffer.write((message + "\n").encode("utf-8"))
    sys.stderr.buffer.flush()
    return 2
