import asyncio
from datetime import date, datetime

from config import KST
from tests.test_ark_edgar_guards import ark_loop_env  # noqa: F401

_WEEK = ["2026-11-09", "2026-11-13"]
_SUNDAY = date(2026, 11, 15)


def _setup(env, raw_result, calls):
    import utils.ark_fetch as af

    market = env["market"]
    mp = env["monkeypatch"]
    env["use_clock"](datetime(2026, 11, 15, 20, 0, tzinfo=KST))  # Sunday

    async def _raw(lookback_days, date_selector):
        calls.append(date_selector(["2026-11-06", *_WEEK, "2026-11-16"]))
        return raw_result

    async def _prices(by_etf, dates):
        return {("TSLA", "2026-11-09"): 100.0}

    async def _closes(tickers):
        return {}

    mp.setattr(af, "_fetch_ark_raw", _raw)
    mp.setattr(af, "_fetch_trade_prices", _prices)
    mp.setattr(af, "fetch_latest_closes", _closes)
    mp.setattr(market, "get_ark_subscribers", lambda: [1])
    return market


def _trade(direction, shares):
    return {"ticker": "TSLA", "direction": direction, "shares": shares}


def test_weekly_sends_once_and_failed_fetch_retries(ark_loop_env):  # noqa: F811
    calls: list = []
    failed = {"dates": [], "by_etf": {}, "holdings": {}, "failed": True}
    market = _setup(ark_loop_env, failed, calls)

    assert asyncio.run(market._ark_weekly(_SUNDAY)) is False
    assert market._ctx.sent == []

    good = {
        "dates": _WEEK,
        "by_etf": {
            "ARKK": {
                "2026-11-09": [_trade("BUY", 300)],
                "2026-11-13": [_trade("SELL", 100)],
            }
        },
        "holdings": {},
    }
    import utils.ark_fetch as af

    async def _raw(lookback_days, date_selector):
        calls.append(date_selector(["2026-11-06", *_WEEK, "2026-11-16"]))
        return good

    ark_loop_env["monkeypatch"].setattr(af, "_fetch_ark_raw", _raw)

    assert asyncio.run(market._ark_weekly(_SUNDAY)) is True
    assert len(market._ctx.sent) == 1
    assert calls[-1] == _WEEK

    assert asyncio.run(market._ark_weekly(_SUNDAY)) is True
    assert len(market._ctx.sent) == 1
    assert len(calls) == 2
