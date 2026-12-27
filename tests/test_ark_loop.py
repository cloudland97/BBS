import asyncio
from datetime import date, datetime, timedelta

import pytest

from config import ARK_ETFS, KST
from tests.fakes import LoopCtx


def test_one_failed_etf_fetch_builds_no_card(monkeypatch):
    import utils.ark_fetch as af

    trade = {"date": "2026-11-06", "ticker": "TSLA", "direction": "BUY", "shares": 10}
    failing = {"etf": None}

    async def _healthy(force=False):
        return True

    async def _trades(session, etf, date_from):
        return None if etf == failing["etf"] else [{**trade, "fund": etf}]

    async def _holdings(session, etf):
        return {"TSLA": {"shares": 1, "weight": 1.0, "market_value": 1.0}}

    monkeypatch.setattr(af, "check_arkfunds_health", _healthy)
    monkeypatch.setattr(af, "_fetch_ark_etf_trades", _trades)
    monkeypatch.setattr(af, "_fetch_ark_etf_holdings", _holdings)
    monkeypatch.setattr(af, "_get_session", lambda: None)

    complete = asyncio.run(af._fetch_ark_raw(14, lambda ds: ds[:1]))
    assert complete["dates"] == ["2026-11-06"] and not complete.get("failed")

    failing["etf"] = ARK_ETFS[1]
    partial = asyncio.run(af._fetch_ark_raw(14, lambda ds: ds[:1]))
    assert partial["dates"] == [] and partial["failed"] is True


class _Clock:
    def __init__(self, start):
        self.moment = start
        clock = self

        class _Now(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.moment

        self.datetime = _Now

    async def sleep(self, seconds):
        self.moment += timedelta(seconds=seconds)


@pytest.fixture
def ark_loop_env(monkeypatch):
    import loops.market as market
    import utils.failure_alert as fa

    env = {"failures": [], "successes": [], "market": market}
    monkeypatch.setattr(market, "_ctx", LoopCtx())
    monkeypatch.setattr(market, "_ark_running", False)
    monkeypatch.setattr(fa, "record_failure", lambda src, **kw: env["failures"].append(src))
    monkeypatch.setattr(fa, "record_success", lambda src, **_: env["successes"].append(src))

    def _use_clock(start):
        clock = _Clock(start)
        monkeypatch.setattr(market, "datetime", clock.datetime)
        monkeypatch.setattr(market.asyncio, "sleep", clock.sleep)
        return clock

    env["use_clock"] = _use_clock
    env["monkeypatch"] = monkeypatch
    return env


def _stub_body(env, clock, outcomes):
    attempts = []

    async def _body(slot):
        attempts.append(clock.moment.strftime("%H:%M"))
        return outcomes.pop(0)

    env["monkeypatch"].setattr(env["market"], "_ark_loop_body", _body)
    return attempts


def test_failed_ark_run_retries_hourly_then_pages_after_23(ark_loop_env):
    clock = ark_loop_env["use_clock"](datetime(2026, 11, 9, 22, 10, tzinfo=KST))
    attempts = _stub_body(ark_loop_env, clock, [False, False])
    asyncio.run(ark_loop_env["market"].ark_loop())
    assert attempts == ["22:10", "23:00"]
    assert ark_loop_env["failures"] == ["ARK trades"]


def test_ark_retry_success_stops_retrying_without_paging(ark_loop_env):
    clock = ark_loop_env["use_clock"](datetime(2026, 11, 9, 20, 0, tzinfo=KST))
    attempts = _stub_body(ark_loop_env, clock, [False, True])
    asyncio.run(ark_loop_env["market"].ark_loop())
    assert attempts == ["20:00", "21:00"]
    assert ark_loop_env["failures"] == []
    assert ark_loop_env["successes"] == ["ARK trades", "Loop ark_loop"]


def test_unsent_outage_day_is_sent_before_the_latest_day(ark_loop_env):
    import utils.ark_fetch as af
    from utils.db_storage import has_notification_key

    market = ark_loop_env["market"]
    mp = ark_loop_env["monkeypatch"]
    ark_loop_env["use_clock"](datetime(2026, 11, 11, 20, 0, tzinfo=KST))

    def _day(d):
        return {"ARKK": {d: [{"date": d, "ticker": "TSLA", "direction": "BUY", "shares": 5}]}}

    async def _healthy(force=False):
        return True

    async def _latest(**_):
        return {"dates": ["2026-11-10"], "by_etf": _day("2026-11-10"), "holdings": {}}

    async def _raw(lookback_days, date_selector):
        dates = date_selector(["2026-11-10", "2026-11-09", "2026-11-06"])
        return {"dates": dates, "by_etf": _day("2026-11-09"), "holdings": {}}

    async def _prices(by_etf, dates):
        return {}

    mp.setattr(market, "check_arkfunds_health", _healthy)
    mp.setattr(market, "fetch_ark_trades", _latest)
    mp.setattr(market, "get_ark_subscribers", lambda: [1])
    mp.setattr(af, "_fetch_ark_raw", _raw)
    mp.setattr(af, "_fetch_trade_prices", _prices)

    assert asyncio.run(market._ark_loop_body(market._ark_slot_date())) is True
    titles = [card.title for _uids, card, _label in market._ctx.sent]
    assert [t.split()[1] for t in titles] == ["11.9", "11.10"]
    assert has_notification_key("ark", "2026-11-09")
    assert has_notification_key("ark", "2026-11-10")


def test_weekly_sends_once_and_failed_fetch_retries(ark_loop_env):
    import utils.ark_fetch as af

    week = ["2026-11-09", "2026-11-13"]
    sunday = date(2026, 11, 15)
    market = ark_loop_env["market"]
    mp = ark_loop_env["monkeypatch"]
    ark_loop_env["use_clock"](datetime(2026, 11, 15, 20, 0, tzinfo=KST))
    calls: list = []
    raw = {"result": {"dates": [], "by_etf": {}, "holdings": {}, "failed": True}}

    def _trade(direction, shares):
        return [{"ticker": "TSLA", "direction": direction, "shares": shares}]

    async def _raw(lookback_days, date_selector):
        calls.append(date_selector(["2026-11-06", *week, "2026-11-16"]))
        return raw["result"]

    async def _prices(by_etf, dates):
        return {("TSLA", "2026-11-09"): 100.0}

    async def _closes(tickers):
        return {}

    mp.setattr(af, "_fetch_ark_raw", _raw)
    mp.setattr(af, "_fetch_trade_prices", _prices)
    mp.setattr(af, "fetch_latest_closes", _closes)
    mp.setattr(market, "get_ark_subscribers", lambda: [1])

    assert asyncio.run(market._ark_weekly(sunday)) is False
    assert market._ctx.sent == []

    raw["result"] = {
        "dates": week,
        "by_etf": {"ARKK": {week[0]: _trade("BUY", 300), week[1]: _trade("SELL", 100)}},
        "holdings": {},
    }
    assert asyncio.run(market._ark_weekly(sunday)) is True
    assert len(market._ctx.sent) == 1
    assert calls[-1] == week

    assert asyncio.run(market._ark_weekly(sunday)) is True
    assert len(market._ctx.sent) == 1
    assert len(calls) == 2
