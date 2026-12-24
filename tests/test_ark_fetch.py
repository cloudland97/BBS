import asyncio
from datetime import datetime

import utils.ark_fetch as af


class TestHistoricalCloseWindow:
    def test_period1_is_midnight_et_for_the_trade_date(self):
        from config import ET

        captured = {}

        class _Resp:
            status = 200

            def raise_for_status(self):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def json(self, content_type=None):
                return {"chart": {"result": [{"indicators": {"quote": [{"close": [12.5]}]}}]}}

        class _Session:
            def get(self, url, **kw):
                captured["url"] = url
                return _Resp()

        async def _go():
            return await af._fetch_historical_close(_Session(), "TSLA", "2026-09-04")

        af._tp_cache.clear()
        assert asyncio.run(_go()) == 12.5
        expected = int(datetime(2026, 9, 4, tzinfo=ET).timestamp())
        assert f"period1={expected}" in captured["url"]
        af._tp_cache.clear()


def _rsc_page(rows_json: str) -> str:
    import json

    stream = '1:["$","div",null,{"trades":' + rows_json + ',"x":1}]'
    half = len(stream) // 2
    chunks = [stream[:half], stream[half:]]
    pushes = ['self.__next_f.push([1,"' + json.dumps(c)[1:-1] + '"])' for c in chunks]
    return "<script>" + "</script><script>".join(pushes) + "</script>"


class TestCathiesarkTradesParser:
    def test_maps_rows_and_drops_malformed(self):
        from utils.ark_stockcircle import _parse_cathiesark_trades

        good = (
            '{"date":"$D2026-12-16T00:00:00.000Z","pretty_date":"Dec 16, 2026","fund":"ARKK",'
            '"ticker":"NVDA","weight":0.03,"company_name":"Nvidia","direction":"Sell",'
            '"shares":11638,"market_value":1434732.6}'
        )
        bad = '{"date":"garbage","fund":"ARKK","ticker":"TSLA","direction":"Buy","shares":5}'
        rows = _parse_cathiesark_trades(_rsc_page("[" + good + "," + bad + "]"))
        assert rows == [
            {
                "date": "2026-12-16",
                "fund": "ARKK",
                "ticker": "NVDA",
                "direction": "Sell",
                "shares": 11638,
                "etf_percent": 0.03,
                "company": "Nvidia",
            }
        ]

    def test_page_without_trades_is_none(self):
        from utils.ark_stockcircle import _parse_cathiesark_trades

        assert (
            _parse_cathiesark_trades(_rsc_page('"nope"').replace('"trades":', '"other":')) is None
        )


class TestCathiesarkMerge:
    def test_only_days_arkfunds_lacks_are_added(self, monkeypatch):
        def row(date, fund, ticker, shares, direction="BUY"):
            return {
                "date": date,
                "fund": fund,
                "ticker": ticker,
                "direction": direction,
                "shares": shares,
                "etf_percent": 1.0,
            }

        async def _health(force=False):
            return True

        async def _etf_trades(session, etf, date_from):
            return [row("2026-12-15", "ARKK", "TSLA", 100)] if etf == "ARKK" else []

        async def _etf_holdings(session, etf):
            return {}

        async def _extra(session):
            return [
                row("2026-12-15", "ARKK", "TSLA", 100, "Buy"),
                row("2026-12-16", "ARKK", "NVDA", 7, "Sell"),
                # A day arkfunds skipped although it already has a newer one.
                row("2026-12-14", "ARKK", "ACHR", 8),
                row("2026-12-10", "ARKK", "AMD", 9),
                row("2026-12-16", "XYZF", "ZZZ", 1),
            ]

        monkeypatch.setattr(af, "check_arkfunds_health", _health)
        monkeypatch.setattr(af, "_fetch_ark_etf_trades", _etf_trades)
        monkeypatch.setattr(af, "_fetch_ark_etf_holdings", _etf_holdings)
        monkeypatch.setattr(af, "_fetch_cathiesark_trades", _extra)
        monkeypatch.setattr(af, "_get_session", lambda: None)
        monkeypatch.setattr(af, "_arkfunds_healthy", True)

        res = asyncio.run(af._fetch_ark_raw(lookback_days=3650, date_selector=lambda d: d))
        assert res["dates"] == ["2026-12-16", "2026-12-15", "2026-12-14"]
        arkk = res["by_etf"]["ARKK"]
        assert [t["ticker"] for t in arkk["2026-12-14"]] == ["ACHR"]
        assert [t["ticker"] for t in arkk["2026-12-16"]] == ["NVDA"]
        assert [t["ticker"] for t in arkk["2026-12-15"]] == ["TSLA"]
        assert "XYZF" not in res["by_etf"]


