"""Tests for utils/market_fetch.py — Yahoo change %, CoinGecko, and BIS REER.

The audit found the daily change % inverted for every Yahoo-sourced symbol:
meta.previousClose is null and meta.chartPreviousClose is two sessions old on a
range=2d window, so the printed move compared today against the wrong day.
"""

import asyncio
from unittest.mock import patch

from utils import market_fetch as mf, market_rates as mr
from tests.fakes import TextSession


# ── Fake aiohttp session ──────────────────────────────────────────────────────


class _FakeResponse:
    def __init__(self, payload, raise_exc=None):
        self._payload = payload
        self._raise_exc = raise_exc

    async def __aenter__(self):
        if self._raise_exc:
            raise self._raise_exc
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        return None

    async def json(self, content_type=None):
        return self._payload


class _FakeSession:
    def __init__(self, payload=None, raise_exc=None):
        self._payload = payload
        self._raise_exc = raise_exc
        self.urls = []

    def get(self, url=None, *a, **kw):
        self.urls.append(url)
        return _FakeResponse(self._payload, self._raise_exc)


def _chart(closes, price):
    return {
        "chart": {
            "result": [
                {
                    "meta": {
                        "regularMarketPrice": price,
                        "previousClose": None,
                        # Deliberately wrong on purpose: the window's *prior*
                        # close, which is what the old code used.
                        "chartPreviousClose": 999.0,
                    },
                    "indicators": {"quote": [{"close": closes}]},
                }
            ]
        }
    }


# ── _fetch_yf ─────────────────────────────────────────────────────────────────


class TestFetchYf:
    def test_change_pct_uses_close_series_not_chart_previous_close(self):
        """The ^IXIC case from the audit: chartPreviousClose flips the sign."""
        payload = _chart([26584.06, 26506.99], 26506.99)

        async def _run():
            return await mf._fetch_yf(_FakeSession(payload), "^IXIC")

        result = asyncio.run(_run())
        assert result["price"] == 26506.99
        assert round(result["change_pct"], 2) == -0.29

    def test_a_five_bar_week_still_compares_the_last_two_sessions(self):
        payload = _chart([90.0, 95.0, 100.0, 105.0, 110.0], 110.0)

        async def _run():
            return await mf._fetch_yf(_FakeSession(payload), "^IXIC")

        assert round(asyncio.run(_run())["change_pct"], 4) == round(5 / 105 * 100, 4)

    def test_monday_live_futures_bar_is_not_its_own_base(self):
        """2026-11-09 Mon 09:00 KST: the live CLZ26 bar was stamped Sun 19:04 ET (0.00% shown)."""
        fri, live = 1794027600, 1794182655
        result = {
            "meta": {"regularMarketTime": live, "gmtoffset": -18000, "instrumentType": "FUTURE"},
            "timestamp": [fri - 86400, fri, live],
            "indicators": {"quote": [{"close": [90.52, 90.83, 90.44]}]},
        }
        assert mf._yf_previous_close(result) == 90.83

    def test_new_session_without_a_bar_uses_the_settled_last_bar(self):
        """2026-11-26 09:00 KST: CL=F quote at 18:02 ET, no 11-26 bar yet (card showed N/A)."""
        result = {
            "meta": {
                "regularMarketTime": 1795647737,
                "regularMarketPrice": 84.06,
                "gmtoffset": -18000,
                "instrumentType": "FUTURE",
            },
            "timestamp": [1795410000, 1795496400, 1795582800],
            "indicators": {"quote": [{"close": [80.17, 82.05, 83.98]}]},
        }
        assert mf._yf_previous_close(result) == 83.98

    def test_live_quote_inside_the_last_bar_compares_with_the_bar_before(self):
        """2026-11-17 09:00 KST: the last bar's close was the live price (card showed 0.00%)."""
        result = {
            "meta": {
                "regularMarketTime": 1795647737,
                "regularMarketPrice": 84.06,
                "gmtoffset": -18000,
                "instrumentType": "FUTURE",
            },
            "timestamp": [1795410000, 1795496400, 1795582800],
            "indicators": {"quote": [{"close": [80.17, 82.05, 84.06000061035156]}]},
        }
        assert mf._yf_previous_close(result) == 82.05


