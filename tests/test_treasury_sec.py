import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.treasury_sec import (
    _parse_strategy_btc,
)


class TestParseStrategyBtc:
    def test_parses_current_table_style_8k(self):
        text = (
            "BTC Update On May 11, 2026, Strategy announced updates with respect to its "
            "bitcoin holdings: During Period May 4, 2026 to May 10, 2026 As of May 10, 2026 "
            "BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "535 $ 43.0 $ 80,340 818,869 $ 61.86 $ 75,540 "
            "(1) The bitcoin purchases were made using proceeds from the sale of shares under the ATM. "
            "(2) Aggregate and average purchase prices are inclusive of fees and expenses. "
            "Item 7.01 Regulation FD Disclosure."
        )

        parsed = _parse_strategy_btc(text)

        assert parsed == {
            "acquired": 535,
            "avg_price": 80340.0,
            "total_held": 818869,
            "total_avg_price": 75540.0,
        }

    def test_parses_multi_block_btc_updates_and_selects_latest_non_empty_block(self):
        text = (
            "BTC Updates On April 6, 2026, Strategy announced updates with respect to its bitcoin "
            "holdings during the periods and as of the dates indicated below: "
            "During Period March 30, 2026 to March 31, 2026 As of March 31, 2026 "
            "BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "- $ - $ - 762,099 $ 57.69 $ 75,694 "
            "During Period April 1, 2026 to April 5, 2026 As of April 5, 2026 "
            "BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "4,871 $ 329.9 $ 67,718 766,970 $ 58.02 $ 75,644 "
            "(1) The bitcoin purchases were made using proceeds from the sale of shares under Strategy's ATM. "
            "(2) Aggregate and average purchase prices are inclusive of fees and expenses. "
            "Q1 2026 Financial Update"
        )

        parsed = _parse_strategy_btc(text)

        assert parsed == {
            "acquired": 4871,
            "avg_price": 67718.0,
            "total_held": 766970,
            "total_avg_price": 75644.0,
        }

    def test_parses_compressed_single_line_block(self):
        text = (
            "BTC Update On March 9, 2026, Strategy announced updates with respect to its bitcoin holdings: "
            "During Period March 2, 2026 to March 8, 2026 As of March 8, 2026 "
            "BTC Acquired (1) Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "17,994 $1.28 $70,946 738,731 $56.04 $75,862 "
            "(1) The bitcoin purchases were made using proceeds from the sale of shares under the ATM. "
            "(2) Aggregate and average purchase prices are inclusive of fees and expenses. "
            "Item 7.01 Regulation FD Disclosure."
        )

        parsed = _parse_strategy_btc(text)

        assert parsed == {
            "acquired": 17994,
            "avg_price": 70946.0,
            "total_held": 738731,
            "total_avg_price": 75862.0,
        }

    def test_parses_purchased_header_and_stops_before_repurchase_table(self):
        text = (
            "BTC Update On October 19, 2026, Strategy announced updates with respect to its bitcoin "
            "holdings: During Period October 12, 2026 to October 18, 2026 As of October 18, 2026 "
            "BTC Purchased (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) "
            "267 $ 22.1 $ 82,900 848,517 $ 64.02 $ 75,446 (1) The bitcoin purchases were made using "
            "$22.0 million in net proceeds. Repurchase Program Updates During Period October 12, 2026 "
            "to October 18, 2026 Security Shares Repurchased Aggregate Purchase Price (in millions) "
            "STRF Stock (1) - $ - Item 7.01"
        )
        assert _parse_strategy_btc(text) == {
            "acquired": 267,
            "avg_price": 82900.0,
            "total_held": 848517,
            "total_avg_price": 75446.0,
        }

    def test_parses_split_columns_and_sold_header(self):
        split = (
            "BTC Update During Period September 28, 2026 to September 30, 2026 BTC Acquired (1) "
            "Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) - - - As of "
            "September 30, 2026 Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) "
            "Average Purchase Price (2) 847,666 $63.95 $75,436.6 During Period October 1, 2026 to "
            "October 4, 2026* BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average "
            "Purchase Price (2) 334 $28.7 $85,838.8 As of October 4, 2026* Aggregate BTC Holdings "
            "Aggregate Purchase Price (in billions) (2) Average Purchase Price (2) 848,000 $63.97 "
            "$75,440.7 *Bitcoin activity is presented as of 4:00 p.m. Item 7.01"
        )
        assert _parse_strategy_btc(split) == {
            "acquired": 334,
            "avg_price": 85838.8,
            "total_held": 848000,
            "total_avg_price": 75440.7,
        }
        sold = (
            "BTC Update During Period August 3, 2026 to August 9, 2026 As of August 9, 2026 "
            "BTC Sold (1) Aggregate Sale Price (in millions) (2) Average Sale Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) Average Purchase "
            "Price (2) 1,690 $108.6 $64,262 840,447 $63.36 $75,385 (1) The net proceeds. Item 7.01"
        )
        assert _parse_strategy_btc(sold) == {
            "acquired": -1690,
            "avg_price": 64262.0,
            "total_held": 840447,
            "total_avg_price": 75385.0,
            "is_sale": True,
        }

    # Synthetic text in the real two-table layout; the 2026-01-05 8-K split a week the same way.
    @staticmethod
    def _two_periods(first, second):
        header = (
            "BTC Acquired (1) Aggregate Purchase Price (in millions) (2) Average Purchase Price (2) "
            "Aggregate BTC Holdings Aggregate Purchase Price (in billions) (2) "
            "Average Purchase Price (2) "
        )
        return (
            "BTC Updates During Period December 28, 2026 to December 31, 2026 "
            f"As of December 31, 2026 {header}{first} "
            "During Period January 1, 2027 to January 3, 2027 "
            f"As of January 3, 2027 {header}{second} (1) The bitcoin purchases. Item 7.01"
        )

    def test_quarter_end_filing_sums_both_periods(self):
        first = "300 $ 24.6 $ 82,000 855,300 $ 64.56 $ 75,482"
        both = self._two_periods(first, "700 $ 56.0 $ 80,000 856,000 $ 64.62 $ 75,491")
        assert _parse_strategy_btc(both) == {
            "acquired": 1000,
            "avg_price": 80600.0,
            "total_held": 856000,
            "total_avg_price": 75491.0,
        }
        for flow in ("- $ - $ -", "0 $ 0.0 $ 0", "\N{EM DASH} $ \N{EM DASH} $ \N{EM DASH}"):
            text = self._two_periods(first, f"{flow} 855,300 $ 64.56 $ 75,482")
            idle = _parse_strategy_btc(text)
            assert (idle["acquired"], idle["total_held"]) == (300, 855300)

    def test_unreadable_period_is_not_counted_as_zero(self):
        good = "700 $ 56.0 $ 80,000 856,000 $ 64.62 $ 75,491"
        partial = _parse_strategy_btc(self._two_periods("n/a", good))
        assert partial["acquired"] == 700 and partial["unread"]
        assert _parse_strategy_btc(self._two_periods(good, "n/a")) is None


