"""result_loop must send the result from Pulselive when football-data never reports FINISHED.

Reproduced 2026-10-25 01:30 KST (Chelsea v Tottenham): football-data stayed
non-FINISHED past the 4 h result window, so no result DM went out at all.
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


class TestResultFallback:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.sports as sports

        self.sports = sports
        self.fd_status = "IN_PLAY"
        kickoff = datetime.now(KST) - timedelta(hours=3)
        match = {"uid": "m1", "start_kst": kickoff, "summary": "Chelsea v Tottenham"}

        async def _ics(_url):
            return b""

        async def _fd_match_cached(_kickoff):
            return {"id": 1, "homeTeam": {"id": 0}}

        async def _fd_match(_match_id):
            return {"status": self.fd_status, "score": {"fullTime": {"home": 1, "away": 2}}}

        async def _pl_result(_kickoff):
            return {
                "is_finished": True,
                "went_to_et": False,
                "home_score": 1,
                "away_score": 2,
                "is_home_tot": False,
            }

        async def _none(*_a, **_kw):
            return None

        monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
        monkeypatch.setattr(sports, "parse_events", lambda _b: [])
        monkeypatch.setattr(sports, "find_recent_spurs_match", lambda _e, hours: match)
        monkeypatch.setattr(sports, "find_fd_match_cached", _fd_match_cached)
        monkeypatch.setattr(sports, "fetch_fd_match", _fd_match)
        monkeypatch.setattr(sports, "fetch_pulselive_result", _pl_result)
        monkeypatch.setattr(sports, "fetch_standings_mini", _none)
        monkeypatch.setattr(sports, "find_next_n_events", lambda _e, _n: [])
        monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
        monkeypatch.setattr(
            sports, "format_matchcentre_result_message", lambda *_a, **_kw: "pulselive"
        )
        monkeypatch.setattr(sports, "format_result_message", lambda *_a, **_kw: "football-data")
        self.ctx = LoopCtx(with_presence=True)
        monkeypatch.setattr(sports, "_ctx", self.ctx)
        yield

    def _tick(self):
        asyncio.run(self.sports.result_loop())

    def test_pulselive_result_is_sent_once_when_fd_never_finishes(self):
        self._tick()
        assert [(m, label) for _u, m, label in self.ctx.sent] == [("pulselive", "result")]

        self.fd_status = "FINISHED"
        self._tick()
        assert len(self.ctx.sent) == 1
