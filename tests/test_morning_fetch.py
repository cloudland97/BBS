import asyncio

import utils.morning_fetch as mfx
from tests.fakes import HttpSession

_OM_PAYLOAD = {
    "daily": {
        "temperature_2m_max": [28.0],
        "temperature_2m_min": [19.0],
        "precipitation_probability_max": [30],
        "weather_code": [3],
    }
}


class TestOpenMeteoStaleBound:
    def _fetch(self, session):
        async def _run():
            return await mfx.fetch_openmeteo(35.0, 139.0, "Asia/Tokyo", session)

        return asyncio.run(_run())

    def test_day_old_stale_result_is_not_served_as_today(self):
        self._fetch(HttpSession(_OM_PAYLOAD))
        result, stored_at = mfx._openmeteo_stale[(35.0, 139.0)]
        mfx._openmeteo_stale[(35.0, 139.0)] = (
            result,
            stored_at - mfx._OPENMETEO_STALE_MAX_AGE - 1,
        )
        assert self._fetch(HttpSession(RuntimeError("down"))) is None
