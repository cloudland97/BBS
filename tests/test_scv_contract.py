"""What BBS-SCV reads out of this repo's source and bot.log (its tg_config, cmd_digest, cmd_discord).

SCV fails quietly when these drift: loop thresholds fall back to a default, the digest counts nothing.
"""

import ast
import asyncio
import logging
import re
from pathlib import Path

from utils import failure_alert
from utils.decorators import loop_error_handler
from utils.loop_registry import LOOP_REGISTRY

_ROOT = Path(__file__).resolve().parents[1]
_LINE = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
_DATE = "%Y-%m-%d %H:%M:%S"


def test_the_registry_source_gives_scv_every_interval():
    tree = ast.parse((_ROOT / "utils" / "loop_registry.py").read_text(encoding="utf-8"))
    seen = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "LoopDefinition":
            kw = {k.arg: k.value for k in node.keywords}
            seen[ast.literal_eval(kw["id"])] = ast.literal_eval(kw["interval_sec"])
    assert seen == {d.id: d.interval_sec for d in LOOP_REGISTRY}


def test_run_bat_stamps_every_start_for_the_restart_storm_count():
    script = (_ROOT / "run.bat").read_text(encoding="utf-8", errors="replace")
    assert "echo [%date% %time%] bot start >> logs\\startup_error.txt" in script


def test_bot_log_lines_match_what_scv_greps(caplog, monkeypatch):
    assert f'"{_LINE}", datefmt="{_DATE}"' in (_ROOT / "bot.py").read_text(encoding="utf-8")
    monkeypatch.setattr("utils.decorators.record_loop_run", lambda _name: None)

    async def boom():
        raise ValueError("x")

    async def _run():
        failure_alert.record_failure("Some source", after_s=0)
        await loop_error_handler("demo_loop")(boom)()
        await asyncio.sleep(0)

    with caplog.at_level(logging.WARNING):
        asyncio.run(_run())
    fmt = logging.Formatter(_LINE, datefmt=_DATE)
    text = "\n".join(fmt.format(r) for r in caplog.records)
    assert re.search(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[WARNING\]", text)
    assert re.search(r"upstream '(.+?)' (?:still )?failing", text).group(1) == "Some source"
    assert re.search(r"\] loops\.(\w+): \1 error: ", text)
