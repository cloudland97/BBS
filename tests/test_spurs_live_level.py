"""Spurs in-play level: a 'key' subscriber gets no yellow card or substitution DM."""

import asyncio
from datetime import datetime

import pytest

from config import KST
from tests.fakes import LoopCtx

_LABELS = {"goal": "goal_alert", "card": "yellow_card"}


def _ev(kind, minute, pid, stamp):
    slot = f"{kind}:tot:SecondHalf:{minute}"
    return {
        "key": f"{kind}:tot:{stamp}:{pid}",
        "slot": f"{slot}:Yellow" if kind == "card" else slot,
        "pid": pid,
        "kind": kind,
        "side": "tot",
        "minute": minute,
        "period": "SecondHalf",
        "player": "Name " + pid,
        "assist": "",
        "detail": "Goal" if kind == "goal" else "",
    }


@pytest.fixture
def live(monkeypatch):
    import loops.sports as sports
    import utils.failure_alert as failure_alert
    from utils.db_storage import add_subscriber, set_spurs_live_level

    add_subscriber(1, "all")
    add_subscriber(2, "spurs")
    set_spurs_live_level(2, "key")

    state = {"feed": []}

    async def _ics(_url):
        return b""

    async def _events(_kickoff):
        return list(state["feed"])

    async def _envelope(_kickoff):
        return None

    match = {
        "uid": "m1",
        "start_kst": datetime(2026, 12, 15, 22, 0, tzinfo=KST),
        "summary": "Spurs v X",
    }
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "parse_events", lambda _b: [])
    monkeypatch.setattr(sports, "find_live_match", lambda _e: match)
    monkeypatch.setattr(sports, "fetch_pulselive_events", _events)
    monkeypatch.setattr(sports, "fetch_pulselive_envelope", _envelope)
    monkeypatch.setattr(sports, "_format_live_event", lambda e, _s: (e["key"], _LABELS[e["kind"]]))
    monkeypatch.setattr(sports, "_format_sub_group", lambda g: (g[0]["key"], "sub_alert"))
    monkeypatch.setattr(failure_alert, "record_success", lambda _s: None)
    monkeypatch.setattr(sports, "_live", sports._LiveState())
    sports._live.held_ticks = {}
    ctx = LoopCtx()
    monkeypatch.setattr(sports, "_ctx", ctx)

    def tick(feed):
        state["feed"] = feed
        asyncio.run(sports.live_score_loop())

    tick([])
    return tick, ctx


def test_key_level_skips_cards_and_subs_but_gets_goals(live):
    tick, ctx = live
    tick([_ev("card", "51", "p9", "t1")])
    tick([_ev("card", "51", "p9", "t1"), _ev("sub", "60", "p3", "t2")])
    tick(
        [
            _ev("card", "51", "p9", "t1"),
            _ev("sub", "60", "p3", "t2"),
            _ev("goal", "79", "p7", "t3"),
        ]
    )
    assert [(sorted(u), label) for u, _m, label in ctx.sent] == [
        ([1], "yellow_card"),
        ([1], "sub_alert"),
        ([1, 2], "goal_alert"),
    ]
