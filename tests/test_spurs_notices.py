import asyncio
from datetime import datetime, timedelta

from config import KST
from tests.fakes import LoopCtx


def _run(monkeypatch, ticks, ctx=None):
    import loops.sports as sports

    feed = {}
    ctx = ctx or LoopCtx()

    async def _ics(url):
        return b"spurs" if url == sports.SPURS_ICS_URL else b""

    def _parse(raw):
        if raw != b"spurs":
            return []
        return [{"uid": u, "start_kst": s, "summary": f"Spurs v {u}"} for u, s in feed["events"]]

    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "parse_events", _parse)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    monkeypatch.setattr(sports, "_ctx", ctx)
    monkeypatch.setattr(sports, "_ics_snapshot", None)
    monkeypatch.setattr(sports, "_missing_uid_ticks", {})
    monkeypatch.setattr(sports, "_postpone_seen", {})
    monkeypatch.setattr(sports, "_notice_retries", {})
    monkeypatch.setattr(sports, "_shrink_ticks", 0)
    monkeypatch.setattr(sports, "_shrink_uids", None)

    for events in ticks:
        feed["events"] = events
        asyncio.run(sports.notify_loop())
    return [label for _u, _m, label in ctx.sent]


def _fixtures(n=3):
    now = datetime.now(KST)
    return [(f"m{i}", now + timedelta(days=10 + i)) for i in range(n)]


def _a_day_later(events):
    return [(uid, start + timedelta(days=1)) for uid, start in events]


def test_one_tick_blip_sends_nothing(monkeypatch):
    full = _fixtures()
    assert _run(monkeypatch, [full, full[1:], full, full, full]) == []


def test_pruned_past_match_sends_nothing(monkeypatch):
    pruned = _fixtures()
    full = [*pruned, ("old", datetime.now(KST) - timedelta(days=1))]
    assert _run(monkeypatch, [full, pruned, pruned, pruned]) == []


def test_confirmed_cancellation_sends_once(monkeypatch):
    full = _fixtures()
    gone = full[1:]
    assert _run(monkeypatch, [full, gone, gone, gone, gone]) == ["match_cancelled"]


class _ZeroFirstCtx(LoopCtx):
    attempts = 0

    async def send_dms(self, uids, msg, label, source=None):
        self.attempts += 1
        if self.attempts == 1:
            return 0
        return await super().send_dms(uids, msg, label, source=source)


def test_zero_delivery_postponement_is_retried_next_tick(monkeypatch):
    ctx = _ZeroFirstCtx()
    old = _fixtures(1)
    new = _a_day_later(old)
    assert _run(monkeypatch, [old, new, new, new, new], ctx) == ["match_postponed"]
    assert ctx.attempts == 2


def test_postponements_in_one_tick_share_one_dm(monkeypatch):
    ctx = LoopCtx()
    old = _fixtures(2)
    new = _a_day_later(old)
    assert _run(monkeypatch, [old, new, new, new, new], ctx) == ["match_postponed"]
    text = "\n".join(ctx.sent[0][1].sections)
    assert "Spurs v m0" in text and "Spurs v m1" in text
