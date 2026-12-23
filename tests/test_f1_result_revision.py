"""f1_result_loop sends one revision DM when post-race penalties change the sent classification."""

import asyncio
from datetime import date, datetime, timedelta, timezone

import pytest

from tests.fakes import LoopCtx

_POINTS = [25, 18, 15, 12, 10, 8, 6, 4, 2, 1, 0, 0]


def _race(order, *, hours_ago=5, results=True):
    start = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    entries = [
        {
            "position": str(i + 1),
            "positionText": str(i + 1),
            "points": str(_POINTS[i]),
            "grid": str(i + 1),
            "Driver": {"code": code, "familyName": code},
            "Constructor": {"name": "Team"},
        }
        for i, code in enumerate(order)
    ]
    return {
        "season": "2026",
        "round": "21",
        "raceName": "Test GP",
        "date": start.date().isoformat(),
        "time": start.strftime("%H:%M:%SZ"),
        "results": entries if results else [],
    }


ORDER_A = [f"D{i:02d}" for i in range(1, 13)]
ORDER_B = ORDER_A[:1] + [ORDER_A[2], ORDER_A[1]] + ORDER_A[3:]


class TestResultRevision:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.sports_f1 as f1

        self.f1 = f1
        self.race = None

        async def _true():
            return True

        async def _fetch(_session):
            return self.race

        async def _noop(_race):
            return None

        class _Today(date):
            @classmethod
            def today(cls):
                return date.fromisoformat(self.race["date"]) if self.race else date.today()

        monkeypatch.setattr(f1, "_f1_active_window", _true)
        monkeypatch.setattr(f1, "fetch_f1_last_result", _fetch)
        monkeypatch.setattr(f1, "_check_jolpica_behind_ics", _noop)
        monkeypatch.setattr(f1, "_get_session", lambda: None)
        monkeypatch.setattr(f1, "get_subscribers_for_source", lambda _s: [1])
        monkeypatch.setattr(f1, "_date", _Today)
        self.ctx = LoopCtx()
        monkeypatch.setattr(f1, "_ctx", self.ctx)

    def _tick(self, race):
        self.race = race
        asyncio.run(self.f1.f1_result_loop())

    def _labels(self):
        return [label for _u, _m, label in self.ctx.sent]

    def test_swap_sends_exactly_one_revision_marking_both(self):
        from utils.i18n import t as _t

        self._tick(_race(ORDER_A))
        self._tick(_race(ORDER_A))
        assert self._labels() == ["f1_result"]

        self._tick(_race(ORDER_B))
        self._tick(_race(ORDER_B))
        assert self._labels() == ["f1_result", "f1_result_rev"]
        card = self.ctx.sent[1][1]
        body = card.sections[0]
        assert "**D03** D03 · Team  +18pts ▲1" in body
        assert "**D02** D02 · Team  +15pts ▼1" in body
        assert "**D01** D01 · Team  +25pts\n" in body
        assert card.subtitle == _t("f1_result_revised_note")

    def test_second_revision_sends_then_cap_at_two(self):
        self._tick(_race(ORDER_A))
        self._tick(_race(ORDER_B))
        self._tick(_race(ORDER_A))
        assert self._labels() == ["f1_result", "f1_result_rev", "f1_result_rev"]
        self._tick(_race(ORDER_B))
        assert self._labels() == ["f1_result", "f1_result_rev", "f1_result_rev"]

    def test_empty_or_failed_fetch_is_not_a_revision(self):
        self._tick(_race(ORDER_A))
        self._tick(_race(ORDER_A, results=False))
        self._tick(None)
        self._tick(_race(ORDER_A[:9]))
        assert self._labels() == ["f1_result"]

    def test_late_revision_until_14_days(self):
        self._tick(_race(ORDER_A, hours_ago=5))
        self._tick(_race(ORDER_B, hours_ago=10 * 24))
        self._tick(_race(ORDER_A, hours_ago=14 * 24 + 1))
        assert self._labels() == ["f1_result", "f1_result_rev"]
