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

KO = chr(0xC2E4) + chr(0xD328)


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
            "cat a.txt &> bot.py",
            "cat a.txt >| bot.py",
            "cp /tmp/x.txt bot.py",
            "cd /c/DEV/BBS && cp -f /tmp/x.txt 'docs/OPS.md' 2>/dev/null",
            "# don't keep the old one\nmv /tmp/i18n.txt \\\n  utils/i18n.json",
            "cp docs/OPS.md bot.py",
            "cp $SRC bot.py",
            "cp /tmp/x.* bot.py",
            "mv /tmp/other.json utils/i18n.json",
            "cp /tmp/x.txt bot.py # don't lose it",
            "cp bot.py.bak bot.py",
            "cp -S .py /tmp/x.txt bot.py",
            'for f in docs/*; do mv "$g" "archive/${f%.md}-old.md"; done',
            "perl -pi -e 's/a/b/;s/c/d/' bot.py",
            "grep -rl a docs | xargs perl -i.bak -pe 's/a/b/' # *.md",
            "curl -s -o bot.py https://example.com/x",
            "curl -sSLo docs/OPS.md https://example.com/x",
            "curl https://example.com/x --output=utils/i18n.json",
        ],
    )
    def test_blocks_a_shell_write_to_a_guarded_file(self, command):
        assert shell_writes.check(_bash(command))[0] == 2

    @pytest.mark.parametrize(
        "command",
        [
            "cp bot.py /tmp/backup/",
            "cp bot.py /tmp/bot.py.bak",
            "cp docs/OPS.md docs/LOOPS.md /tmp/backup",
            "mv docs/OPS.md archive/ && cat README.md",
            "cp -t /tmp/backup bot.py config.py",
            "cp bot.py /tmp/backup/ # keep bot.py",
            "cp -S .bak docs/a.md docs/b.md",
            "cp -vt /tmp/backup x.txt bot.py",
            'for f in docs/*.md; do mv "$f" "archive/${f%.md}-old.md"; done',
            "perl -ne'print if /i/' bot.py",
            "mv docs/a.md archive/b.md",
            "cp CLAUDE.md backup/DEV-CLAUDE.md",
            'cp "$OLD/bot.py" /tmp/old_bot.py',
            "cp utils/i18n.json /tmp/backup/i18n.json",
            "git mv utils/a.py utils/b.py",
            "grep -n 'cp x bot.py' docs/OPS.md",
            "curl -s https://example.com/bot.py -o /tmp/x.txt",
            "perl -ne 'print if /i/' bot.py",
            "perl -Mstrict -e 'print 1' bot.py",
            "cat bot.py 2>&1 | head",
            "cat > /tmp/notes.txt <<'EOF'\nmv x.txt docs/OPS.md\nEOF",
        ],
    )
    def test_reading_or_copying_a_guarded_file_out_passes(self, command):
        assert shell_writes.check(_bash(command))[0] == 0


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

    @pytest.mark.parametrize(
        "fragment",
        [
            f'    logger.warning(\n        "{KO}: %s",\n        e,\n    )\n',
            f'    except OSError as e:\n        self.logger.error(\n            "{KO}: %s", e\n        )\n',
            f'    else:\n        logger.info(\n            "{KO}",\n',
            f'def f():\n    "{KO}"\n    return 1\n',
            f'logger.info("{KO}',
            f'x = "a\\"#"; logger.info("{KO}")\n    else:\n',
            f'logger.log(level, "{KO}: %s", e)\n',
            f'    logger.warn(\n        "{KO}",\n',
        ],
    )
    def test_multi_line_log_call_and_plain_docstring_are_blocked(self, fragment):
        assert korean.check(_edit("loops/x.py", fragment))[0] == 2

    @pytest.mark.parametrize(
        "fragment",
        [
            f'"{KO}"',
            f'    else:\n        logger.info(\n            "sent"\n        )\n        name = "{KO}"\n',
            f'logger.info("sent")\nNAMES = {{"a": "{KO}"}}\n',
            f'logger.info("sent"); name = "{KO}"\n',
            f'HINT = "logger.info(x) {KO}"\n',
        ],
    )
    def test_korean_data_strings_pass(self, fragment):
        assert korean.check(_edit("loops/x.py", fragment))[0] == 0


class TestCheckPySyntax:
    def test_a_syntax_error_is_reported(self, tmp_path):
        path = tmp_path / "bad.py"
        path.write_text("def f(:\n    pass\n", encoding="utf-8")
        code, msg = py_syntax.check(_write(str(path), ""))
        assert code == 2
        assert "SyntaxError" in msg