class TestSharesHeld:
    def test_exact_count_replaces_the_rounded_page_only_when_it_fits(self):
        from utils.ark_stockcircle import _parse_cathiesark_combined

        # Whole-dollar prices as served 2026-12-23: KDK closed at $1.31, ANT is missing from ARKW.
        combined = _parse_cathiesark_combined(
            "<td>4</td><td>ANT</td><td>Anthropic</td><td>$138</td><td>$372.8M</td><td>3.26%</td>"
            "<td>99</td><td>KDK</td><td>Kodiak AI</td><td>$1</td><td>$11.3M</td><td>0.10%</td>"
        )
        holdings = {
            "ARKQ": {
                "ANT": {"shares": 2_314_493, "market_value": 1.0},
                "KDK UW": {"shares": 8_319_644, "market_value": 1.0},
            }
        }
        af._refine_shares(combined, holdings)
        assert combined["KDK"]["shares"] == 8_319_644
        assert combined["ANT"]["shares"] == 2_701_449

    def test_partial_trade_history_gives_no_average(self, monkeypatch):
        # TSLA, 2026-12-23: with no share count (0) the partial history passed as complete.
        ts = int(datetime(2026, 9, 4, 16, tzinfo=af.ET).timestamp())
        chart = {"timestamp": [ts], "indicators": {"quote": [{"close": [238.0]}]}}
        trades = [{"date": "2026-09-04", "fund": "ARKK", "direction": "Buy", "shares": 90}]

        class _Resp:
            status = 200

            def __init__(self, url):
                self._body = (
                    {"trades": trades} if "arkfunds" in url else {"chart": {"result": [chart]}}
                )

            def raise_for_status(self):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def json(self, content_type=None):
                return self._body

        class _Session:
            def get(self, url, **kw):
                return _Resp(url)

        monkeypatch.setattr(af, "_get_session", _Session)
        day = "2026-12-23"
        assert asyncio.run(af._estimate_avg_cost("TSLA", 90, day, [])) == 238.0
        assert asyncio.run(af._estimate_avg_cost("TSLA", 100, day, [])) is None
        assert asyncio.run(af._estimate_avg_cost("TSLA", 0, day, [])) is None


def test_averages_include_the_days_own_trades_exactly_once(monkeypatch):
    # The 20:00 DM showed the pre-trade average, and none for a sold or a new position.
    held = {"BUY": 1_250_000, "SELL": 650_000, "NEW": 400_000, "UNKNOWN": 900_000}
    trades = {"BUY": ("BUY", 250_000), "SELL": ("SELL", 350_000), "NEW": ("BUY", 400_000)}
    trades["UNKNOWN"] = ("BUY", 100_000)
    day = "2026-12-23"
    rows = [{"ticker": t, "direction": d, "shares": n} for t, (d, n) in trades.items()]
    data = {
        "dates": [day],
        "by_etf": {"ARKK": {day: rows}},
        "combined_holdings": {t: {"shares": n} for t, n in held.items()},
        "trade_prices": {(t, day): 50.0 for t in held},
    }
    store = {"BUY": ("2026-12-22", 1_000_000, 100.0), "SELL": ("2026-12-22", 1_000_000, 100.0)}
    monkeypatch.setattr(af, "_avg_store", store)
    rolled = {"BUY": 90.0, "SELL": 100.0, "NEW": 50.0}
    assert af._current_avgs(data) == rolled
    assert af._current_avgs(data) == rolled
    store["BUY"] = (day, 1_250_000, 90.0)
    assert af._current_avgs(data) == rolled


def test_trade_day_does_not_wait_for_average_lookups(monkeypatch):
    raw = {"dates": ["2026-12-23"], "by_etf": {}, "holdings": {}}
    page = {"TSLA": {"rank": 1, "market_value": 9.0, "shares": 9, "shares_range": (8, 10)}}

    async def _raw(**_):
        return dict(raw)

    async def _page(session):
        return {t: dict(row) for t, row in page.items()}

    async def _closes(pairs):
        return {}, True

    async def _hang(*_):
        await asyncio.sleep(3600)

    monkeypatch.setattr(af, "_fetch_ark_raw", _raw)
    monkeypatch.setattr(af, "_fetch_cathiesark_combined_holdings", _page)
    monkeypatch.setattr(af, "_fetch_closes", _closes)
    monkeypatch.setattr(af, "_estimate_avg_cost", _hang)
    monkeypatch.setattr(af, "_scrape_stockcircle_avgs", _hang)
    monkeypatch.setattr(af, "_get_session", lambda: None)
    monkeypatch.setattr(af, "_avg_store", {})
    monkeypatch.setattr(af, "_AVG_BUDGET_S", 0.05)
    af._ark_trades_cache.clear()

    async def _go():
        data = await asyncio.wait_for(af.fetch_ark_trades(wait_averages=False), 1)
        assert data["dates"] == ["2026-12-23"] and data["avg_costs"] == {}
        # A caller that does wait is released when the budget runs out.
        await asyncio.wait_for(af.fetch_ark_trades(), 1)

    try:
        asyncio.run(_go())
    finally:
        af._ark_trades_cache.clear()
