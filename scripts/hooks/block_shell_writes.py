"""PreToolUse hook (Bash): block shell writes to .md, .py and i18n.json (Git Bash heredocs
silently strip escapes and flip line endings). Exit 2 blocks; internal errors fail open."""

import re
import sys
from pathlib import Path

from _hook_util import block, log_block, read_payload, strip_git_commit_heredoc

GUARDED = r"(?:\.md|\.py|i18n\.json)\b"
GUARDED_EXT = re.compile(GUARDED, re.IGNORECASE)
# `>` counts as a redirect only after whitespace, line start or an fd digit,
# so a `<topic>.md` style angle-bracket in a grep pattern does not match.
REDIRECT = re.compile(
    r"""(?:(?:^|[\s\d])>>?|\btee\b[^|;&]*?)\s*['"]?[^\s'";|&]*""" + GUARDED, re.IGNORECASE
)
# Only when the guarded name and a write mode sit in the same open() call.
OPEN_WRITE = re.compile(
    r"""open\([^)]*""" + GUARDED + r"""[^)]*['"][wa][a-zA-Z+]*['"]"""
    r"""|open\([^)]*['"][wa][a-zA-Z+]*['"][^)]*""" + GUARDED,
    re.IGNORECASE,
)
PY_WRITE_CALL = re.compile(r"\bwrite_text\(|\bwrite_bytes\(")
# sed in-place only, limited to the same pipe segment.
SED_INPLACE = re.compile(r"\bsed\b[^|;&]*?(\s-[a-zA-Z]*i\b|\s--in-place\b)")
# `p = 'x.md'; open(p, 'w')` escapes OPEN_WRITE, so bind the name first.
VAR_BOUND = re.compile(
    r"""\b(\w+)\s*(?:=|\bin\b)\s*[\[\(]?\s*['"][^'"\n]*""" + GUARDED + r"""['"]""",
    re.IGNORECASE,
)

BLOCK_MSG = (
    "BLOCKED: shell write to a guarded file (.md, .py or i18n.json). A heredoc strips "
    "one escape layer and can flip CRLF/LF, so the file is corrupted with exit code 0. "
    "Use the Edit/Write tools for these files; for a generated rewrite, put the script "
    "in a file first and run `python script.py`. If this is a false positive, split "
    "the command and add the case to tests/test_hooks.py instead of working around it."
)


def _indirect_write(command: str) -> bool:
    for name in {m.group(1) for m in VAR_BOUND.finditer(command)}:
        if re.search(r"""open\(\s*""" + re.escape(name) + r"""\s*,\s*['"][wa]""", command):
            return True
        if re.search(r"\b" + re.escape(name) + r"\.write_(?:text|bytes)\(", command):
            return True
    return False


def is_blocked(command: str) -> bool:
    command = strip_git_commit_heredoc(command)
    if not GUARDED_EXT.search(command):
        return False
    if REDIRECT.search(command) or SED_INPLACE.search(command):
        return True
    if OPEN_WRITE.search(command) or PY_WRITE_CALL.search(command):
        return True
    return _indirect_write(command)


def check(payload: dict) -> tuple:
    """Pure decision: (exit_code, message or None). Internal errors fail open."""
    try:
        if payload.get("tool_name") != "Bash":
            return 0, None
        command = payload.get("tool_input", {}).get("command", "")
        if isinstance(command, str) and is_blocked(command):
            return 2, BLOCK_MSG
        return 0, None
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
    log_block("block_shell_writes", payload, payload.get("tool_input", {}).get("command", ""))
    return block(msg)


if __name__ == "__main__":
    sys.exit(main())