import asyncio  # noqa: E402
from datetime import date, timedelta  # noqa: E402
from unittest.mock import patch  # noqa: E402

import utils.treasury_edgar_fetch as tef  # noqa: E402
from utils.db_storage import mark_notification_sent  # noqa: E402


def _submissions(entries):
    return {
        "filings": {
            "recent": {
                "form": [e["form"] for e in entries],
                "accessionNumber": [e["acc"] for e in entries],
                "filingDate": [e["date"] for e in entries],
                "items": [e["items"] for e in entries],
                "primaryDocument": [e.get("doc", "d.htm") for e in entries],
            }
        }
    }


def _entry(acc, days_ago, items="8.01"):
    return {
        "form": "8-K",
        "acc": acc,
        "date": (date.today() - timedelta(days=days_ago)).isoformat(),
        "items": items,
    }


_PARSED = {"acquired": 100, "avg_price": 1.0, "total_held": 2, "total_avg_price": 3.0}


class _EdgarHarness:
    def __init__(self, entries, text="BTC Update body", parsed=_PARSED):
        self.entries = entries
        self.text = text
        self.parsed = parsed
        self.fetched_docs = []

    async def _subs(self, session, cik, cache):
        return _submissions(self.entries)

    async def _text(self, session, cik_num, acc_nodash, filename):
        self.fetched_docs.append(acc_nodash)
        return self.text

    async def _index(self, session, cik_num, acc_nodash):
        return []

    def run(self, **kwargs):
        cfg = tef.COMPANIES["strategy"]

        async def _go():
            return await tef._iter_company_filings("strategy", cfg, None, **kwargs)

        with (
            patch.object(tef, "_fetch_submissions", self._subs),
            patch.object(tef, "_fetch_text", self._text),
            patch.object(tef, "_fetch_filing_index", self._index),
            patch.object(tef, "_parse_strategy_btc", lambda t: self.parsed if t else None),
        ):
            return asyncio.run(_go())


