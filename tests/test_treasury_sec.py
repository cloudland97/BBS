import asyncio
from contextlib import contextmanager
from datetime import date, timedelta
from unittest.mock import patch

import utils.treasury_edgar_fetch as tef
from tests.fakes import LoopCtx
from utils.db_storage import has_notification_key, mark_notification_sent
from utils.treasury_edgar_fetch import _parse_strategy_btc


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
        average_off_the_aggregate = text.replace("$ 80,340", "$ 8,034")
        assert _parse_strategy_btc(average_off_the_aggregate) is None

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


def _submissions(entries):
    return {
        "filings": {
            "recent": {
                "form": [e["form"] for e in entries],
                "accessionNumber": [e["acc"] for e in entries],
                "filingDate": [e["date"] for e in entries],
                "items": ["8.01" for _ in entries],
                "primaryDocument": ["d.htm" for _ in entries],
            }
        }
    }


def _entry(acc, days_ago, form="8-K"):
    return {
        "form": form,
        "acc": acc,
        "date": (date.today() - timedelta(days=days_ago)).isoformat(),
    }


def _buy(acquired, total_held):
    return {"acquired": acquired, "avg_price": 1.0, "total_held": total_held}


@contextmanager
def _edgar(entries, parsed):
    async def _subs(session, cik, cache):
        return _submissions(entries)

    fetched_docs: list[str] = []

    async def _text(session, cik_num, acc_nodash, filename):
        fetched_docs.append(acc_nodash)
        return "BTC Update " + acc_nodash[-2:]

    with (
        patch.object(tef, "_get_session", lambda: None),
        patch.object(tef, "_fetch_submissions", _subs),
        patch.object(tef, "_fetch_text", _text),
        patch.object(tef, "_parse_strategy_btc", lambda t: parsed[t.split()[-1]]),
    ):
        yield fetched_docs


def _poll_and_claim():
    found = asyncio.run(tef.check_new_purchases())
    for purchase in found:
        for key in purchase["_claim_keys"]:
            mark_notification_sent("treasury", key)
    return [p["accession"] for p in found]


def test_old_filings_are_skipped_when_a_cutoff_is_set():
    with _edgar([_entry("0001-25-000001", 400)], {"01": _buy(100, 2)}) as fetched_docs:
        assert _poll_and_claim() == []
        assert fetched_docs == []


def test_failed_index_leaves_filing_unmarked_and_next_poll_alerts_once():
    index_ok = iter([False, True])

    async def _subs(session, cik, cache):
        return _submissions([_entry("0001-25-000002", 1)])

    async def _sec_get(session, url, *, timeout, what, text=False, schema_ok=None):
        if what == "index":
            return {"directory": {"item": [{"name": "ex99-1.htm"}]}} if next(index_ok) else None
        return "BTC Update body" if url.endswith("ex99-1.htm") else "Item 8.01 Other Events"

    with (
        patch.object(tef, "_get_session", lambda: None),
        patch.object(tef, "_fetch_submissions", _subs),
        patch.object(tef, "_sec_get", _sec_get),
        patch.object(tef, "_parse_strategy_btc", lambda t: _buy(100, 2) if "BTC" in t else None),
    ):
        assert _poll_and_claim() == []
        assert _poll_and_claim() == ["0001-25-000002"]
        assert _poll_and_claim() == []


def test_failed_send_is_retried_and_sent_exactly_once(monkeypatch):
    import loops.treasury as treasury_loop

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
    entries = [_entry("0001-25-000011", 1), _entry("0001-25-000010", 2)]
    run = treasury_loop.treasury_loop.coro
    with _edgar(entries, {"10": _buy(10, 200_000), "11": _buy(100, 200_100)}):
        asyncio.run(run())
        assert ctx.sent == []
        ctx.fail = False
        asyncio.run(run())
        asyncio.run(run())
    assert [m for _u, m, _l in ctx.sent] == ["0001-25-000010", "0001-25-000011"]


def test_crash_after_claim_keeps_chain_and_restatement_check_intact():
    entries = [_entry("0001-25-000010", 3)]
    parsed = {"10": _buy(10, 200_000), "11": _buy(100, 200_100), "12": _buy(10, 200_000)}
    with _edgar(entries, parsed):
        assert _poll_and_claim() == ["0001-25-000010"]
        entries.insert(0, _entry("0001-25-000011", 2))
        assert _poll_and_claim() == ["0001-25-000011"]
        entries.insert(0, _entry("0001-25-000012", 1, form="8-K/A"))
        assert _poll_and_claim() == []


def test_chain_mismatch_is_not_sent_and_amendment_restating_an_alert_is_skipped(monkeypatch):
    import utils.failure_alert as fa

    failures = []
    monkeypatch.setattr(fa, "record_failure", lambda src, **kw: failures.append(src))
    mark_notification_sent("treasury", "strategy_total_000126000001_848517")
    entries = [_entry("0001-26-000003", 1), _entry("0001-26-000002", 8)]
    parsed = {"02": _buy(100, 848_617), "03": _buy(50, 999_999), "04": _buy(100, 848_617)}
    with _edgar(entries, parsed):
        assert _poll_and_claim() == ["0001-26-000002"]
        assert failures == ["Strategy 8-K chain"]
        assert not has_notification_key("treasury", "strategy_000126000003")

        entries.insert(0, _entry("0001-26-000004", 0, form="8-K/A"))
        assert _poll_and_claim() == []
        assert has_notification_key("treasury", "strategy_000126000004")
