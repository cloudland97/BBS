import asyncio
import os
import sys
from datetime import datetime

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


def _frozen_datetime(moment):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return _Frozen


def _match(created_at):
    return {"kills": 1, "matchType": "official", "createdAt": created_at}


class TestPubgDailyDedupe:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.pubg as pubg

        self.pubg = pubg
        self.snapshot = {}
        self.fetched = ([], None)
        self.summarized = []
        self.saved = []

        async def _season(account_id, api_key):
            return {"normal": {}, "ranked": {}}

        async def _recent(account_id, api_key, cutoff):
            return self.fetched

        def _summary(matches, normal, ranked, date_range=None):
            self.summarized.append(list(matches))
            return "recent"

        monkeypatch.setattr(pubg, "PUBG_API_KEY", "key")
        monkeypatch.setattr(pubg, "alert_window_ok", lambda *a, **kw: True)
        monkeypatch.setattr(
            pubg,
            "get_pubg_subscribers",
            lambda: [{"user_id": "1", "account_id": "acc", "season_snapshot": self.snapshot}],
        )
        monkeypatch.setattr(pubg, "fetch_pubg_season_stats", _season)
        monkeypatch.setattr(pubg, "fetch_pubg_unreported_matches", _recent)
        monkeypatch.setattr(pubg, "format_pubg_recent_summary", _summary)
        monkeypatch.setattr(pubg, "format_pubg_stats", lambda *a, **kw: "card")
        monkeypatch.setattr(
            pubg, "update_pubg_snapshot", lambda uid, acc, snap: self.saved.append(snap)
        )
        monkeypatch.setattr(
            pubg, "datetime", _frozen_datetime(datetime(2026, 11, 9, 10, 0, tzinfo=KST))
        )
        self.ctx = LoopCtx()
        monkeypatch.setattr(pubg, "_ctx", self.ctx)
        yield

    def _run(self):
        asyncio.run(self.pubg.pubg_daily_loop())

    def test_later_session_on_a_reported_day_is_reported(self):
        self.snapshot = {"last_match_date": "11/08", "last_match_at": "2026-11-07T17:00:00Z"}
        self.fetched = (
            [
                _match("2026-11-07T17:00:00Z"),
                _match("2026-11-08T11:00:00Z"),
                _match("2026-11-08T12:00:00Z"),
            ],
            "11/08",
        )
        self._run()
        assert len(self.ctx.sent) == 1
        assert [m["createdAt"] for m in self.summarized[0]] == [
            "2026-11-08T11:00:00Z",
            "2026-11-08T12:00:00Z",
        ]
        assert self.saved[-1]["last_match_at"] == "2026-11-08T12:00:00Z"

    def test_range_does_not_recount_already_reported_matches(self):
        self.snapshot = {"last_match_at": "2026-11-07T14:00:00Z"}
        self.fetched = (
            [
                _match("2026-11-07T13:00:00Z"),
                _match("2026-11-07T14:00:00Z"),
                _match("2026-11-08T16:00:00Z"),
            ],
            "11/09",
        )
        self._run()
        assert [m["createdAt"] for m in self.summarized[0]] == ["2026-11-08T16:00:00Z"]

    def test_match_left_unreported_for_days_is_still_reported(self):
        self.snapshot = {"last_match_at": "2026-11-04T12:00:00Z"}
        self.fetched = ([_match("2026-11-05T12:00:00Z")], "11/05")
        self._run()
        assert len(self.ctx.sent) == 1
        assert self.saved[-1]["last_match_at"] == "2026-11-05T12:00:00Z"

    def test_nothing_newer_than_last_report_is_skipped(self):
        self.snapshot = {"last_match_at": "2026-11-08T12:00:00Z"}
        self.fetched = ([_match("2026-11-08T12:00:00Z")], "11/08")
        self._run()
        assert self.ctx.sent == []
        assert self.saved == []

    def test_legacy_day_snapshot_does_not_resend_that_day(self):
        self.snapshot = {"last_match_date": "11/08"}
        self.fetched = (
            [_match("2026-11-07T15:00:00Z"), _match("2026-11-08T14:00:00Z")],
            "11/08",
        )
        self._run()
        assert self.ctx.sent == []

        self.fetched = (
            [_match("2026-11-08T14:00:00Z"), _match("2026-11-08T15:30:00Z")],
            "11/09",
        )
        self._run()
        assert [m["createdAt"] for m in self.summarized[0]] == ["2026-11-08T15:30:00Z"]
