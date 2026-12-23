"""PreToolUse hook (Edit|Write): block Korean in .py comments, docstrings and log calls (CP949).
String literals pass (they are data); .omc/ is ignored. Exit 2 blocks; internal errors exit 0."""

import io
import re
import sys
import tokenize
from pathlib import Path

from _hook_util import HANGUL, block, log_block, read_payload

TRIPLE_QUOTED = re.compile(r'("""|\'\'\')(.*?)\1', re.S)
QUOTED = re.compile(r"""("[^"\n]*"|'[^'\n]*')""")
LOG_CALL = re.compile(
    r"\b(?:logger|logging|log)\.(?:debug|info|warning|error|critical|exception)\("
)


def _scan_tokens(text: str) -> list:
    hits = []
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT and HANGUL.search(tok.string):
            hits.append((tok.start[0], tok.string.strip()))
        elif tok.type == tokenize.STRING and tok.string.lstrip("rRbBuUfF")[:3] in ('"""', "'''"):
            if HANGUL.search(tok.string):
                hits.append((tok.start[0], tok.string.strip()[:60]))
    return hits


def _scan_fallback(text: str) -> list:
    """Fragment scan for an Edit snippet that tokenize cannot parse whole."""
    hits = []
    for m in TRIPLE_QUOTED.finditer(text):
        if HANGUL.search(m.group(2)):
            hits.append((text.count("\n", 0, m.start()) + 1, m.group(0).strip()[:60]))
    for lineno, line in enumerate(text.split("\n"), start=1):
        stripped = QUOTED.sub("", line)
        if "#" in stripped and HANGUL.search(stripped[stripped.index("#") :]):
            hits.append((lineno, line.strip()[:60]))
    return hits


def find_hits(text: str) -> list:
    """(lineno, snippet) for every Korean comment, docstring or log message."""
    try:
        hits = _scan_tokens(text)
    except (tokenize.TokenError, SyntaxError, IndentationError):
        hits = _scan_fallback(text)
    for lineno, line in enumerate(text.split("\n"), start=1):
        if LOG_CALL.search(line) and HANGUL.search(line):
            hits.append((lineno, line.strip()[:60]))
    return sorted(set(hits))


def _is_target(path: str) -> bool:
    norm = path.replace("\\", "/")
    return norm.endswith(".py") and "/.omc/" not in norm and not norm.startswith(".omc/")


def check(payload: dict) -> tuple:
    """Pure decision: (exit_code, message or None). Internal errors fail open."""
    try:
        tool = payload.get("tool_name")
        tool_input = payload.get("tool_input", {})
        path = tool_input.get("file_path", "")
        if tool not in ("Edit", "Write") or not _is_target(path):
            return 0, None
        text = tool_input.get("content" if tool == "Write" else "new_string", "")
        if not isinstance(text, str):
            return 0, None
        hits = find_hits(text)
        if not hits:
            return 0, None
        listed = "\n".join(f"  line {n}: {s}" for n, s in hits[:5])
        return 2, (
            "BLOCKED: Korean in a .py comment, docstring or log message (CLAUDE.md: "
            "English only in source; Hangul in source caused the CP949 incidents).\n"
            f"{listed}\nRewrite in English. Korean user-facing text goes to utils/i18n.json."
        )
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
    log_block("block_korean_comments", payload, payload.get("tool_input", {}).get("file_path", ""))
    return block(msg)


if __name__ == "__main__":
    sys.exit(main())
