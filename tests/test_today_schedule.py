"""Guard: the morning tick sends each subscriber's schedule exactly once, inside the briefing or alone."""

import asyncio
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx
from utils.cards import Card


def _frozen_datetime(moment):
    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return _Frozen


def test_each_user_gets_one_dm_and_the_schedule_at_most_once(monkeypatch):
    import loops.content as content
    from utils import today_schedule

    # 1: morning + event, 2: morning only, 3: event only, 4: subscribed, no event.
    async def _briefing(cities, intl):
        return (None, [], [{"name": "x", "aq": 1, "wx": None}], [])

    async def _events(feeds):
        kickoff = datetime(2026, 12, 20, 4, 0, tzinfo=KST)
        return {"spurs": [{"uid": "m1", "summary": "Tottenham - Arsenal", "start_kst": kickoff}]}

    monkeypatch.setattr(
        content,
        "get_all_morning_subscribers",
        lambda: {"1": {"cities": ["Seoul"], "intl": []}, "2": {"cities": ["Seoul"], "intl": []}},
    )
    monkeypatch.setattr(content, "fetch_morning_briefing", _briefing)
    monkeypatch.setattr(content, "format_morning_message", lambda *a, **kw: Card(0, "briefing"))
    monkeypatch.setattr(
        today_schedule,
        "get_subscribers_for_source",
        lambda source: {"spurs": [1, 3], "f1": [4]}.get(source, []),
    )
    monkeypatch.setattr(today_schedule, "get_kor_nt_subscribers", lambda: [])
    monkeypatch.setattr(today_schedule, "_fetch_events", _events)
    ctx = LoopCtx()
    monkeypatch.setattr(content, "_ctx", ctx)

    def _tick(moment, armed=False):
        monkeypatch.setattr(content, "datetime", _frozen_datetime(moment))
        monkeypatch.setattr(content, "_morning_catchup_armed", armed)
        asyncio.run(content.morning_loop())

    _tick(datetime(2026, 12, 19, 8, 30, 10, tzinfo=KST))
    _tick(datetime(2026, 12, 19, 8, 31, 0, tzinfo=KST))
    # A restart later that morning: the catch-up pass must not resend anything.
    _tick(datetime(2026, 12, 19, 9, 20, 0, tzinfo=KST), armed=True)

    title = today_schedule._t("today_sched_title")
    dms = {uid: 0 for uid in (1, 2, 3, 4)}
    with_schedule = dict(dms)
    for uids, msg, _label in ctx.sent:
        has_schedule = title in msg.title or any(title in s for s in msg.sections)
        for uid in uids:
            dms[uid] += 1
            with_schedule[uid] += has_schedule
    assert dms == {1: 1, 2: 1, 3: 1, 4: 0}
    assert with_schedule == {1: 1, 2: 0, 3: 1, 4: 0}
