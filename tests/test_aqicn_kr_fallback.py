import asyncio

from utils import morning_fetch as mf


def test_aqi_inversion_matches_airkorea():
    # 2026-12-17 18:00 Songdo: AQICN pm25 63 / pm10 30, AirKorea 18 / 33 ug/m3.
    assert mf._aqi_to_conc(63, mf._PM25_BP) == 17.8
    assert mf._aqi_to_conc(30, mf._PM10_BP) == 32.4
    assert mf._aqi_to_conc(None, mf._PM25_BP) is None
    assert mf._aqi_to_conc(600, mf._PM25_BP) is None


def test_fetch_kr_air_converts_aqicn(monkeypatch):
    async def _aqicn(slug, session):
        assert slug == "@1689"
        return {"aqi": 63, "pm25": 63, "pm10": 30, "time": "2026-12-17 18:00"}

    monkeypatch.setattr(mf, "fetch_aqicn", _aqicn)
    mf._kr_air_cache.invalidate("종로구")
    got = asyncio.run(mf.fetch_kr_air("종로구", None))
    assert got == {"pm25": 17.8, "pm10": 32.4, "time": "2026-12-17 18:00"}
    mf._kr_air_cache.invalidate("종로구")