# ── fetch_coin_data ───────────────────────────────────────────────────────────


class TestFetchCoinData:
    def setup_method(self):
        mf._coin_cache.clear()

    def teardown_method(self):
        mf._coin_cache.clear()

    def _payload(self, pct):
        first_id = next(iter(mf._COINGECKO_IDS.values()))
        return [
            {
                "id": first_id,
                "current_price": 100000.0,
                "price_change_percentage_24h": pct,
                "market_cap_rank": 1,
                "market_cap": 2e12,
            }
        ]

    def _first_symbol(self):
        return next(iter(mf._COINGECKO_IDS.keys()))

    def test_missing_24h_change_stays_none(self):
        async def _run():
            with patch.object(mf, "get_session", lambda: _FakeSession(self._payload(None))):
                return await mf.fetch_coin_data()

        result = asyncio.run(_run())
        assert result[self._first_symbol()]["change_pct"] is None


def _TextSession(text=None, raise_exc=None):
    return TextSession(default=text, raise_exc=raise_exc)


# ── BOK / Fed policy-rate decision dates ─────────────────────────────────────
#
# Live regression: after a restart the bot alerted "bok 2.75% -> 3.00%" stamped
# 26.09.06, today's date. The BOK page's chart series ends with a point stamped
# with the current date so the step chart draws flat to the present, so reading
# the last point's date reported a fresh decision every day the loop ran.


class TestDecisionDate:
    def test_an_earlier_visit_to_the_same_rate_is_not_absorbed(self):
        """A rate that was 3.00 before, dropped, then returned, dates from the return."""
        pairs = [
            ("2026/01/15", "3.00"),
            ("2026/02/25", "2.75"),
            ("2026/05/29", "3.00"),
            ("2026/09/06", "3.00"),
        ]
        assert mr._decision_date(pairs, 3.00) == "2026/05/29"


def _bok_html(points):
    rows = ", ".join(f'["{d}", {r}]' for d, r in points)
    return f"<html><script>var data = [{rows}];</script></html>"


class TestFetchBokRateFromWeb:
    def setup_method(self):
        mr._rate_cache.invalidate("bok")

    def teardown_method(self):
        mr._rate_cache.invalidate("bok")

    def _run(self, html):
        async def _go():
            with patch.object(mr, "get_session", lambda: _TextSession(html)):
                return await mr._fetch_bok_rate_from_web()

        return asyncio.run(_go())

    def test_the_reported_regression_case(self):
        """The live alert stamped today; the decision was 26.05.29."""
        html = _bok_html(
            [("2026/02/25", "2.75"), ("2026/05/29", "3.00"), ("2026/09/06 13", "3.00")]
        )
        assert self._run(html) == (3.00, 2.75, "26.05.29")


# ── FOMC statement parsing ───────────────────────────────────────────────────
#
# Excerpts below are the operative sentence quoted verbatim from the real press
# releases named in each constant. Only that sentence is needed, so the fixtures
# stay short rather than embedding whole pages.

FOMC_HOLD_20240131 = (
    "In support of its goals, the Committee decided to maintain the target "
    "range for the federal funds rate at 5-1/4 to 5-1/2 percent."
)
FOMC_CUT_20240918 = (
    "the Committee decided to lower the target range for the federal funds "
    "rate by 1/2 percentage point to 4-3/4 to 5 percent"
)
FOMC_HIKE_20230726 = (
    "The Committee decided to raise the target range for the federal funds "
    "rate to 5-1/4 to 5-1/2 percent."
)


class TestFedRatePattern:
    """Before this, only the hold wording matched. A meeting that actually moved
    the rate was skipped, and an older hold statement supplied both a stale rate
    and a stale decision date."""

    def _upper(self, text):
        m = mr._FED_RATE_PAT.search(text)
        return None if m is None else mr._parse_fed_fraction(m.group(2))

    def test_hike_statement(self):
        assert self._upper(FOMC_HIKE_20230726) == 5.5


