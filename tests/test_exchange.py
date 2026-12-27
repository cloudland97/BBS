import asyncio
from datetime import datetime
from unittest.mock import patch

import utils.cache as cache
import utils.exchange as ex
from tests.fakes import HttpSession

_GOOD_BODY = (
    "?USD=1340.50&updown1=0&diff1=3.0&JPY=871.20&updown2=1&diff2=-9.9"
    "&EUR=1452.00&updown3=1&diff3=-2.1&CNH=184.70&updown9=0&diff9=0.3"
    "&padding=" + "x" * 100
)
_STUB_BODY = "?test0=test&updown=0&loading=ok&"
_PARTIAL_BODY = (
    "?USD=1355.20&updown1=1&diff1=-4.3&CNH=201.90&updown9=1&diff9=-0.3&padding=" + "x" * 100
)


def _Session(by_date):
    return HttpSession(lambda _url, params, **_kw: by_date.get(params["tr_date"], _STUB_BODY))


def _requested(session):
    return [kwargs["params"]["tr_date"] for _url, kwargs in session.calls]


def _fetch(session, now):
    with patch.object(ex, "datetime") as mock_dt, patch.object(ex, "get_session", lambda: session):
        mock_dt.now.return_value = now
        return asyncio.run(ex.fetch_exrate())


def test_each_currency_keeps_its_own_rate_diff_and_updown():
    result = _fetch(_Session({"2026-09-07": _GOOD_BODY}), datetime(2026, 9, 7, 9, 0))
    assert result["rates"] == {"USD": 1340.50, "JPY": 871.20, "EUR": 1452.00, "CNH": 184.70}
    assert result["diffs"] == {"USD": 3.0, "JPY": -9.9, "EUR": -2.1, "CNH": 0.3}
    assert result["updowns"] == {"USD": "0", "JPY": "1", "EUR": "1", "CNH": "0"}


def test_cache_from_yesterday_is_not_served_today():
    session = _Session({"2026-09-06": _GOOD_BODY, "2026-09-07": _GOOD_BODY})
    assert _fetch(session, datetime(2026, 9, 6, 23, 0))["date"] == "2026-09-06"
    assert _fetch(session, datetime(2026, 9, 7, 9, 0))["date"] == "2026-09-07"
    assert _requested(session) == ["2026-09-06", "2026-09-07"]


def test_a_partial_today_falls_back_to_the_last_complete_day():
    session = _Session({"2026-09-07": _PARTIAL_BODY, "2026-09-04": _GOOD_BODY})
    result = _fetch(session, datetime(2026, 9, 7, 0, 10))
    assert result["date"] == "2026-09-04"
    assert set(result["rates"]) == {"USD", "JPY", "EUR", "CNH"}


def test_a_fallback_day_is_re_fetched_once_today_fills_in():
    now = datetime(2026, 9, 7, 0, 10)
    days = {"2026-09-07": _PARTIAL_BODY, "2026-09-06": _GOOD_BODY}
    session = _Session(days)
    assert _fetch(session, now)["date"] == _fetch(session, now)["date"] == "2026-09-06"
    assert _requested(session) == ["2026-09-07", "2026-09-06"]
    days["2026-09-07"] = _GOOD_BODY
    expired_at = cache.time.monotonic() + ex._FALLBACK_TTL_SEC + 1
    with patch.object(cache.time, "monotonic", return_value=expired_at):
        later = _fetch(session, now)
    assert later["date"] == "2026-09-07"
    assert set(later["rates"]) == {"USD", "JPY", "EUR", "CNH"}
