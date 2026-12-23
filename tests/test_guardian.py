"""Tests for utils/guardian.py whitelist parsing and access control."""

import asyncio
import importlib
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest

import utils.guardian as guardian


def _reload_guardian():
    """Reload the module so module-level WHITELIST_GUILD_IDS re-reads env vars."""
    return importlib.reload(guardian)


@pytest.fixture(autouse=True)
def _restore_guardian_module():
    """Reload guardian back to its default (no-env) state after each test so
    module-level WHITELIST_GUILD_IDS doesn't leak a test-set value into other
    test modules that import utils.guardian."""
    yield
    import os

    os.environ.pop("WHITELIST_GUILD_IDS", None)
    _reload_guardian()


class TestWhitelistGuildIdsParsing:
    def test_empty_whitelist_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("WHITELIST_GUILD_IDS", raising=False)
        mod = _reload_guardian()
        assert mod.WHITELIST_GUILD_IDS == frozenset()


class TestIsWhitelisted:
    def test_denied_guild_returns_false(self, monkeypatch):
        monkeypatch.setenv("WHITELIST_GUILD_IDS", "123456789012345678")
        mod = _reload_guardian()
        assert mod.is_whitelisted(999999999999999999) is False

    def test_none_guild_id_returns_false(self, monkeypatch):
        monkeypatch.delenv("WHITELIST_GUILD_IDS", raising=False)
        mod = _reload_guardian()
        assert mod.is_whitelisted(None) is False


@pytest.fixture
def _reset_guardian_state():
    """Reset the in-memory rate/lockdown globals before a state test."""
    guardian._reset_cmd_window()
    guardian._lockdown = False
    guardian._lockdown_until = None
    yield
    guardian._reset_cmd_window()
    guardian._lockdown = False
    guardian._lockdown_until = None


class TestGlobalRateCount:
    def test_reaches_lockdown_threshold(self, _reset_guardian_state):
        count = 0
        for _ in range(guardian.GLOBAL_RATE_LIMIT):
            count = guardian._record_and_count()
        # The GLOBAL_RATE_LIMIT-th call reports a count at the trigger threshold.
        assert count >= guardian.GLOBAL_RATE_LIMIT


class TestLockdownAutoExpiry:
    def test_active_lockdown_returns_true(self, _reset_guardian_state):
        guardian._lockdown = True
        guardian._lockdown_until = datetime.now(timezone.utc) + timedelta(minutes=5)
        assert guardian.is_in_lockdown() is True


class TestEnterExitLockdown:
    def _stub_tg_notify(self, monkeypatch):
        async def _noop(*a, **kw):
            return None

        stub = types.ModuleType("utils.tg_notify")
        stub.notify_lockdown = _noop
        monkeypatch.setitem(sys.modules, "utils.tg_notify", stub)

    def test_enter_sets_state_and_expiry(self, _reset_guardian_state, monkeypatch):
        self._stub_tg_notify(monkeypatch)

        async def _run():
            await guardian.enter_lockdown("global rate exceeded")
            await asyncio.sleep(0)  # let the scheduled notify task finish

        asyncio.run(_run())
        assert guardian._lockdown is True
        assert guardian._lockdown_until is not None
        # Auto-unlock is scheduled ~LOCKDOWN_DURATION_MIN minutes out.
        remaining = guardian._lockdown_until - datetime.now(timezone.utc)
        assert timedelta(minutes=guardian.LOCKDOWN_DURATION_MIN - 1) < remaining
        assert remaining <= timedelta(minutes=guardian.LOCKDOWN_DURATION_MIN)


class TestBanLadder:
    """Escalating rate-limit ban durations by 48h strike count."""

    def test_ladder_tiers(self):
        assert guardian.ban_duration_for_strikes(1) == 300
        assert guardian.ban_duration_for_strikes(2) == 3600
        assert guardian.ban_duration_for_strikes(3) == 86400
