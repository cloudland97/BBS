import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import utils.guardian as guardian
from tests.fakes import FakeInteraction


@pytest.fixture(autouse=True)
def _reset_state():
    yield
    guardian._global_cmd_times.clear()
    guardian._user_counts.clear()
    guardian._anonymous_count = 0
    guardian._capped_total = 0
    guardian._lockdown = False
    guardian._lockdown_until = None


def _check_during_lockdown(until_delta: timedelta) -> bool:
    now = datetime.now(timezone.utc)
    guardian._lockdown = True
    guardian._lockdown_until = now + until_delta
    interaction = FakeInteraction(uid=1)
    interaction.guild_id = 999
    interaction.client = SimpleNamespace(guilds=[])
    interaction.user.created_at = now - timedelta(days=365)
    return asyncio.run(guardian.check(interaction))


def test_lockdown_blocks():
    assert _check_during_lockdown(timedelta(minutes=5)) is False


def test_expired_lockdown_lets_users_back_in():
    assert _check_during_lockdown(timedelta(seconds=-1)) is True
