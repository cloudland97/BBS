"""Import smoke test: every first-party module must import cleanly.

The rest of the suite never imports the command modules or bot.py, so a
syntax error or broken import there sails through 470+ green tests (this
happened during the 2026-08-21 refactor). Importing everything is the
cheapest possible net.
"""

import importlib
import os
import pathlib
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

ROOT = pathlib.Path(__file__).resolve().parent.parent

# bot.py wires discord handlers at import time and config.py demands env vars,
# so stub the minimum before importing anything.
os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("SPURS_ICS_URL", "http://test")
os.environ.setdefault("F1_ICS_URL", "http://test")
os.environ.setdefault("FOOTBALL_DATA_TOKEN", "test")


def _module_names():
    names = []
    for pkg in ("utils", "loops"):
        for f in sorted((ROOT / pkg).glob("*.py")):
            if f.stem != "__pycache__":
                names.append(f"{pkg}.{f.stem}" if f.stem != "__init__" else pkg)
    for f in sorted(ROOT.glob("commands*.py")):
        names.append(f.stem)
    names.append("config")
    return names


def test_every_module_imports():
    failures = []
    for name in _module_names():
        try:
            importlib.import_module(name)
        except Exception as e:  # noqa: BLE001 - report every failure kind
            failures.append(f"{name}: {type(e).__name__}: {e}")
    assert not failures, "modules failed to import:\n" + "\n".join(failures)
