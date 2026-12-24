import asyncio
import os
import sys
from datetime import datetime

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


def _ev(kind, minute, pid, player, stamp, side="tot", period="SecondHalf", card="Yellow"):
    slot = f"{kind}:{side}:{period}:{minute}"
    return {
        "key": f"{kind}:{side}:{stamp}:{pid}",
        "slot": f"{slot}:{card}" if kind == "card" else slot,
        "pid": pid,
        "kind": kind,
        "side": side,
        "minute": minute,
        "period": period,
        "player": player,
        "assist": "",
        "detail": "Goal" if kind == "goal" else "",
    }


class TestLiveDedupe:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.sports as sports
        import utils.failure_alert as failure_alert

        self.sports = sports
        self.feed = []
        self.envelope = None

        async def _ics(_url):
            return b""

        async def _events(_kickoff):
            return list(self.feed)

        async def _envelope(_kickoff):
            return self.envelope

        live = {
            "uid": "m1",
            "start_kst": datetime(2026, 11, 7, 22, 0, tzinfo=KST),
            "summary": "Leeds v Spurs",
        }
        monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
        monkeypatch.setattr(sports, "parse_events", lambda _b: [])
        monkeypatch.setattr(sports, "find_live_match", lambda _e: live)
        monkeypatch.setattr(sports, "fetch_pulselive_events", _events)
        monkeypatch.setattr(sports, "fetch_pulselive_envelope", _envelope)
        monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
        monkeypatch.setattr(sports, "_format_live_event", lambda e, _s: (e["key"], "live"))
        monkeypatch.setattr(
            sports, "_format_sub_group", lambda g: ("+".join(e["key"] for e in g), "live")
        )
        monkeypatch.setattr(failure_alert, "record_success", lambda _s: None)
        monkeypatch.setattr(sports, "_live", sports._LiveState())
        sports._live.held_ticks = {}
        self.ctx = LoopCtx()
        monkeypatch.setattr(sports, "_ctx", self.ctx)
        self._score(0, 0)
        self._tick([])
        self.envelope = None
        yield

    def _tick(self, feed):
        self.feed = feed
        asyncio.run(self.sports.live_score_loop())

    def _sent_keys(self):
        return [k for _u, m, _l in self.ctx.sent for k in m.split("+")]

    def test_a_goal_re_stamped_by_the_feed_is_sent_once(self):
        self._tick([_ev("goal", "79", "435997", "Noah Okafor", "20261107T140841+0000")])
        self._tick([_ev("goal", "79", "435997", "Noah Okafor", "20261107T141041+0000")])
        assert len(self.ctx.sent) == 1

    def test_a_card_without_a_player_is_held_then_sent_once_named(self):
        self._tick([_ev("card", "51", "", "", "t1")])
        assert self.ctx.sent == []
        self._tick([_ev("card", "51", "p9", "Pedro Porro", "t2")])
        self._tick([_ev("card", "51", "p9", "Pedro Porro", "t3")])
        assert [m for _u, m, _l in self.ctx.sent] == ["card:tot:t2:p9"]

    def test_three_subs_in_one_minute_each_alert_in_one_dm(self):
        self._tick([_ev("sub", "65", p, "Name " + p, "t" + p) for p in ("1", "2", "3")])
        assert len(self.ctx.sent) == 1
        assert len(self._sent_keys()) == 3

    def test_an_unnamed_event_is_held_two_ticks_then_sent_once(self):
        unnamed = [_ev("card", "30", "p5", "", "t1")]
        self._tick(unnamed)
        self._tick(unnamed)
        assert self.ctx.sent == []
        self._tick(unnamed)
        self._tick(unnamed)
        assert len(self.ctx.sent) == 1

    def test_two_unnamed_subs_in_one_minute_each_alert_once(self):
        unnamed = [_ev("sub", "65", "", "", "t1"), _ev("sub", "65", "", "", "t2")]
        for _ in range(3):
            self._tick(unnamed)
        self._tick([_ev("sub", "65", "p1", "A", "t1"), _ev("sub", "65", "p2", "B", "t2")])
        assert len(self._sent_keys()) == 2

    def test_yellow_then_second_yellow_in_one_minute_both_alert(self):
        self._tick([_ev("card", "51", "p9", "Pedro Porro", "t1")])
        self._tick(
            [
                _ev("card", "51", "p9", "Pedro Porro", "t1"),
                _ev("card", "51", "p9", "Pedro Porro", "t2", card="SecondYellow"),
            ]
        )
        assert len(self.ctx.sent) == 2

    def test_a_brace_in_one_minute_both_alert(self):
        self._tick([_ev("goal", "79", "p7", "Noah Okafor", "t1")])
        self._tick(
            [
                _ev("goal", "79", "p7", "Noah Okafor", "t1"),
                _ev("goal", "79", "p7", "Noah Okafor", "t2"),
            ]
        )
        assert len(self.ctx.sent) == 2

    def test_a_named_card_re_stamped_without_a_name_is_not_resent(self):
        self._tick([_ev("card", "51", "p9", "Pedro Porro", "t1")])
        for _ in range(3):
            self._tick([_ev("card", "51", "p9", "", "t2")])
        assert len(self.ctx.sent) == 1

    def test_a_named_sub_beside_an_unnamed_one_already_sent_is_not_swallowed(self):
        a = _ev("sub", "65", "", "", "tA")
        for _ in range(3):
            self._tick([a])
        self._tick([a, _ev("sub", "65", "p2", "B", "tB")])
        self._tick([_ev("sub", "65", "p1", "A", "tA"), _ev("sub", "65", "p2", "B", "tB")])
        assert self._sent_keys() == ["sub:tot:tA:", "sub:tot:tB:p2"]

    def _score(self, leeds, spurs):
        self.envelope = {
            "homeTeam": {"name": "Leeds United", "score": leeds},
            "awayTeam": {"name": "Tottenham Hotspur", "score": spurs},
        }

    def _labels(self):
        return [label for _u, _m, label in self.ctx.sent]

    def test_a_goal_gone_from_the_feed_with_the_score_down_sends_one_correction(self):
        goal = _ev("goal", "79", "p7", "Noah Okafor", "t1")
        card = _ev("card", "51", "p9", "Pedro Porro", "t2")
        self._score(0, 1)
        self._tick([card, goal])
        self._score(0, 0)
        for _ in range(4):
            self._tick([card])
        assert self._labels() == ["live", "live", "goal_cancelled"]

    def test_an_empty_feed_never_sends_a_correction(self):
        self._score(0, 1)
        self._tick([_ev("goal", "79", "p7", "Noah Okafor", "t1")])
        self._score(0, 0)
        for _ in range(4):
            self._tick([])
        assert self._labels() == ["live"]

    def test_a_missing_goal_row_still_in_the_score_sends_no_correction(self):
        goal = _ev("goal", "79", "p7", "Noah Okafor", "t1")
        card = _ev("card", "51", "p9", "Pedro Porro", "t2")
        self._score(0, 1)
        self._tick([card, goal])
        for _ in range(4):
            self._tick([card])
        assert self._labels() == ["live", "live"]

    @pytest.mark.parametrize("kind", ["sub", "card", "goal"])
    def test_an_event_moved_to_another_minute_is_sent_once(self, kind):
        self._score(0, 1)
        self._tick([_ev(kind, "76", "p7", "Noah Okafor", "t1")])
        for _ in range(4):
            self._tick([_ev(kind, "77", "p7", "Noah Okafor", "t2")])
        assert self._labels() == ["live"]

    def test_a_second_goal_beside_a_moved_first_one_still_alerts(self):
        self._score(0, 2)
        self._tick([_ev("goal", "76", "p7", "Noah Okafor", "t1")])
        self._tick(
            [
                _ev("goal", "77", "p7", "Noah Okafor", "t2"),
                _ev("goal", "79", "p7", "Noah Okafor", "t3"),
            ]
        )
        assert self._sent_keys() == ["goal:tot:t1:p7", "goal:tot:t3:p7"]

    def test_a_brace_alerts_even_if_the_first_row_blinks_out(self):
        first = _ev("goal", "76", "p7", "Noah Okafor", "t1")
        second = _ev("goal", "79", "p7", "Noah Okafor", "t2")
        for feed in ([first], [second], [first, second], [first, second]):
            self._tick(feed)
        assert self._sent_keys() == ["goal:tot:t1:p7", "goal:tot:t2:p7"]

    def test_a_goal_restored_after_its_correction_alerts_again(self):
        goal = _ev("goal", "79", "p7", "Noah Okafor", "t1")
        card = _ev("card", "51", "p9", "Pedro Porro", "t2")
        for spurs, feed in ((1, [card, goal]), (0, [card]), (0, [card]), (1, [card, goal])):
            self._score(0, spurs)
            self._tick(feed)
        self._tick([card, goal])
        assert self._labels() == ["live", "live", "goal_cancelled", "live"]

    def test_a_goal_row_back_after_another_goal_is_not_resent(self):
        first = _ev("goal", "60", "p7", "Noah Okafor", "t1")
        other = _ev("goal", "79", "p8", "Dan James", "t2")
        self._score(0, 1)
        self._tick([first])
        self._score(0, 2)
        for feed in ([other], [other], [other], [first, other], [first, other]):
            self._tick(feed)
        assert self._labels() == ["live", "live"]

    def test_an_extra_time_goal_alerts_after_a_full_time_whistle_in_a_cup(self):
        self._score(1, 1)
        self.envelope |= {"competition": "FA Cup", "period": "FullTime"}
        self.envelope["resultType"] = "NormalResult"
        for _ in range(8):
            self._tick([])
        self._tick([_ev("goal", "100", "p7", "Noah Okafor", "t1", period="ExtraFirstHalf")])
        assert self._labels() == ["live"]

    def test_a_later_second_yellow_still_alerts(self):
        first = _ev("card", "51", "p9", "Pedro Porro", "t1")
        self._tick([first])
        self._tick([first, _ev("card", "80", "p9", "Pedro Porro", "t2", card="SecondYellow")])
        assert len(self.ctx.sent) == 2

    def test_a_new_goal_listed_before_the_sent_one_still_alerts(self):
        self._tick([_ev("goal", "79", "p7", "Noah Okafor", "t1")])
        self._tick(
            [
                _ev("goal", "79", "p7", "Noah Okafor", "t2"),
                _ev("goal", "79", "p7", "Noah Okafor", "t1"),
            ]
        )
        assert len(self.ctx.sent) == 2