class TestFilingDateCutoff:
    def test_old_filings_are_skipped_when_a_cutoff_is_set(self):
        harness = _EdgarHarness([_entry("0001-25-000001", days_ago=400)])
        assert harness.run(dedup=False, max_age_days=tef._NOTIFY_MAX_FILING_AGE_DAYS) == []
        assert harness.fetched_docs == []


class TestUnreadPeriod:
    _IDLE = "- $ - $ - 855,300 $ 64.56 $ 75,482"
    _BUY = "700 $ 56.0 $ 80,000 856,000 $ 64.62 $ 75,491"

    def _polls(self, monkeypatch, *weeks):
        texts, alerts, sent = {}, [], []

        async def _subs(session, cik, cache):
            return _submissions([_entry(acc, days_ago=1) for acc in reversed(texts)])

        async def _text(session, cik_num, acc_nodash, filename):
            return texts[acc_nodash]

        monkeypatch.setattr(tef, "_fetch_submissions", _subs)
        monkeypatch.setattr(tef, "_fetch_text", _text)
        monkeypatch.setattr(
            "utils.failure_alert.record_failure", lambda source, **_: alerts.append(source)
        )
        cfg = tef.COMPANIES["strategy"]
        for n, periods in enumerate(weeks, 1):
            texts[f"00012700000{n}"] = TestParseStrategyBtc._two_periods(*periods)
            found = asyncio.run(tef._iter_company_filings("strategy", cfg, None, dedup=True))
            sent += [(p["accession"][-1], p["parsed"]["acquired"]) for p in found]
        return sent, alerts

    def test_unread_period_does_not_block_the_next_weekly_alert(self, monkeypatch):
        mark_notification_sent("treasury", "strategy_total_000126000009_855000")
        after = (self._IDLE, "500 $ 40.0 $ 80,000 855,800 $ 64.60 $ 75,485")
        sent, alerts = self._polls(monkeypatch, ("n/a", self._IDLE), after)
        assert (sent, alerts) == ([("2", 500)], ["Strategy 8-K parse"])

    def test_unread_total_is_not_replaced_by_the_stale_one(self, monkeypatch):
        mark_notification_sent("treasury", "strategy_total_000126000009_855000")
        after = ("- $ - $ - 855,300 $ 64.56 $ 75,482", self._BUY)
        sent, alerts = self._polls(monkeypatch, (self._IDLE, "n/a"), after)
        assert (sent, alerts) == ([("2", 700)], ["Strategy 8-K parse"])

    def test_partial_week_is_not_sent_without_a_total_to_check(self, monkeypatch):
        sent, alerts = self._polls(monkeypatch, ("n/a", self._BUY))
        assert (sent, alerts) == ([], ["Strategy 8-K parse"])


