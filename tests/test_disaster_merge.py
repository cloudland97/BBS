from datetime import datetime, timedelta, timezone

from utils.disaster_fetch import same_quake

_T0 = datetime(2026, 11, 8, 1, 4, tzinfo=timezone.utc)


def _q(minutes: int, lat: float, lon: float) -> dict:
    return {"ts": _T0 + timedelta(minutes=minutes), "lat": lat, "lon": lon}


def test_same_quake_merges_only_within_two_hours_and_300_km():
    base = _q(0, 34.9, 137.7)
    assert same_quake(base, _q(45, 35.1, 137.9))
    assert not same_quake(base, _q(180, 34.9, 137.7))
    assert not same_quake(base, _q(10, 38.5, 137.7))