class _FomcHarness:
    """Drives _fetch_fed_rate_from_fomc against scripted press releases."""

    def __init__(self, statements):
        self.statements = statements
        self.calendar = "".join(
            f'<a href="/newsevents/pressreleases/monetary{code}a.htm">m</a>'
            for code in sorted(statements)
        )

    def run(self):
        calendar, statements = self.calendar, self.statements

        class _Resp:
            def __init__(self, body):
                self._body = body

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            def raise_for_status(self):
                return None

            async def text(self):
                return self._body

        class _Session:
            def get(self, url, headers=None, timeout=None):
                if url.endswith("fomccalendars.htm"):
                    return _Resp(calendar)
                return _Resp(statements.get(url.split("monetary")[1][:8], ""))

        async def _go():
            with patch.object(mr, "get_session", lambda: _Session()):
                return await mr._fetch_fed_rate_from_fomc()

        return asyncio.run(_go())


class TestFetchFedRateFromFomc:
    def setup_method(self):
        mr._rate_cache.invalidate("fed")

    def teardown_method(self):
        mr._rate_cache.invalidate("fed")

    def test_a_cut_meeting_is_no_longer_skipped(self):
        """The newest release is a cut; its rate and date must be the ones used."""
        result = _FomcHarness(
            {
                "20240918": FOMC_CUT_20240918,
                "20240731": FOMC_HOLD_20240131,
                "20240612": FOMC_HOLD_20240131,
            }
        ).run()
        assert result == (5.0, 5.5, "24.09.18")

    def test_markup_inside_the_operative_sentence_still_parses(self):
        """monetary20260916a.htm splits the sentence with empty <strong> tags; the
        raw-HTML match skipped that statement (live 2026-11-08)."""
        page = (
            "<p>the Committee decided to raise the target range for the federal funds rate "
            "by 1/4 percentage point<strong> </strong>to 3-3/4<strong> </strong>to 4 "
            "percent.</p>"
        )
        assert mr._fomc_statement_upper(page) == 4.0

    def test_the_decision_date_is_where_the_current_rate_began(self):
        """A hold after a move keeps the move's date, not the newest statement's
        (live 2026-11-08: 26.10.28 hold after the 26.09.16 hike)."""
        hold_4 = "maintain the target range for the federal funds rate at 3-3/4 to 4 percent"
        hold_375 = "maintain the target range for the federal funds rate at 3-1/2 to 3-3/4 percent"
        result = _FomcHarness(
            {
                "20261028": hold_4,
                "20260916": hold_4,
                "20260729": hold_375,
            }
        ).run()
        assert result == (4.0, 3.75, "26.09.16")


class TestEcosFallbackWindow:
    """The ECOS fallback asked for rows 1/1 from 20240101 and got the OLDEST row,
    3.50% stamped 24.01.01 (used in production 2026-10-22 and 10-23)."""

    def setup_method(self):
        mr._rate_cache.invalidate("bok")

    def teardown_method(self):
        mr._rate_cache.invalidate("bok")

    def test_the_newest_rows_are_read(self):
        from datetime import date, timedelta

        today = date.today()
        cut = today - timedelta(days=160)
        rows = []
        for i in range(1200, -1, -1):
            d = today - timedelta(days=i)
            value = "3.50" if d < cut else "3.00"
            rows.append({"TIME": d.strftime("%Y%m%d"), "DATA_VALUE": value})

        class _Ecos:
            def get(self, url, **kwargs):
                if "bok.or.kr/eng" in url:
                    return _FakeResponse(None, raise_exc=RuntimeError("web down"))
                # StatisticSearch/{key}/json/kr/{first}/{last}/{stat}/D/{from}/{to}/{item}
                parts = url.split("/")
                first, last, since = int(parts[-7]), int(parts[-6]), parts[-3]
                window = [r for r in rows if r["TIME"] >= since]
                return _FakeResponse({"StatisticSearch": {"row": window[first - 1 : last]}})

        async def _go():
            with (
                patch.object(mr, "BOK_API_KEY", "test-key"),
                patch.object(mr, "get_session", lambda: _Ecos()),
            ):
                return await mr._fetch_bok_rate_from_web()

        assert asyncio.run(_go()) == (3.00, 3.50, cut.strftime("%y.%m.%d"))


