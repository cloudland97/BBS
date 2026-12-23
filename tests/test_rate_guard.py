"""Tests for the shared per-user rate limiter.

The point of these is the 2026-08-22 finding: button/select/modal interactions
went through View.interaction_check, which never touched the per-user window,
so component spam only burned the bot-wide guardian budget and could lock every
other user out for 30 minutes without the spammer ever being throttled.
"""

import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

discord_stub = types.ModuleType("discord")
discord_stub.Object = object
sys.modules.setdefault("discord", discord_stub)

dotenv_stub = types.ModuleType("dotenv")
dotenv_stub.load_dotenv = lambda *a, **kw: None
sys.modules.setdefault("dotenv", dotenv_stub)

os.environ.setdefault("DISCORD_TOKEN", "test")
os.environ.setdefault("SPURS_ICS_URL", "http://test")
os.environ.setdefault("F1_ICS_URL", "http://test")
os.environ.setdefault("FOOTBALL_DATA_TOKEN", "test")

import pytest  # noqa: E402

from config import RATE_LIMIT  # noqa: E402
from utils import rate_guard  # noqa: E402
from tests.fakes import FakeInteraction  # noqa: E402


def _Interaction(uid: int):
    """Minimal stand-in usable by both entry points - neither the tree check nor
    BotView.interaction_check touches anything else on the object."""
    return FakeInteraction(uid=uid)


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    rate_guard._user_cmd_times.clear()
    rate_guard._temp_banned.clear()

    # Keep the test off the real DB and off Telegram.
    async def _noop(*a, **kw):
        return None

    monkeypatch.setattr(rate_guard, "fire_and_forget", lambda coro, label: coro.close())
    yield
    rate_guard._user_cmd_times.clear()
    rate_guard._temp_banned.clear()


def _spam(uid: int, n: int) -> list[bool]:
    async def _run():
        return [await rate_guard.check_user_rate(_Interaction(uid)) for _ in range(n)]

    return asyncio.run(_run())


class TestPerUserWindow:
    def test_blocks_once_the_limit_is_reached(self):
        results = _spam(1002, RATE_LIMIT)
        assert results[-1] is False
        assert rate_guard._temp_banned.get(1002) is not None

    def test_ban_persists_for_later_interactions(self):
        _spam(1003, RATE_LIMIT)

        async def _again():
            return await rate_guard.check_user_rate(_Interaction(1003))

        assert asyncio.run(_again()) is False


class TestSharedAcrossEntryPoints:
    """Slash commands and component clicks must count against one window."""

    def test_component_clicks_count_toward_the_same_ban(self):
        # Simulating the mixed traffic that used to be free: half the budget
        # spent on "slash commands", the rest on "button clicks" - same helper,
        # same window, so the ban still lands.
        half = RATE_LIMIT // 2
        first = _spam(1007, half)
        assert all(first)
        rest = _spam(1007, RATE_LIMIT - half)
        assert rest[-1] is False

    def test_botview_and_tree_use_the_same_helper(self):
        """Guard against the regression re-appearing as a copy-paste divergence."""
        import inspect

        import commands
        from utils import ui_helpers

        tree_src = inspect.getsource(commands._interaction_check)
        gate_src = inspect.getsource(ui_helpers._interaction_gate)
        assert "check_user_rate" in tree_src
        assert "check_user_rate" in gate_src
        # Views and modals must both route through that one gate, or a modal
        # becomes an unmetered entry point (2026-09-06 audit B-06).
        for owner in (ui_helpers.BotView, ui_helpers.BotModal):
            assert "_interaction_gate" in inspect.getsource(owner.interaction_check)
