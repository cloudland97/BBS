import asyncio
import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


RESTART = object()


def _run(monkeypatch, ticks):
    import loops.sports as sports

    feed = {"events": ticks[0]}

    async def _ics(url):
        return b"spurs" if url == sports.SPURS_ICS_URL else b""

    def _parse(raw):
        if raw != b"spurs":
            return []
        return [{"uid": u, "start_kst": s, "summary": f"Spurs v {u}"} for u, s in feed["events"]]

    ctx = LoopCtx(with_presence=True)
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "parse_events", _parse)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    monkeypatch.setattr(sports, "get_kor_nt_subscribers", lambda: [])
    monkeypatch.setattr(sports, "_ctx", ctx)
    monkeypatch.setattr(sports, "_ics_snapshot", None)
    monkeypatch.setattr(sports, "_missing_uid_ticks", {})
    monkeypatch.setattr(sports, "_postpone_seen", {})
    monkeypatch.setattr(sports, "_notice_retries", {})
    monkeypatch.setattr(sports, "_shrink_ticks", 0)
    monkeypatch.setattr(sports, "_shrink_uids", None)
    monkeypatch.setattr(sports, "_returned_seen", {})

    for events in ticks:
        if events is RESTART:
            sports._ics_snapshot = None
            sports._returned_seen.clear()
            continue
        feed["events"] = events
        asyncio.run(sports.notify_loop())
    return [label for _u, _m, label in ctx.sent]


def _fixtures(past_uid=None):
    now = datetime.now(KST)
    out = [(f"m{i}", now + timedelta(days=10 + i)) for i in range(3)]
    if past_uid:
        out.append((past_uid, now - timedelta(days=1)))
    return out


def test_one_tick_blip_sends_nothing(monkeypatch):
    full = _fixtures()
    assert _run(monkeypatch, [full, full[1:], full, full, full]) == []


def test_pruned_past_match_sends_nothing(monkeypatch):
    full = _fixtures(past_uid="old")
    pruned = [e for e in full if e[0] != "old"]
    assert _run(monkeypatch, [full, pruned, pruned, pruned]) == []


def test_confirmed_cancellation_sends_once(monkeypatch):
    full = _fixtures()
    gone = full[1:]
    assert _run(monkeypatch, [full, gone, gone, gone, gone]) == ["match_cancelled"]


def test_a_dropped_match_back_with_a_new_date_is_announced_once(monkeypatch):
    full = _fixtures()
    gone = full[1:]
    back = [("m0", full[0][1] + timedelta(days=50)), *gone]
    ticks = [full, gone, gone, gone, RESTART, gone, back, back, back, back]
    assert _run(monkeypatch, ticks) == ["match_cancelled", "match_postponed"]


def test_a_match_postponed_after_a_calendar_flap_announces_only_the_new_date(monkeypatch):
    full = _fixtures()
    gone = full[1:]
    back = [("m0", full[0][1] + timedelta(days=50)), *gone]
    flap = [gone] * 3 + [full] * 4
    ticks = [full, *flap, *flap, *[gone] * 3, *[back] * 4]
    assert _run(monkeypatch, ticks) == ["match_cancelled", "match_postponed", "match_postponed"]