# ── fetch_market_data harness ────────────────────────────────────────────────


def _run_market_data(kis_indices, yf_price=2505.0, yf_change=1.05):
    """Run fetch_market_data with every network subtask patched out."""
    yf_syms = mf._YF_SYMBOLS
    quotes = {yf_syms[0]: {"price": yf_price, "change_pct": yf_change}}

    async def _yf_all():
        return [quotes.get(sym) for sym in yf_syms]

    async def _kis():
        return kis_indices

    async def _empty_dict():
        return {}

    async def _none():
        return None

    with (
        patch.object(mf, "_fetch_yf_all", _yf_all),
        patch.object(mf, "_fetch_fed_rate_from_fomc", _none),
        patch.object(mf, "_fetch_bok_rate_from_web", _none),
        patch.object(mf, "fetch_coin_data", _empty_dict),
        patch.object(mf, "fetch_investor_trends", _empty_dict),
        patch.object(mf, "fetch_kis_indices", _kis),
        patch.object(mf, "fetch_exrate", _empty_dict),
        patch.object(mf, "fetch_reer", _empty_dict),
    ):
        return asyncio.run(mf.fetch_market_data())


class TestRateFallbackShape:
    def test_the_fallback_carries_no_meeting_date(self):
        # Both scrapers are patched to None here, so this is the fallback path:
        # the hardcoded rate was read from no meeting at all.
        result = _run_market_data({})
        assert len(result["rates"]["fed"]) == 2
        assert len(result["rates"]["bok"]) == 2


class TestPinHistoryToQuote:
    """2026-12-18 15:35: card KOSPI 5,150.48 (KIS) but chart said 5,117.82 (Yahoo pre-auction tick)."""

    @staticmethod
    def _epoch(day, hm):
        from datetime import datetime

        from config import KST

        return datetime(2026, 12, day, *hm, tzinfo=KST).timestamp()

    def _hist(self, last_bar_day):
        return {
            "timestamps": [
                self._epoch(last_bar_day - 1, (9, 0)),
                self._epoch(last_bar_day, (9, 0)),
            ],
            "closes": [5153.66, 5117.82],
            "currency": "KRW",
        }

    def _quote(self, day, hm, **extra):
        return {"price": 5150.48, "change_pct": -0.06, "time": self._epoch(day, hm), **extra}

    def test_same_session_bar_takes_card_price(self):
        h = self._hist(18)
        mf.pin_history_to_quote("^KS11", h, self._quote(18, (15, 32)))
        assert h["closes"] == [5153.66, 5150.48]

    def test_week_bar_takes_card_price_within_its_week(self):
        h = self._hist(14)
        mf.pin_history_to_quote("^KS11", h, self._quote(18, (15, 32)), "1wk")
        assert h["closes"][-1] == 5150.48

    def test_newer_session_appends_a_point_and_keeps_the_last_bar(self):
        """2026-12-21 09:27: card KOSPI 5,196 but the chart's last point was Friday's 5,150.48."""
        h = self._hist(17)
        stored_ts = h["timestamps"]
        q = self._quote(18, (9, 10))
        mf.pin_history_to_quote("^KS11", h, q)
        assert h["closes"] == [5153.66, 5117.82, 5150.48]
        assert h["timestamps"][-1] == q["time"]
        assert len(stored_ts) == 2  # the cached list is shared with the history store

    def test_left_alone_when_not_same_session_or_not_kis(self):
        for sym, h, q in (
            ("^KS11", self._hist(18), self._quote(18, (8, 30), prior_close=True, time=None)),
            ("^KS11", self._hist(18), None),
            ("GC=F", self._hist(18), self._quote(18, (15, 32))),
        ):
            mf.pin_history_to_quote(sym, h, q)
            assert h["closes"][-1] == 5117.82, (sym, q)
