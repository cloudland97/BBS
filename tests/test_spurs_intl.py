import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from tests.fakes import LoopCtx
from utils.espn_intl import parse_spurs_players


def _sub(minute):
    return {"clock": {"displayValue": minute}, "substitution": True, "redCard": False}


def _red(minute):
    return {"clock": {"displayValue": minute}, "substitution": False, "redCard": True}


def _row(pid, *, starter=False, came_on=False, went_off=False, plays=(), goals=0.0, assists=0.0):
    return {
        "athlete": {"id": pid, "displayName": f"Player {pid}"},
        "starter": starter,
        "subbedIn": came_on,
        "subbedOut": went_off,
        "plays": list(plays),
        "stats": [
            {"name": "totalGoals", "value": goals},
            {"name": "goalAssists", "value": assists},
        ],
    }


def _summary(rows, *, periods=(1, 2), completed=True):
    return {
        "header": {
            "league": {"name": "International Friendly"},
            "competitions": [
                {
                    "status": {"type": {"name": "STATUS_FULL_TIME", "completed": completed}},
                    "competitors": [
                        {"homeAway": "home", "score": "2", "team": {"displayName": "Home"}},
                        {"homeAway": "away", "score": "1", "team": {"displayName": "Away"}},
                    ],
                }
            ],
        },
        "keyEvents": [{"period": {"number": n}} for n in periods],
        "rosters": [{"roster": rows}, {"roster": [_row("opponent", starter=True)]}],
    }


class TestParse:
    def _minutes(self, rows, **kwargs):
        parsed = parse_spurs_players(_summary(rows, **kwargs), {r["athlete"]["id"] for r in rows})
        return {p["name"]: p["minutes"] for p in parsed["players"]}

    def test_minutes_for_each_way_of_playing(self):
        rows = [
            _row("1", starter=True),
            _row("2", starter=True, went_off=True, plays=[_sub("73'")]),
            _row("3", came_on=True, plays=[_sub("73'")]),
            _row("4", came_on=True, went_off=True, plays=[_sub("46'"), _sub("80'")]),
            _row("5"),
            _row("6", starter=True, plays=[_red("45'+2'")]),
            _row("7", came_on=True, plays=[_sub("90'+8'")]),
        ]
        assert self._minutes(rows) == {
            "Player 1": 90,
            "Player 2": 73,
            "Player 3": 17,
            "Player 4": 34,
            "Player 6": 45,
            "Player 7": 1,
        }

    def test_extra_time_counts_to_120_but_a_shootout_alone_does_not(self):
        rows = [_row("1", starter=True), _row("2", came_on=True, plays=[_sub("100'")])]
        assert self._minutes(rows, periods=(1, 2, 3, 4)) == {"Player 1": 120, "Player 2": 20}
        assert self._minutes(rows[:1], periods=(1, 2, 5)) == {"Player 1": 90}

    def test_goals_assists_and_a_malformed_row_beside_a_good_one(self):
        rows = [
            _row("1", came_on=True, plays=[]),
            _row("2", starter=True, goals=2.0, assists=1.0),
            _row("3", starter=True, goals=1.0),
        ]
        parsed = parse_spurs_players(_summary(rows), {"1", "2"})
        assert [(p["name"], p["goals"], p["assists"]) for p in parsed["players"]] == [
            ("Player 2", 2, 1)
        ]

    def test_unfinished_match_is_not_parsed(self):
        assert parse_spurs_players(_summary([], completed=False), {"1"}) is None


class TestLoop:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.sports_intl as intl

        self.intl = intl
        kickoff = datetime.now(timezone.utc) - timedelta(hours=5)
        self.summaries = {
            "a": _summary([_row("1", starter=True)]),
            "b": _summary([_row("1", starter=True)]),
        }

        async def _matches(_day):
            return [{"id": key, "kickoff": kickoff} for key in ("a", "b")]

        async def _squad():
            return {"1"}

        async def _fetch(event_id, _league):
            return self.summaries[event_id]

        monkeypatch.setattr(intl, "get_subscribers_for_source", lambda source: [1])
        monkeypatch.setattr(intl, "fetch_senior_matches", _matches)
        monkeypatch.setattr(intl, "fetch_spurs_squad", _squad)
        monkeypatch.setattr(intl, "fetch_espn_summary", _fetch)
        monkeypatch.setattr(intl, "_checked", {})
        self.ctx = LoopCtx()
        monkeypatch.setattr(intl, "_ctx", self.ctx)

    def _tick(self):
        asyncio.run(self.intl.spurs_intl_loop())

    def test_a_failed_summary_is_retried_while_the_other_match_goes_out_once(self):
        good = self.summaries["b"]
        self.summaries["b"] = None
        self._tick()
        self._tick()
        assert [len(card.sections) for _uids, card, _label in self.ctx.sent] == [1]

        self.summaries["b"] = good
        self._tick()
        self._tick()
        assert [len(card.sections) for _uids, card, _label in self.ctx.sent] == [1, 1]

    def test_incomplete_rosters_are_read_again_instead_of_dropped(self):
        del self.summaries["a"]["rosters"][0]
        self.summaries["b"] = _summary([_row("1", came_on=True, plays=[])])
        self._tick()
        assert self.ctx.sent == []

        self.summaries["a"] = _summary([_row("1", starter=True)])
        self.summaries["b"] = _summary([_row("1", came_on=True, plays=[_sub("60'")])])
        self._tick()
        assert [len(card.sections) for _uids, card, _label in self.ctx.sent] == [2]

    def test_a_released_delivery_is_sent_again_on_the_next_tick(self):
        send = self.ctx.send_dms

        async def _nobody(*_args, **_kwargs):
            return 0

        self.ctx.send_dms = _nobody
        self._tick()
        self.ctx.send_dms = send
        self._tick()
        self._tick()
        assert [len(card.sections) for _uids, card, _label in self.ctx.sent] == [2]
