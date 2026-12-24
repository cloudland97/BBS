import asyncio
from datetime import datetime, timedelta, timezone

import pytest

import loops.disaster as disaster
from tests.fakes import LoopCtx
from utils.disaster_fetch import _parse_jma_quake, _parse_jma_tsunami, same_quake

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
    for source in ("jma", "jmatsu"):
        disaster.mark_notification_sent("disaster", f"seeded:{source}")

    def _poll(quakes=(), tsunamis=()) -> list[str]:
        async def _jma():
            return _parse_jma_quake([list(quakes)])

        async def _jmatsu():
            return _parse_jma_tsunami([list(tsunamis)])

        fetchers = (("jma", _jma), ("jmatsu", _jmatsu))
        monkeypatch.setattr(disaster, "FETCHERS", fetchers)
        ctx.sent.clear()
        asyncio.run(disaster.disaster_loop())
        return [label for _uids, _card, label in ctx.sent]

    return _poll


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
