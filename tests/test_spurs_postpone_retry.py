"""A postponement DM that reached 0 users is retried on the next tick, then sent once."""

import asyncio
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


class _ZeroFirstCtx(LoopCtx):
    def __init__(self):
        super().__init__(with_presence=True)
        self.attempts = 0

    async def send_dms(self, uids, msg, label, source=None):
        self.attempts += 1
        if self.attempts == 1:
            return 0
        return await super().send_dms(uids, msg, label, source=source)


def test_zero_delivery_postponement_is_retried_next_tick(monkeypatch):
    import loops.sports as sports

    old = datetime.now(KST) + timedelta(days=30)
    feed = {"start": old}

    async def _ics(url):
        return b"spurs" if url == sports.SPURS_ICS_URL else b""

    def _parse(raw):
        if raw != b"spurs":
            return []
        return [{"uid": "m1", "start_kst": feed["start"], "summary": "Spurs v Foes"}]

    ctx = _ZeroFirstCtx()
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "parse_events", _parse)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    monkeypatch.setattr(sports, "get_kor_nt_subscribers", lambda: [])
    monkeypatch.setattr(sports, "_ctx", ctx)
    monkeypatch.setattr(sports, "_ics_snapshot", None)
    monkeypatch.setattr(sports, "_missing_uid_ticks", {})
    monkeypatch.setattr(sports, "_postpone_seen", {})

    asyncio.run(sports.notify_loop())
    feed["start"] = old + timedelta(days=1)
    for _ in range(4):
        asyncio.run(sports.notify_loop())

    assert ctx.attempts == 2
    assert [label for _u, _m, label in ctx.sent] == ["match_postponed"]


def test_postponements_in_one_tick_share_one_dm(monkeypatch):
    import loops.sports as sports
    from utils.cards import Card

    old = datetime.now(KST) + timedelta(days=30)
    feed = {"shift": timedelta(0)}

    async def _ics(url):
        return b"spurs" if url == sports.SPURS_ICS_URL else b""

    def _parse(raw):
        if raw != b"spurs":
            return []
        s = feed["shift"]
        return [
            {"uid": "m1", "start_kst": old + s, "summary": "Spurs v Foes"},
            {"uid": "m2", "start_kst": old + timedelta(days=7) + s, "summary": "Spurs v Rivals"},
        ]

    ctx = LoopCtx(with_presence=True)
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "parse_events", _parse)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    monkeypatch.setattr(sports, "get_kor_nt_subscribers", lambda: [])
    monkeypatch.setattr(sports, "_ctx", ctx)
    monkeypatch.setattr(sports, "_ics_snapshot", None)
    monkeypatch.setattr(sports, "_missing_uid_ticks", {})
    monkeypatch.setattr(sports, "_postpone_seen", {})

    asyncio.run(sports.notify_loop())
    feed["shift"] = timedelta(days=1)
    for _ in range(4):
        asyncio.run(sports.notify_loop())

    postponed = [m for _u, m, label in ctx.sent if label == "match_postponed"]
    assert len(postponed) == 1
    card = postponed[0]
    assert isinstance(card, Card)
    text = "\n".join(card.sections)
    assert "Spurs v Foes" in text and "Spurs v Rivals" in text
