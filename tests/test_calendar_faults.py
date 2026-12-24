import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import utils.ics as ics
from config import KST
from tests.fakes import LoopCtx


def _calendar(summary, start):
    stamp = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1\r\n"
        f"DTSTART:{stamp}\r\nSUMMARY:{summary}\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    ).encode()


_BROKEN = [b"<html>Service unavailable</html>", b"", b"BEGIN:VCALENDAR\r\nEND:VCALENDAR\r\n"]


@pytest.mark.parametrize("broken", _BROKEN)
def test_a_broken_200_serves_the_last_good_calendar(monkeypatch, broken):
    good = _calendar("Spurs - Foes", datetime.now(KST) + timedelta(days=1))
    bodies = [good, broken]

    async def _fetch(_url, session=None):
        return bodies.pop(0)

    monkeypatch.setattr(ics, "fetch_ics_bytes", _fetch)
    monkeypatch.setattr(ics, "_ics_last_good", {})
    monkeypatch.setattr("utils.failure_alert.record_failure", lambda *_a, **_kw: None)
    monkeypatch.setattr("utils.failure_alert.record_success", lambda *_a, **_kw: None)
    url = "https://calendar.test/spurs.ics"
    assert asyncio.run(ics._fetch_ics_uncached(url)) == good
    assert asyncio.run(ics._fetch_ics_uncached(url)) == good


def test_an_unreadable_spurs_calendar_does_not_stop_the_f1_reminder(monkeypatch):
    import loops.sports as sports

    f1 = _calendar("X GP - Race", datetime.now(KST) + timedelta(minutes=29))

    async def _ics(url):
        return f1 if url == sports.F1_ICS_URL else _BROKEN[0]

    monkeypatch.setattr(sports, "F1_ICS_URL", "https://calendar.test/f1.ics")
    monkeypatch.setattr(sports, "F1_SKIP_GPS", set())
    monkeypatch.setattr(sports, "fetch_ics_bytes_cached", _ics)
    monkeypatch.setattr(sports, "get_subscribers_for_source", lambda _s: [1])
    ctx = LoopCtx(with_presence=True)
    monkeypatch.setattr(sports, "_ctx", ctx)
    asyncio.run(sports.notify_loop())
    assert [label for _u, _m, label in ctx.sent] == ["m-30"]


def test_the_live_window_covers_extra_time_but_the_lineup_window_does_not():
    match = {"uid": "m1", "start_kst": datetime.now(KST) - timedelta(minutes=172), "summary": "x"}
    assert ics.find_live_match([match]) is match
    assert ics.find_lineup_window_match([match]) is None
