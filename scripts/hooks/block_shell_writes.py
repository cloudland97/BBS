import re
import shlex
import sys
from pathlib import Path

from _hook_util import block, log_block, read_payload, strip_git_commit_heredoc

GUARDED = r"(?:\.md|\.py|i18n\.json)\b"
GUARDED_EXT = re.compile(GUARDED, re.IGNORECASE)
# `>` counts as a redirect only after whitespace, line start, an fd digit or `&`,
# so a `<topic>.md` style angle-bracket in a grep pattern does not match.
REDIRECT = re.compile(
    r"""(?:(?:^|[\s\d&])>>?\|?|\btee\b[^|;&]*?)\s*['"]?[^\s'";|&]*""" + GUARDED, re.IGNORECASE
)
OPEN_WRITE = re.compile(
    r"""open\([^)]*""" + GUARDED + r"""[^)]*['"][wa][a-zA-Z+]*['"]"""
    r"""|open\([^)]*['"][wa][a-zA-Z+]*['"][^)]*""" + GUARDED,
    re.IGNORECASE,
)
PY_WRITE_CALL = re.compile(r"\bwrite_text\(|\bwrite_bytes\(")
SED_INPLACE = re.compile(r"\bsed\b[^|;&]*?(\s-[a-zA-Z]*i\b|\s--in-place\b)")
VAR_BOUND = re.compile(
    r"""\b(\w+)\s*(?:=|\bin\b)\s*[\[\(]?\s*['"][^'"\n]*""" + GUARDED + r"""['"]""",
    re.IGNORECASE,
)
GUARDED_TARGET = re.compile(r"(?:\.md|\.py|(?:^|[\\/])i18n\.json)$", re.IGNORECASE)
HEREDOC_BODY = re.compile(r"(<<-?\s*(['\"]?)(\w+)\2[^\n]*)\n.*?\n[ \t]*\3[ \t]*$", re.S | re.M)
WRITERS = ("cp", "mv", "perl", "curl")
# Words that may stand before a command without being one.
PREFIXES = frozenset(
    "sudo env command exec nohup time then do else if while until ! { && ||".split()
)
ASSIGNMENT = re.compile(r"\w+=")
# Stops at a switch that takes the rest of the word as its value, such as a script glued to -ne.
PERL_INPLACE = re.compile(r"-(?:(?![eEFIMmx])[a-zA-Z0-9])*i")
CP_TARGET_DIR = re.compile(r"-[a-zA-RT-Z]*t|--t")
# Matches only when the suffix value is the next word.
CP_SUFFIX = re.compile(r"-[a-zA-RT-Z]*S|--su[a-z]*")
BARE_VARIABLE = re.compile(r"\$(?:(\w+)|\{(\w+)\})")
CURL_OUTPUT = re.compile(r"(?:-[a-zA-Z#]*?o|--output(?:=|$))(.*)", re.S)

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


def _split(text: str) -> list:
    lexer = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    return list(lexer)


def _segments(command: str) -> list:
    """Words of each simple command, without redirections."""
    text = HEREDOC_BODY.sub(r"\1", command).replace("\\\n", " ")
    try:
        tokens = _split(text)
    except ValueError:
        # An apostrophe in a comment breaks the quoting of the whole text, not of every line.
        tokens = []
        for line in text.split("\n"):
            for part in (line, re.split(r"\s#", line)[0]):
                try:
                    tokens += [*_split(part), "\n"]
                    break
                except ValueError:
                    continue
    segments, words, skip = [], [], False
    for token in tokens:
        if not token or token.strip("();<>|&\n"):
            if not skip:
                words.append(token)
            skip = False
        elif "<" in token or ">" in token:
            # The fd digit of `2>` arrives as its own word and would pass for an operand.
            if words and words[-1].isdigit():
                words.pop()
            skip = True
        else:
            segments.append(words)
            words, skip = [], False
    return [*segments, words]


def _guarded_kind(path: str) -> str:
    m = GUARDED_TARGET.search(path)
    return m.group().lstrip("\\/").lower() if m else ""


def _operands(args: list) -> list:
    """Sources and destination of a cp or mv; empty when -t names a directory as the destination."""
    out, options = [], True
    rest = iter(args)
    for arg in rest:
        if arg.startswith("#"):
            break
        if not options or not arg.startswith("-"):
            out.append(arg)
        elif arg == "--":
            options = False
        elif CP_TARGET_DIR.match(arg):
            return []
        elif CP_SUFFIX.fullmatch(arg):
            next(rest, None)
    return out


def _strips_kind(source: str, dest: str, kind: str) -> bool:
    """A rename loop: `$f` onto `${f%.md}-old.md` shows that the variable holds a .md path."""
    m = BARE_VARIABLE.fullmatch(source)
    return bool(m) and f"${{{m[1] or m[2]}%{kind}}}" in dest.replace("%%", "%")


def _writes_guarded(name: str, args: list) -> bool:
    if name == "perl":
        return any(PERL_INPLACE.match(a) for a in args)
    if name == "curl":
        for i, arg in enumerate(args):
            m = CURL_OUTPUT.fullmatch(arg)
            if m and GUARDED_TARGET.search(m.group(1) or "".join(args[i + 1 : i + 2])):
                return True
        return False
    *sources, dest = _operands(args) or [""]
    kind = _guarded_kind(dest)
    # cp and mv keep the bytes, so only a source of another or unknown type is a disguised write.
    return bool(kind) and any(
        _guarded_kind(s) != kind and not _strips_kind(s, dest, kind) for s in sources
    )


def _command_write(command: str) -> bool:
    if not any(name in command for name in WRITERS):
        return False
    for words in _segments(command):
        for i, word in enumerate(words):
            name = re.split(r"[\\/]", word)[-1].removesuffix(".exe")
            before = words[:i]
            if (
                name in WRITERS
                and (
                    all(w in PREFIXES or ASSIGNMENT.match(w) for w in before)
                    or "xargs" in before
                    or before[-1] in ("-exec", "-execdir")
                )
                and _writes_guarded(name, words[i + 1 :])
            ):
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
    return _indirect_write(command) or _command_write(command)


def check(payload: dict) -> tuple:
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
