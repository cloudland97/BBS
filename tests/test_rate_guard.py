import asyncio

import pytest

from config import RATE_LIMIT
from tests.fakes import FakeInteraction
from utils import rate_guard


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    rate_guard._user_cmd_times.clear()
    rate_guard._temp_banned.clear()
    monkeypatch.setattr(rate_guard, "fire_and_forget", lambda coro, label: coro.close())
    yield
    rate_guard._user_cmd_times.clear()
    rate_guard._temp_banned.clear()


def _spam(uid: int, n: int) -> list[bool]:
    async def _run():
        return [await rate_guard.check_user_rate(FakeInteraction(uid=uid)) for _ in range(n)]

    return asyncio.run(_run())


class TestPerUserWindow:
    def test_blocks_once_the_limit_is_reached(self):
        results = _spam(1002, RATE_LIMIT)
        assert results[-1] is False
        assert rate_guard._temp_banned.get(1002) is not None

    def test_ban_persists_for_later_interactions(self):
        _spam(1003, RATE_LIMIT)
        assert _spam(1003, 1) == [False]


def test_clicks_in_flight_together_record_one_strike(monkeypatch):
    import time

    from utils import database

    strikes = []

    def _record(uid):
        strikes.append(uid)
        time.sleep(0.05)
        return len(strikes)

    monkeypatch.setattr(database, "record_ban_strike", _record)

    async def _run():
        clicks = [
            rate_guard.check_user_rate(FakeInteraction(uid=1009)) for _ in range(RATE_LIMIT + 3)
        ]
        return await asyncio.gather(*clicks)

    asyncio.run(_run())
    assert strikes == [1009]


def test_a_banned_user_is_stopped_at_the_component_gate(monkeypatch):
    from utils import guardian, ui_helpers

    async def _pass(_interaction):
        return True

    monkeypatch.setattr(guardian, "check", _pass)
    monkeypatch.setattr(ui_helpers, "fire_and_forget", lambda coro, label: coro.close())

    def _click(uid):
        interaction = FakeInteraction(uid=uid)
        interaction.id = uid
        return asyncio.run(ui_helpers._interaction_gate(interaction, "test"))

    _spam(1007, RATE_LIMIT)
    assert _click(1007) is False
    assert _click(1008) is True
