"""Shared helpers for the Claude Code hooks in this directory.
Stdlib only: hooks run under the system `py` launcher, so a third-party import dies silently."""

import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

_GIT_COMMIT = re.compile(r"\bgit\s+(?:-\S+\s+(?:[^-\s]\S*\s+)?)*commit\b")
_HEREDOC_BODY = re.compile(r"<<-?\s*['\"]?(\w+)['\"]?\n.*?\n\1\s*$", re.S | re.M)
HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
GUARD_LOG = Path(os.environ.get("CLAUDE_GUARD_LOG", "C:/DEV/.claude/guard_log.jsonl"))


def strip_git_commit_heredoc(command: str) -> str:
    if _GIT_COMMIT.search(command):
        return _HEREDOC_BODY.sub("<<HEREDOC_STRIPPED", command)
    return command


def read_payload(hook: str) -> dict | None:
    try:
        return json.loads(sys.stdin.buffer.read().decode("utf-8", "replace"))
    except Exception as e:
        sys.stderr.write(f"[hook] {hook} internal error: {type(e).__name__}: {e}\n")
        return None


def run(hook: str, check, field: str) -> int:
    payload = read_payload(hook)
    if payload is None:
        return 0
    code, msg = check(payload)
    if code != 2:
        return 0
    log_block(hook, payload, payload.get("tool_input", {}).get(field, ""))
    return block(msg)


def log_block(hook: str, payload: dict, summary: str) -> None:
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
    sys.stderr.buffer.write((message + "\n").encode("utf-8"))
    sys.stderr.buffer.flush()
    return 2
