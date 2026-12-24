import ast
import io
import re
import sys
import textwrap
import tokenize
import warnings
from pathlib import Path

from _hook_util import HANGUL, block, log_block, read_payload

TRIPLE_QUOTED = re.compile(r'("""|\'\'\')(.*?)\1', re.S)
QUOTED = re.compile(r"""("[^"\n]*"|'[^'\n]*')""")
LOG_NAMES = ("logger", "logging", "log")
LOG_METHODS = ("debug", "info", "warning", "error", "critical", "exception")
LOG_CALL = re.compile(rf"\b(?:{'|'.join(LOG_NAMES)})\.(?:{'|'.join(LOG_METHODS)})\(")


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
    hits = []
    for m in TRIPLE_QUOTED.finditer(text):
        if HANGUL.search(m.group(2)):
            hits.append((text.count("\n", 0, m.start()) + 1, m.group(0).strip()[:60]))
    for lineno, line in enumerate(text.split("\n"), start=1):
        stripped = QUOTED.sub("", line)
        if "#" in stripped and HANGUL.search(stripped[stripped.index("#") :]):
            hits.append((lineno, line.strip()[:60]))
    return hits


def _parse(text: str) -> ast.Module | None:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return ast.parse(textwrap.dedent(text))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def _is_log_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    owner = node.func.value
    name = getattr(owner, "id", None) or getattr(owner, "attr", None)
    return name in LOG_NAMES and node.func.attr in LOG_METHODS


def _scan_ast(tree: ast.Module, whole_file: bool) -> list:
    nodes = []
    for node in ast.walk(tree):
        if _is_log_call(node):
            nodes += ast.walk(node)
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) or (
            # An edit fragment that is only a string literal parses as a module docstring.
            whole_file and isinstance(node, ast.Module)
        ):
            if node.body and isinstance(node.body[0], ast.Expr):
                nodes.append(node.body[0].value)
    return [
        (n.lineno, n.value.strip()[:60])
        for n in nodes
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and HANGUL.search(n.value)
    ]


def _scan_log_calls(text: str) -> list:
    hits = []
    for m in LOG_CALL.finditer(text):
        if "#" in QUOTED.sub("", text[text.rfind("\n", 0, m.start()) + 1 : m.start()]):
            continue
        first_line = text.count("\n", 0, m.start())
        depth = 0
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text[m.start() :]).readline):
                if tok.type == tokenize.OP:
                    depth += (tok.string in "([{") - (tok.string in ")]}")
                    if depth == 0 and tok.string == ")":
                        break
                elif HANGUL.search(tok.string):
                    hits.append((first_line + tok.start[0], tok.string.strip()[:60]))
        except (tokenize.TokenError, SyntaxError):
            continue
    return hits


def find_hits(text: str, whole_file: bool = True) -> list:
    try:
        hits = _scan_tokens(text)
    except (tokenize.TokenError, SyntaxError, IndentationError):
        hits = _scan_fallback(text)
    tree = _parse(text)
    hits += _scan_log_calls(text) if tree is None else _scan_ast(tree, whole_file)
    for lineno, line in enumerate(text.split("\n"), start=1):
        if LOG_CALL.search(line) and HANGUL.search(line):
            hits.append((lineno, line.strip()[:60]))
    return sorted(set(hits))


def _is_target(path: str) -> bool:
    norm = path.replace("\\", "/")
    return norm.endswith(".py") and "/.omc/" not in norm and not norm.startswith(".omc/")


def check(payload: dict) -> tuple:
    try:
        tool = payload.get("tool_name")
        tool_input = payload.get("tool_input", {})
        path = tool_input.get("file_path", "")
        if tool not in ("Edit", "Write") or not _is_target(path):
            return 0, None
        text = tool_input.get("content" if tool == "Write" else "new_string", "")
        if not isinstance(text, str):
            return 0, None
        hits = find_hits(text, whole_file=tool == "Write")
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