class TestIndexFetchFailureRetries:
    def test_failed_index_leaves_filing_unmarked_and_next_poll_alerts_once(self):
        entries = [_entry("0001-25-000002", days_ago=1)]
        index_ok = iter([False, True])

        async def _subs(session, cik, cache):
            return _submissions(entries)

        async def _sec_get(session, url, *, timeout, what, text=False, schema_ok=None):
            if what == "index":
                return {"directory": {"item": [{"name": "ex99-1.htm"}]}} if next(index_ok) else None
            return "BTC Update body" if url.endswith("ex99-1.htm") else "Item 8.01 Other Events"

        with (
            patch.object(tef, "_get_session", lambda: None),
            patch.object(tef, "_fetch_submissions", _subs),
            patch.object(tef, "_sec_get", _sec_get),
            patch.object(tef, "_parse_strategy_btc", lambda t: _PARSED if "BTC" in t else None),
        ):
            assert asyncio.run(tef.check_new_purchases()) == []
            first = asyncio.run(tef.check_new_purchases())
            assert [p["accession"] for p in first] == ["0001-25-000002"]
            for key in first[0]["_claim_keys"]:
                mark_notification_sent("treasury", key)
            assert asyncio.run(tef.check_new_purchases()) == []


class TestTreasuryClaimKeys:
    _PARSED = {
        "10": {"acquired": 10, "avg_price": 1.0, "total_held": 200_000},
        "11": {"acquired": 100, "avg_price": 1.0, "total_held": 200_100},
        "12": {"acquired": 10, "avg_price": 1.0, "total_held": 200_000},
    }

    def _patches(self, entries):
        async def _subs(session, cik, cache):
            return _submissions(entries)

        async def _text(session, cik_num, acc_nodash, filename):
            return "BTC Update " + acc_nodash[-2:]

        async def _index(session, cik_num, acc_nodash):
            return []

        return (
            patch.object(tef, "_get_session", lambda: None),
            patch.object(tef, "_fetch_submissions", _subs),
            patch.object(tef, "_fetch_text", _text),
            patch.object(tef, "_fetch_filing_index", _index),
            patch.object(tef, "_parse_strategy_btc", lambda t: self._PARSED[t.split()[-1]]),
        )

    def test_failed_send_is_retried_and_sent_exactly_once(self, monkeypatch):
        import loops.treasury as treasury_loop
        from tests.fakes import LoopCtx

        class _FlakyCtx(LoopCtx):
            fail = True

            async def send_dms(self, uids, msg, label, source=None):
                if self.fail:
                    raise RuntimeError("discord down")
                return await super().send_dms(uids, msg, label, source)

        ctx = _FlakyCtx()
        monkeypatch.setattr(treasury_loop, "_ctx", ctx)
        monkeypatch.setattr(treasury_loop, "get_treasury_subscribers", lambda: [1])
        monkeypatch.setattr(treasury_loop, "purchase_card", lambda p: p["accession"])
        entries = [_entry("0001-25-000011", days_ago=1), _entry("0001-25-000010", days_ago=2)]
        run = treasury_loop.treasury_loop.coro
        p = self._patches(entries)
        with p[0], p[1], p[2], p[3], p[4]:
            asyncio.run(run())
            assert ctx.sent == []
            ctx.fail = False
            asyncio.run(run())
            asyncio.run(run())
        assert [m for _u, m, _l in ctx.sent] == ["0001-25-000010", "0001-25-000011"]

    def test_crash_after_claim_keeps_chain_and_restatement_check_intact(self):
        def _poll(entries):
            p = self._patches(entries)
            with p[0], p[1], p[2], p[3], p[4]:
                return asyncio.run(tef.check_new_purchases())

        a = _entry("0001-25-000010", days_ago=3)
        b = _entry("0001-25-000011", days_ago=2)
        amend = {**_entry("0001-25-000012", days_ago=1), "form": "8-K/A"}

        first = _poll([a])
        assert [x["accession"] for x in first] == ["0001-25-000010"]
        for key in first[0]["_claim_keys"]:
            mark_notification_sent("treasury", key)

        second = _poll([b, a])
        assert [x["accession"] for x in second] == ["0001-25-000011"]
        for key in second[0]["_claim_keys"]:
            mark_notification_sent("treasury", key)

        assert _poll([amend, b, a]) == []
