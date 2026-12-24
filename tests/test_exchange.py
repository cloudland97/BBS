import asyncio  # noqa: E402
from datetime import datetime  # noqa: E402
from unittest.mock import patch  # noqa: E402

import utils.exchange as ex  # noqa: E402
from tests.fakes import TextSession  # noqa: E402

_GOOD_BODY = (
    "?USD=1340.50&updown1=0&diff1=3.0&JPY=871.20&updown2=1&diff2=-9.9"
    "&EUR=1452.00&updown3=1&diff3=-2.1&CNH=184.70&updown9=0&diff9=0.3"
    "&padding=" + "x" * 100
)
_STUB_BODY = "?test0=test&updown=0&loading=ok&"


def _Session(by_date=None, default=_STUB_BODY, raise_exc=None):
    return TextSession(by_date, default=default, raise_exc=raise_exc)


def _clear_cache():
    ex._exrate_cache.clear()
    ex._last_good = None


class TestSmbsValueMapping:
    def setup_method(self):
        _clear_cache()

    def teardown_method(self):
        _clear_cache()

    def _fetch(self, session):
        async def _run():
            with patch.object(ex, "get_session", lambda: session):
                return await ex.fetch_exrate()

        with patch.object(ex, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 9, 7, 9, 0)
            return asyncio.run(_run())

    def test_each_currency_keeps_its_own_rate_diff_and_updown(self):
        result = self._fetch(_Session({"2026-09-07": _GOOD_BODY}))
        assert result["rates"] == {"USD": 1340.50, "JPY": 871.20, "EUR": 1452.00, "CNH": 184.70}
        assert result["diffs"] == {"USD": 3.0, "JPY": -9.9, "EUR": -2.1, "CNH": 0.3}
        assert result["updowns"] == {"USD": "0", "JPY": "1", "EUR": "1", "CNH": "0"}


class TestFetchExrateCacheKey:
    def setup_method(self):
        _clear_cache()

    def teardown_method(self):
        _clear_cache()

    def test_cache_from_yesterday_is_not_served_today(self):
        session = _Session({"2026-09-06": _GOOD_BODY, "2026-09-07": _GOOD_BODY})

        async def _fetch():
            with patch.object(ex, "get_session", lambda: session):
                return await ex.fetch_exrate()

        with patch.object(ex, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 9, 6, 23, 0)
            yesterday = asyncio.run(_fetch())
            mock_dt.now.return_value = datetime(2026, 9, 7, 9, 0)
            today = asyncio.run(_fetch())

        assert yesterday["date"] == "2026-09-06"
        assert today["date"] == "2026-09-07"
        assert session.requested == ["2026-09-06", "2026-09-07"]


_PARTIAL_BODY = (
    "?USD=1355.20&updown1=1&diff1=-4.3&CNH=201.90&updown9=1&diff9=-0.3&padding=" + "x" * 100
)


class TestFetchExratePartialDay:
    def setup_method(self):
        _clear_cache()

    def teardown_method(self):
        _clear_cache()

    def _fetch(self, session):
        async def _go():
            with patch.object(ex, "get_session", lambda: session):
                return await ex.fetch_exrate()

        return asyncio.run(_go())

    def test_a_partial_today_falls_back_to_the_last_complete_day(self):
        session = _Session(
            {
                "2026-09-07": _PARTIAL_BODY,
                "2026-09-06": _STUB_BODY,
                "2026-09-05": _STUB_BODY,
                "2026-09-04": _GOOD_BODY,
            }
        )
        with patch.object(ex, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 9, 7, 0, 10)
            result = self._fetch(session)
        assert result["date"] == "2026-09-04"
        assert set(result["rates"]) == {"USD", "JPY", "EUR", "CNH"}

    def test_a_fallback_day_is_re_fetched_once_today_fills_in(self):
        session = _Session({"2026-09-07": _PARTIAL_BODY, "2026-09-06": _GOOD_BODY})
        with patch.object(ex, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 9, 7, 0, 10)
            first = self._fetch(session)
            again = self._fetch(session)
            assert again["date"] == first["date"] == "2026-09-06"
            assert session.requested == ["2026-09-07", "2026-09-06"]
            session.by_date["2026-09-07"] = _GOOD_BODY
            with patch.object(
                ex.time, "monotonic", return_value=ex.time.monotonic() + ex._FALLBACK_TTL_SEC + 1
            ):
                later = self._fetch(session)
        assert later["date"] == "2026-09-07"
        assert set(later["rates"]) == {"USD", "JPY", "EUR", "CNH"}

    def test_an_outage_costs_one_request_and_keeps_the_last_good_rates(self):
        session = _Session({"2026-12-01": _GOOD_BODY})
        with patch.object(ex, "datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 12, 1, 23, 50)
            self._fetch(session)
            session.raise_exc = TimeoutError()
            session.requested.clear()
            mock_dt.now.return_value = datetime(2026, 12, 2, 6, 0)
            result = self._fetch(session)
            self._fetch(session)
        assert session.requested == ["2026-12-02"]
        assert result["date"] == "2026-12-01"
        assert result["rates"]["USD"] == 1340.50
