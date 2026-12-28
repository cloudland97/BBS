import asyncio
from datetime import datetime, timedelta

import pytest

from config import KST
from tests.fakes import LoopCtx


class TestResultFallback:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.sports as sports

        self.sports = sports
        self.fd_status = "IN_PLAY"
        self.fd_score = {"home": 1, "away": 2}
        kickoff = datetime.now(KST) - timedelta(hours=3)
        match = {"uid": "m1", "start_kst": kickoff, "summary": "Chelsea v Tottenham"}

        async def _ics(_url):
            return b""

        async def _fd_match_cached(_kickoff):
            return {"id": 1, "homeTeam": {"id": 0}}

        async def _fd_match(_match_id):
            return {"status": self.fd_status, "score": {"fullTime": self.fd_score}}

        async def _pl_result(_kickoff):
            return {
                "is_finished": True,
                "went_to_et": False,
                "home_score": 1,
                "away_score": 2,
                "home_scorers": ["a"],
                "away_scorers": ["b", "c"],
                "is_home_tot": False,
            }

        async def _no_standings(*_a, **_kw):
            return [], None

        async def _none():
            return None

        monkeypatch.setattr(sports, "_kor_result_check", _none)
        monkeypatch.setattr(sports, "refresh_fd_snapshot", _none)
        monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
        monkeypatch.setattr(sports, "parse_events", lambda _b: [])
        monkeypatch.setattr(sports, "find_recent_spurs_match", lambda _e, hours: match)
        monkeypatch.setattr(sports, "find_fd_match_cached", _fd_match_cached)
        monkeypatch.setattr(sports, "fetch_fd_match", _fd_match)
        monkeypatch.setattr(sports, "fetch_pulselive_result", _pl_result)
        monkeypatch.setattr(sports, "fetch_standings_mini", _no_standings)
        monkeypatch.setattr(sports, "find_next_event", lambda _e: None)
        monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
        monkeypatch.setattr(
            sports, "format_matchcentre_result_message", lambda *_a, **_kw: "pulselive"
        )
        monkeypatch.setattr(sports, "format_result_message", lambda *_a, **_kw: "football-data")
        self.ctx = LoopCtx()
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

    def test_a_kill_while_the_card_is_built_does_not_lose_the_result(self, monkeypatch):
        async def _killed(*_a, **_kw):
            raise asyncio.CancelledError

        self.fd_status = "FINISHED"
        with monkeypatch.context() as patched:
            patched.setattr(self.sports, "fetch_standings_mini", _killed)
            with pytest.raises(asyncio.CancelledError):
                self._tick()
        self._tick()
        assert len(self.ctx.sent) == 1

    def test_a_finished_match_without_a_score_waits_for_one(self, monkeypatch):
        async def _no_pulselive(_kickoff):
            return None

        monkeypatch.setattr(self.sports, "fetch_pulselive_result", _no_pulselive)
        self.fd_status, self.fd_score = "FINISHED", {"home": None, "away": None}
        self._tick()
        assert self.ctx.sent == []

        self.fd_score = {"home": 1, "away": 2}
        self._tick()
        assert [m for _u, m, _label in self.ctx.sent] == ["football-data"]
