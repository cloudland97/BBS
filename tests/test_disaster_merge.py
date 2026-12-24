import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import loops.context as context
import loops.disaster as disaster
from tests.fakes import LoopCtx
from utils.disaster_fetch import _event, _parse_jma_quake, _parse_jma_tsunami, same_quake

_T0 = datetime(2026, 11, 8, 1, 4, tzinfo=timezone.utc)


def _q(minutes: int, lat: float, lon: float) -> dict:
    return {"ts": _T0 + timedelta(minutes=minutes), "lat": lat, "lon": lon}


def test_same_quake_merges_only_within_two_hours_and_300_km():
    base = _q(0, 34.9, 137.7)
    assert same_quake(base, _q(45, 35.1, 137.9))
    assert not same_quake(base, _q(180, 34.9, 137.7))
    assert not same_quake(base, _q(10, 38.5, 137.7))


# Trimmed rows of the JMA lists as published on 2024-01-01 (Noto) and 2023-12-04 (Philippines).
def _row(ctt, eid, at, anm, cod, mag, **kw):
    return {
        "ctt": ctt, "eid": eid, "ift": "発表", "at": at, "en_anm": anm, "cod": cod, "mag": mag, **kw,
    }  # fmt: skip


_NOTO = "Noto, Ishikawa Prefecture"
_FORESHOCK = _row(
    "20240101161004", "20240101160608", "2024-01-01T16:06:00+09:00",
    _NOTO, "+37.5+137.3-10000/", "5.7", maxi="5+",
)  # fmt: skip
_MAIN_SHOCK = _row(
    "20240101161648", "20240101161010", "2024-01-01T16:10:00+09:00",
    _NOTO, "+37.5+137.2+0/", "7.4", maxi="7",
)  # fmt: skip
_AFTERSHOCK = _row(
    "20240101162306", "20240101161845", "2024-01-01T16:18:00+09:00",
    _NOTO, "+37.2+136.9-10000/", "6.1", maxi="5+",
)  # fmt: skip
_WARNING = _row(
    "20240101161254", "20240101161010", "2024-01-01T16:10:00+09:00",
    _NOTO, "+37.5+137.2+0/", "7.4",
    kind=[{"code": "340", "kind": "津波警報"}, {"code": "111", "kind": "津波注意報"}],
)  # fmt: skip
_MAJOR_WARNING = _row(
    "20240101162232", "20240101161010", "2024-01-01T16:10:00+09:00",
    _NOTO, "+37.5+137.2+0/", "7.6",
    kind=[{"code": "390", "kind": "大津波警報：発表"}, {"code": "340", "kind": "津波警報"}],
)  # fmt: skip
_MERGED = _row(
    "20231203200827", "20231202234048-20231203194005",
    "2023-12-02T23:37:00+09:00_2023-12-03T19:36:00+09:00",
    "Adjacent Philippines_Adjacent Philippines", "+08.6+126.4/_+08.3+126.9/", "7.7_7.0",
    kind=[{"code": "100", "kind": "津波警報"}],
)  # fmt: skip


@pytest.fixture
def poll(monkeypatch):
    ctx = LoopCtx()
    monkeypatch.setattr(disaster, "_ctx", ctx)
    monkeypatch.setattr(disaster, "get_bongnews_subscribers", lambda: [1])

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2024, 1, 1, 7, 30, tzinfo=timezone.utc)

    monkeypatch.setattr(disaster, "datetime", _Frozen)
    for source in ("jma", "jmatsu", "usgs"):
        disaster.mark_notification_sent("disaster", f"seeded:{source}")

    def _poll(quakes=(), tsunamis=(), usgs=()) -> list[str]:
        async def _jma():
            return _parse_jma_quake([list(quakes)])

        async def _jmatsu():
            return _parse_jma_tsunami([list(tsunamis)])

        async def _usgs():
            return list(usgs)

        fetchers = (("jma", _jma), ("jmatsu", _jmatsu), ("usgs", _usgs))
        monkeypatch.setattr(disaster, "FETCHERS", fetchers)
        ctx.sent.clear()
        asyncio.run(disaster.disaster_loop())
        return [label for _uids, _card, label in ctx.sent]

    _poll.ctx = ctx
    return _poll


