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
