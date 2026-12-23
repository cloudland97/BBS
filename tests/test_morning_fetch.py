"""Tests for utils/morning_fetch.py stale bounds — audit F-17."""

import asyncio

import utils.morning_fetch as mfx
from tests.fakes import JsonSession


def _Session(payload=None, raise_exc=None):
    return JsonSession(payload, raise_exc=raise_exc)


# ── F-17: open-meteo stale results expire ───────────────────────────────────


_OM_PAYLOAD = {
    "daily": {
        "temperature_2m_max": [28.0],
        "temperature_2m_min": [19.0],
        "precipitation_probability_max": [30],
        "weather_code": [3],
    }
}


class TestOpenMeteoStaleBound:
    def setup_method(self):
        mfx._openmeteo_stale.clear()

    def teardown_method(self):
        mfx._openmeteo_stale.clear()

    def _fetch(self, session):
        async def _run():
            return await mfx.fetch_openmeteo(35.0, 139.0, "Asia/Tokyo", session)

        return asyncio.run(_run())

    def test_day_old_stale_result_is_not_served_as_today(self):
        self._fetch(_Session(_OM_PAYLOAD))
        result, stored_at = mfx._openmeteo_stale[(35.0, 139.0)]
        mfx._openmeteo_stale[(35.0, 139.0)] = (
            result,
            stored_at - mfx._OPENMETEO_STALE_MAX_AGE - 1,
        )
        assert self._fetch(_Session(raise_exc=RuntimeError("down"))) is None