def _usgs(eid, minute, mag, level) -> dict:
    return _event(
        key=f"usgs:{eid}", red_key=f"usgs:{eid}:red" if level == "red" else None, source="usgs",
        hazard="EQ", level=level, ts=datetime(2024, 1, 1, 7, minute, 9, tzinfo=timezone.utc),
        place="Japan", mag=mag, lat=37.5, lon=137.2, url="u",
    )  # fmt: skip


def test_upgrade_to_major_tsunami_warning_is_sent_once(poll):
    assert poll(tsunamis=[_WARNING]) == ["disaster jmatsu:20240101161010"]
    both = [_MAJOR_WARNING, _WARNING]
    assert poll(tsunamis=both) == ["disaster jmatsu:20240101161010:major"]
    assert poll(tsunamis=both) == []


def test_main_shock_after_a_sent_foreshock_is_sent_and_a_weaker_aftershock_is_not(poll):
    assert poll([_FORESHOCK]) == ["disaster jma:20240101160608"]
    assert poll([_MAIN_SHOCK, _FORESHOCK]) == ["disaster jma:20240101161010"]
    listed = [_AFTERSHOCK, _MAIN_SHOCK, _FORESHOCK]
    assert poll(listed) == []
    # Each within 2 h of the one before, the last 4 h after the main shock.
    for hhmm, eid, cod, mag in (
        ("17:22", "20240101172214", "+37.5+137.1-10000/", "4.8"),
        ("18:40", "20240101184002", "+37.1+136.6-10000/", "4.7"),
        ("20:35", "20240101203533", "+37.2+136.7-10000/", "4.6"),
    ):
        at = f"2024-01-01T{hhmm}:00+09:00"
        listed.insert(0, _row(eid, eid, at, _NOTO, cod, mag, maxi="5-"))
        assert poll(listed) == []


def test_another_source_is_muted_for_the_same_quake_but_not_for_a_stronger_one(poll):
    assert poll(usgs=[_usgs("a", 6, 6.0, "orange")]) == ["disaster usgs:a"]
    assert poll([_FORESHOCK]) == []
    assert poll([_MAIN_SHOCK, _FORESHOCK]) == ["disaster jma:20240101161010"]
    assert poll(usgs=[_usgs("b", 10, 7.5, "red")]) == []


def test_usgs_reissue_as_red_is_sent_once(poll):
    assert poll(usgs=[_usgs("a", 10, 7.0, "orange")]) == ["disaster usgs:a"]
    assert poll(usgs=[_usgs("b", 10, 7.4, "red")]) == ["disaster usgs:b"]
    assert poll(usgs=[_usgs("b", 10, 7.4, "red"), _usgs("c", 10, 7.5, "red")]) == []


def test_undelivered_alert_outlives_a_long_outage(poll, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(context, "_monotonic", lambda: clock[0])
    deliver = poll.ctx.send_dms

    async def _down(*a, **kw):
        return 0

    poll.ctx.send_dms = _down
    for clock[0] in (0.0, 1800.0, 3600.0):
        poll([_MAIN_SHOCK])
    poll.ctx.send_dms = deliver
    assert poll([_MAIN_SHOCK]) == ["disaster jma:20240101161010"]


def test_a_weak_quake_joining_a_warning_in_force_keeps_its_key():
    joined = _row(
        "20240101170300", "20240101161010-20240101170000",
        "2024-01-01T16:10:00+09:00_2024-01-01T17:00:00+09:00",
        f"{_NOTO}_{_NOTO}", "", "7.4_6.1", kind=[{"code": "340", "kind": "津波警報"}],
    )  # fmt: skip
    (event,) = _parse_jma_tsunami([[joined, _WARNING]])
    assert (event["key"], event["mag"]) == ("jmatsu:20240101161010", 7.4)


def test_a_merged_or_broken_tsunami_row_does_not_drop_the_other_events():
    broken = dict(_WARNING, eid="20240101999999", at="?")
    events = _parse_jma_tsunami([[broken, _WARNING, _MERGED]])
    assert {(e["key"], e["ts"].isoformat(), e["mag"]) for e in events} == {
        ("jmatsu:20240101161010", "2024-01-01T07:10:00+00:00", 7.4),
        ("jmatsu:20231203194005", "2023-12-03T10:36:00+00:00", 7.0),
    }
