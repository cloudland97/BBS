"""Tests for utils/pulselive_lineup.py — the Pulselive lineup fallback.

conftest.py stubs discord, aiohttp, dotenv, and provides a temp DB fixture.
"""

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import utils.pulselive_lineup as pl
from utils.i18n import t as _t


class TestFetchPulseliveLineupStarterCountGuard:
    def test_unpublished_lineup_returns_none(self):
        """Fewer than 11 starters per side means the team sheet is not published yet —
        sending it as fact to subscribers cannot be recalled."""
        assert self._lineup(home_starters=10) is None
        assert self._lineup(home_starters=11)["home_team"] == "Tottenham Hotspur"

    def _lineup(self, home_starters):
        kickoff = datetime(2026, 9, 19, 20, 0, tzinfo=ZoneInfo("Asia/Seoul"))
        match_id = 2645244
        fake_lineups = {
            "home_team": {
                "players": [{"id": i, "position": "Forward"} for i in range(home_starters)],
                "formation": {"formation": "4-2-3-1", "lineup": [], "subs": []},
            },
            "away_team": {
                "players": [{"id": i, "position": "Forward"} for i in range(11)],
                "formation": {"formation": "4-4-2", "lineup": [], "subs": []},
            },
        }
        fake_envelope = {
            "competition": "Premier League",
            "matchWeek": 4,
            "homeTeam": {"name": "Tottenham Hotspur"},
            "awayTeam": {"name": "Aston Villa"},
            "period": "PreMatch",
        }

        pl._matchid_cache.clear()
        pl._lineup_cache.clear()

        async def _run():
            with (
                patch.object(pl, "get_session", lambda: None),
                patch.object(pl, "_find_match_id", AsyncMock(return_value=match_id)),
                patch.object(pl, "_fetch_lineups", AsyncMock(return_value=fake_lineups)),
                patch.object(pl, "_fetch_envelope", AsyncMock(return_value=fake_envelope)),
            ):
                return await pl.fetch_pulselive_lineup(kickoff)

        return asyncio.run(_run())


class TestFetchPulseliveResultOwnGoal:
    def test_an_own_goal_is_suffixed_not_bare(self):
        """An Own goal event names the opposing player under the benefiting
        team's side; printing it bare would misattribute the goal as ours."""
        kickoff = datetime(2026, 9, 19, 20, 0, tzinfo=ZoneInfo("Asia/Seoul"))
        fake_envelope = {
            "matchId": "12345",
            "competition": "Premier League",
            "period": "FullTime",
            "homeTeam": {"name": "Tottenham Hotspur", "score": 2},
            "awayTeam": {"name": "Arsenal", "score": 0},
        }
        fake_events = [
            {
                "key": "goal:tot:1:1",
                "kind": "goal",
                "side": "tot",
                "minute": "10",
                "player": "Opponent Player",
                "assist": "",
                "detail": "Own",
            },
        ]

        async def _run():
            with (
                patch.object(pl, "fetch_pulselive_envelope", AsyncMock(return_value=fake_envelope)),
                patch(
                    "utils.pulselive_events.fetch_pulselive_events",
                    AsyncMock(return_value=fake_events),
                ),
            ):
                return await pl.fetch_pulselive_result(kickoff)

        result = asyncio.run(_run())
        assert result["home_scorers"] == [f"Opponent Player 10' {_t('og_suffix')}"]
        assert result["away_scorers"] == []


class TestFetchPulseliveResultSettlement:
    """The /v2 envelope's `resultType` and penalty fields decide whether a result
    DM goes out and what it says. Measured 2026-09-20: `period` is `FullTime` at
    the 90min whistle AND after extra time, so `period` alone cannot gate the send."""

    def _result(self, envelope_extra):
        kickoff = datetime(2026, 9, 19, 20, 0, tzinfo=ZoneInfo("Asia/Seoul"))
        envelope = {
            "matchId": "2649029",
            "competition": "English League Cup",
            "period": "FullTime",
            "homeTeam": {"name": "Tottenham Hotspur", "score": 1},
            "awayTeam": {"name": "Barnsley", "score": 1},
            **envelope_extra,
        }

        async def _run():
            with (
                patch.object(pl, "fetch_pulselive_envelope", AsyncMock(return_value=envelope)),
                patch(
                    "utils.pulselive_events.fetch_pulselive_events",
                    AsyncMock(return_value=[]),
                ),
            ):
                return await pl.fetch_pulselive_result(kickoff)

        return asyncio.run(_run())

    def test_fulltime_without_a_result_type_is_not_finished(self):
        assert self._result({})["is_finished"] is False

    def test_a_shootout_carries_its_tally(self):
        result = self._result(
            {"resultType": "PenaltyShootout", "homePenaltyScore": 5, "awayPenaltyScore": 4}
        )
        assert result["is_finished"] is True
        assert (result["home_pens"], result["away_pens"]) == (5, 4)
