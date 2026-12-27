import asyncio
from datetime import datetime

import pytest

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

        async def _no_kor():
            raise RuntimeError("espn down")

        async def _events(_kickoff):
            return list(self.feed)

        async def _envelope(_kickoff):
            return self.envelope

        live = {
            "uid": "m1",
            "start_kst": datetime(2026, 11, 7, 22, 0, tzinfo=KST),
            "summary": "Leeds v Spurs",
        }
        monkeypatch.setattr(sports, "_kor_live_tick", _no_kor)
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

    def test_an_extra_time_goal_alerts_after_a_full_time_whistle_in_a_cup(self):
        self._score(1, 1)
        self.envelope |= {"competition": "FA Cup", "period": "FullTime"}
        self.envelope["resultType"] = "NormalResult"
        for _ in range(8):
            self._tick([])
        self._tick([_ev("goal", "100", "p7", "Noah Okafor", "t1", period="ExtraFirstHalf")])
        assert self._labels() == ["live"]

    def test_key_level_skips_cards_and_subs_but_gets_goals(self, monkeypatch):
        from utils.db_storage import (
            add_subscriber,
            get_subscribers_for_source,
            set_spurs_live_level,
        )

        add_subscriber(1, "all")
        add_subscriber(2, "spurs")
        set_spurs_live_level(2, "key")
        labels = {"goal": "goal_alert", "card": "yellow_card"}
        monkeypatch.setattr(self.sports, "get_subscribers_for_source", get_subscribers_for_source)
        monkeypatch.setattr(
            self.sports, "_format_live_event", lambda e, _s: (e["key"], labels[e["kind"]])
        )
        monkeypatch.setattr(self.sports, "_format_sub_group", lambda g: (g[0]["key"], "sub_alert"))
        feed = []
        for kind, minute, pid in (("card", "51", "p9"), ("sub", "60", "p3"), ("goal", "79", "p7")):
            feed.append(_ev(kind, minute, pid, "Name " + pid, "t" + pid))
            self._tick(feed)
        assert [(sorted(u), label) for u, _m, label in self.ctx.sent] == [
            ([1], "yellow_card"),
            ([1], "sub_alert"),
            ([1, 2], "goal_alert"),
        ]

    def test_a_new_goal_listed_before_the_sent_one_still_alerts(self):
        self._tick([_ev("goal", "79", "p7", "Noah Okafor", "t1")])
        self._tick(
            [
                _ev("goal", "79", "p7", "Noah Okafor", "t2"),
                _ev("goal", "79", "p7", "Noah Okafor", "t1"),
            ]
        )
        assert len(self.ctx.sent) == 2
