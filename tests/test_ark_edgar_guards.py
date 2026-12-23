"""Regression pins for ARK delivery and EDGAR treasury parsing (audit round 3, 2026-11-08).

- ARK: one failed per-ETF fetch builds no card; a failed 20:00 run retries hourly until
  23:00 KST, then pages once; an unsent outage day inside the last 3 days is still sent
- EDGAR: a table whose average disagrees with aggregate/qty is rejected; a filing whose
  total breaks the prev_total + acquired chain is not sent; an 8-K/A restating an alerted
  filing sends no second DM
"""

import asyncio
import os
import sys
from datetime import date, datetime, timedelta

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import ARK_ETFS, KST
from tests.fakes import LoopCtx


# ── ARK ──────────────────────────────────────────────────────────────────────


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
    """Mutable KST clock standing in for loops.market.datetime; sleep() advances it."""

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
    ark_loop_env["use_clock"](datetime(2026, 11, 11, 20, 0, tzinfo=KST))  # Wednesday

    def _day(d):
        return {"ARKK": {d: [{"date": d, "ticker": "TSLA", "direction": "BUY", "shares": 5}]}}

    async def _healthy(force=False):
        return True

    async def _latest():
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


# ── EDGAR ────────────────────────────────────────────────────────────────────


def test_table_average_that_disagrees_with_aggregate_is_rejected():
    from utils.treasury_edgar_fetch import _parse_strategy_btc

    text = (
        "BTC Update On May 11, 2026, Strategy announced updates with respect to its "
        "bitcoin holdings: During Period May 4, 2026 to May 10, 2026 As of May 10, 2026 "
        "BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
        "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
        "535 $ 43.0 $ 8,034 818,869 $ 61.86 $ 75,540 Item 7.01 Regulation FD Disclosure."
    )
    assert _parse_strategy_btc(text) is None


def _filing(acc, days_ago, form="8-K"):
    return {
        "form": form,
        "acc": acc,
        "date": (date.today() - timedelta(days=days_ago)).isoformat(),
        "items": "8.01",
    }


def test_chain_mismatch_is_not_sent_and_amendment_restating_an_alert_is_skipped(monkeypatch):
    import utils.failure_alert as fa
    import utils.treasury_edgar_fetch as tef
    from utils.db_storage import has_notification_key, mark_notification_sent

    entries = [_filing("0001-26-000003", 1), _filing("0001-26-000002", 8)]
    parsed = {
        "000126000002": {"acquired": 100, "avg_price": 80_000.0, "total_held": 848_617},
        "000126000003": {"acquired": 50, "avg_price": 80_000.0, "total_held": 999_999},
        "000126000004": {"acquired": 100, "avg_price": 80_000.0, "total_held": 848_617},
    }
    failures = []

    async def _subs(session, cik, cache):
        recent = {
            "form": [e["form"] for e in entries],
            "accessionNumber": [e["acc"] for e in entries],
            "filingDate": [e["date"] for e in entries],
            "items": [e["items"] for e in entries],
            "primaryDocument": ["d.htm" for _ in entries],
        }
        return {"filings": {"recent": recent}}

    async def _text(session, cik_num, acc_nodash, filename):
        return f"BTC Update {acc_nodash}"

    async def _index(session, cik_num, acc_nodash):
        return []

    monkeypatch.setattr(tef, "_get_session", lambda: None)
    monkeypatch.setattr(tef, "_fetch_submissions", _subs)
    monkeypatch.setattr(tef, "_fetch_text", _text)
    monkeypatch.setattr(tef, "_fetch_filing_index", _index)
    monkeypatch.setattr(tef, "_parse_strategy_btc", lambda t: parsed[t.split()[-1]])
    monkeypatch.setattr(fa, "record_failure", lambda src, **kw: failures.append(src))
    monkeypatch.setattr(fa, "record_success", lambda src, **_: None)

    mark_notification_sent("treasury", "strategy_total_000126000001_848517")
    sent = asyncio.run(tef.check_new_purchases())
    assert [p["accession"] for p in sent] == ["0001-26-000002"]
    assert failures == ["Strategy 8-K chain"]
    assert not has_notification_key("treasury", "strategy_000126000003")
    for p in sent:
        for key in p["_claim_keys"]:
            mark_notification_sent("treasury", key)

    entries.insert(0, _filing("0001-26-000004", 0, form="8-K/A"))
    sent = asyncio.run(tef.check_new_purchases())
    assert sent == []
    assert has_notification_key("treasury", "strategy_000126000004")
