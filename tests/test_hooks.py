"""Decision functions of the Claude Code hooks in scripts/hooks/.

Each hook exposes check(payload) -> (exit_code, message); 2 blocks, 0 passes.
The hooks are stdlib-only and loaded by path here because scripts/hooks is not
a package.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parent.parent / "scripts" / "hooks"
if str(HOOKS) not in sys.path:
    sys.path.insert(0, str(HOOKS))


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shell_writes = _load("block_shell_writes")
korean = _load("block_korean_comments")
py_syntax = _load("check_py_syntax")


def _bash(command: str) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": command}}


class TestBlockShellWrites:
    @pytest.mark.parametrize(
        "command",
        [
            "echo hi > docs/OPS.md",
            "cat <<'EOF' >> README.md\nx\nEOF",
            "python -c \"open('utils/i18n.json','w').write('{}')\"",
            "python - <<'EOF'\nopen('loops/context.py', 'w').write(s)\nEOF",
            "python -c \"p='utils/i18n.json'; open(p,'w')\"",
            "sed -i 's/a/b/' docs/LOOPS.md",
            "python -c \"Path('bot.py').write_text(s)\"",
            "printf x | tee docs/SCHEMA.md",
        ],
    )
    def test_blocks_a_shell_write_to_a_guarded_file(self, command):
        assert shell_writes.check(_bash(command))[0] == 2


def _write(path: str, content: str) -> dict:
    return {"tool_name": "Write", "tool_input": {"file_path": path, "content": content}}


def _edit(path: str, new_string: str) -> dict:
    return {"tool_name": "Edit", "tool_input": {"file_path": path, "new_string": new_string}}


class TestBlockKoreanComments:
    def test_korean_comment_in_a_full_file_is_blocked(self):
        code = "x = 1  # \uc124\uba85\n"
        assert korean.check(_write("loops/x.py", code))[0] == 2

    def test_korean_docstring_is_blocked(self):
        code = 'def f():\n    """\ud55c\uae00 \uc124\uba85"""\n    return 1\n'
        assert korean.check(_write("loops/x.py", code))[0] == 2

    def test_korean_log_message_is_blocked(self):
        code = 'logger.warning("\uc2e4\ud328: %s", e)\n'
        code_, msg = korean.check(_write("loops/x.py", code))
        assert code_ == 2
        assert "line 1" in msg

    def test_edit_fragment_that_does_not_tokenize_still_scans_comments(self):
        fragment = "        else:\n            y = 2  # \uac12\n"
        assert korean.check(_edit("loops/x.py", fragment))[0] == 2


class TestCheckPySyntax:
    def test_a_syntax_error_is_reported(self, tmp_path):
        path = tmp_path / "bad.py"
        path.write_text("def f(:\n    pass\n", encoding="utf-8")
        code, msg = py_syntax.check(_write(str(path), ""))
        assert code == 2
        assert "SyntaxError" in msg
