import asyncio
import logging
import math
import time
from collections.abc import Iterable
from datetime import datetime, timedelta

import aiohttp

from utils.db_storage import make_subscriber_crud
from utils.http_session import T_FAST, T_SLOW, get_session as _get_session
from config import (
    ARK_ETFS,
    ARK_TOP_ROWS,
    ET,
    KST,
    YF_HEADERS,
)
from utils.cache import SingleFlight, TTLCache, TTLKeyCache
from utils.tasks import fire_and_forget
from utils.ark_stockcircle import (
    _scrape_stockcircle_avgs,
    _fetch_cathiesark_combined_holdings,
    _fetch_cathiesark_trades,
)


(
    add_ark_subscriber,
    remove_ark_subscriber,
    is_ark_subscriber,
    get_ark_subscribers,
) = make_subscriber_crud("ark_subscribers")


logger = logging.getLogger(__name__)

_ark_trades_cache = TTLCache(ttl=86400)
_ark_trades_lock = asyncio.Lock()

_arkfunds_healthy: bool = True
_arkfunds_last_check: float = 0.0
_ARKFUNDS_CHECK_INTERVAL = 300
_estimate_slots = asyncio.Semaphore(6)
_OLD_TICKERS = {"XYZ": "SQ"}
# Held on foreign exchanges: Yahoo knows the bare ticker as nothing, or as another company (AIR).
_NOT_US_LISTED = {"AIR", "HO", "6301", "ADYEN", "2618"}
_ARKFUNDS_PING_URL = "https://arkfunds.io/api/v2/etf/profile?symbol=ARKK"


async def check_arkfunds_health(force: bool = False) -> bool:
    global _arkfunds_healthy, _arkfunds_last_check
    now = time.monotonic()

    if not force and _arkfunds_healthy and _arkfunds_last_check > 0:
        return True
    if (
        not force
        and _arkfunds_last_check > 0
        and (now - _arkfunds_last_check) < _ARKFUNDS_CHECK_INTERVAL
    ):
        return _arkfunds_healthy

    _arkfunds_last_check = now
    try:
        session = _get_session()
        async with session.get(_ARKFUNDS_PING_URL, timeout=T_FAST) as r:
            healthy = r.status == 200
    except Exception as e:
        logger.debug("arkfunds health check failed: %s", e)
        healthy = False

    from utils.failure_alert import record_failure, record_success

    if healthy:
        record_success("arkfunds.io")
    else:
        record_failure("arkfunds.io", after_s=10 * 60, detail="health ping failed")
    if healthy != _arkfunds_healthy:
        logger.info(
            "arkfunds.io status changed: %s -> %s",
            "UP" if _arkfunds_healthy else "DOWN",
            "UP" if healthy else "DOWN",
        )
    _arkfunds_healthy = healthy
    return healthy


_tp_cache: dict[tuple[str, str], float] = {}
_TP_CACHE_MAX = 2000


def _tp_cache_set(key: tuple[str, str], price: float) -> None:
    if len(_tp_cache) >= _TP_CACHE_MAX:
        for stale_key in list(_tp_cache)[: _TP_CACHE_MAX // 4]:
            del _tp_cache[stale_key]
    _tp_cache[key] = price


async def _yahoo_chart(
    session: aiohttp.ClientSession, ticker: str, query: str, timeout=T_FAST
) -> dict:
    """Daily chart; {} when Yahoo has no data for the ticker or dates. Raises on other failures."""
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&{query}"
    async with session.get(url, headers=YF_HEADERS, timeout=timeout) as r:
        if r.status in (400, 404):
            return {}
        r.raise_for_status()
        data = await r.json(content_type=None)
    return data["chart"]["result"][0]


def _chart_closes(chart: dict) -> list:
    # Without any session in range Yahoo sends a quote with no "close" and no "timestamp".
    return chart["indicators"]["quote"][0].get("close", []) if chart else []


async def _fetch_historical_close(
    session: aiohttp.ClientSession, ticker: str, date: str
) -> float | None:
    key = (ticker, date)
    if key in _tp_cache:
        return _tp_cache[key]
    # ARK trade dates are US market dates, so anchor the window to ET rather
    # than to whatever zone the host happens to run in.
    dt = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=ET)
    p1 = int(dt.timestamp())
    p2 = p1 + 86400 * 4
    chart = await _yahoo_chart(session, ticker, f"period1={p1}&period2={p2}")
    for c in _chart_closes(chart):
        if c is not None:
            price = round(c, 2)
            _tp_cache_set(key, price)
            return price
    return None


def _warn_failures(what: str, failed: dict, total: int) -> None:
    if failed:
        key, reason = next(iter(failed.items()))
        logger.warning(
            "ARK %s: %d of %d failed, first %s: %s", what, len(failed), total, key, reason
        )


async def _fetch_closes(pairs: Iterable[tuple[str, str]]) -> tuple[dict, bool]:
    """(prices, complete). A pair Yahoo has no close for is absent but does not count as a gap."""
    pairs = [p for p in pairs if p[0] not in _NOT_US_LISTED]
    session = _get_session()
    outcomes = await asyncio.gather(
        *[_fetch_historical_close(session, t, d) for t, d in pairs], return_exceptions=True
    )
    failed = {
        p: f"{type(o).__name__} {o}"
        for p, o in zip(pairs, outcomes)
        if isinstance(o, BaseException)
    }
    _warn_failures("trade price fetch", failed, len(pairs))
    prices = {p: o for p, o in zip(pairs, outcomes) if p not in failed and o is not None}
    return prices, not failed


def _trade_price_pairs(by_etf: dict, dates: list) -> set[tuple[str, str]]:
    return {
        (t["ticker"], t["date"])
        for dates_dict in by_etf.values()
        for date in dates
        for t in dates_dict.get(date, [])
        if t.get("ticker") and t.get("date")
    }


async def _fetch_trade_prices(by_etf: dict, dates: list) -> dict:
    prices, _complete = await _fetch_closes(_trade_price_pairs(by_etf, dates))
    return prices


def _day_of(ts: int) -> str:
    return datetime.fromtimestamp(ts, ET).date().isoformat()


async def _fetch_latest_close(
    session: aiohttp.ClientSession, ticker: str
) -> tuple[float, str] | None:
    chart = await _yahoo_chart(session, ticker, "range=5d")
    for ts, c in reversed(list(zip(chart.get("timestamp", []), _chart_closes(chart)))):
        if c is not None:
            return float(c), _day_of(ts)
    return None


async def fetch_latest_closes(tickers: list[str]) -> dict[str, tuple[float, str]]:
    tickers = [t for t in tickers if t not in _NOT_US_LISTED]
    session = _get_session()
    outcomes = await asyncio.gather(
        *[_fetch_latest_close(session, t) for t in tickers], return_exceptions=True
    )
    failed = {
        t: f"{type(o).__name__} {o}"
        for t, o in zip(tickers, outcomes)
        if isinstance(o, BaseException)
    }
    _warn_failures("latest close fetch", failed, len(tickers))
    return {t: o for t, o in zip(tickers, outcomes) if isinstance(o, tuple)}


async def _estimate_avg_cost(
    ticker: str, held: int, day: str, day_trades: list[dict]
) -> float | None:
    """Moving average cost after `day`; None when the trades (from 2020-09) sum to less than held,
    or when held is unknown. Raises when a source cannot be read."""
    if not held:
        return None
    session = _get_session()
    trades_url = "https://arkfunds.io/api/v2/stock/trades?date_from=2014-01-01&limit=5000&symbol="
    async with _estimate_slots:
        rows = []
        for symbol in filter(None, (ticker, _OLD_TICKERS.get(ticker))):
            async with session.get(trades_url + symbol, headers=YF_HEADERS, timeout=T_SLOW) as r:
                r.raise_for_status()
                rows += (await r.json(content_type=None))["trades"]
        chart = await _yahoo_chart(session, ticker, "range=10y&events=split", timeout=T_SLOW)

    # Trades after `day` would be counted again when the next day is rolled onto this average.
    rows = [t for t in rows if t["date"] <= day]
    if all(t["date"] < day for t in rows):
        rows += day_trades  # cathiesark can list a day before arkfunds does
    closes = {
        _day_of(ts): close
        for ts, close in zip(chart.get("timestamp", []), _chart_closes(chart))
        if close
    }
    # Yahoo closes are split-adjusted, ARK share counts are not.
    splits = [
        (_day_of(s["date"]), s["numerator"] / s["denominator"])
        for s in chart.get("events", {}).get("splits", {}).values()
    ]
    trades = [
        (t["date"], t["direction"].strip().upper() == "SELL", t["shares"] or 0)
        for t in rows
        if t["fund"] in ARK_ETFS
    ]
    net = cost = 0.0
    for day, is_sell, n in sorted(trades):
        n *= math.prod(ratio for split_day, ratio in splits if day < split_day)
        if is_sell:
            cost *= max(0.0, 1 - n / net) if net else 0.0
            net = max(0.0, net - n)
        elif day in closes:
            net += n
            cost += n * closes[day]
    return cost / net if net and net >= held * 0.99 else None


# Total for one batch of averages; stays far below the 180 s ark_loop limit.
_AVG_BUDGET_S = 60
# ticker -> (trade date, shares held, average or None when no source has one)
_avg_store: dict[str, tuple[str, int, float | None]] = {}


def _day_trades(data: dict) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {}
    for by_date in data["by_etf"].values():
        for t in by_date.get(data["dates"][0], []):
            rows.setdefault(t.get("ticker"), []).append(t)
    return rows


def _current_avgs(data: dict) -> dict[str, float]:
    """Stored averages, with this day's trades applied to those from an earlier day. The rolled
    values never go into _avg_store, so no refresh or rebuild can count a trade twice."""
    day, traded = data["dates"][0], _day_trades(data)
    avgs: dict[str, float] = {}
    for ticker, row in data["combined_holdings"].items():
        stored_day, stored_held, avg = _avg_store.get(ticker, ("", 0, None))
        rows = traded.get(ticker, []) if stored_day < day else []
        bought = sum(t.get("shares") or 0 for t in rows if t["direction"] == "BUY")
        before = row["shares"] - bought
        before += sum(t.get("shares") or 0 for t in rows if t["direction"] == "SELL")
        # A count the trades do not explain means a split or a reopened position.
        if not stored_held * 0.7 <= before <= stored_held * 1.4:
            avg = None
        if bought:
            close = data["trade_prices"].get((ticker, day))
            is_new = not stored_held and before < row["shares"] * 0.1
            if close and avg:
                avg = (avg * before + close * bought) / (before + bought)
            else:
                avg = close if is_new else None
        if avg:
            avgs[ticker] = avg
    return avgs


async def _refresh_avgs(tickers: list[str], data: dict) -> bool:
    """Bring _avg_store up to date for this trade date. False when a source failed; those tickers
    keep their previous average instead of switching to stockcircle's different basis."""
    combined, day, traded = data["combined_holdings"], data["dates"][0], _day_trades(data)
    wanted = {t: combined[t]["shares"] for t in tickers if t not in _NOT_US_LISTED}
    todo = {t: held for t, held in wanted.items() if _avg_store.get(t, ())[:2] != (day, held)}
    if not todo:
        return True

    fallback = asyncio.ensure_future(_scrape_stockcircle_avgs())
    estimates = {
        t: asyncio.ensure_future(_estimate_avg_cost(t, held, day, traded.get(t, [])))
        for t, held in todo.items()
    }
    tasks = [fallback, *estimates.values()]
    try:
        await asyncio.wait(tasks, timeout=_AVG_BUDGET_S)
    finally:
        for task in tasks:
            task.cancel()
    known, *outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    if isinstance(known, BaseException):
        known = {}

    failed: dict[str, str] = {}
    for ticker, outcome in zip(estimates, outcomes):
        if isinstance(outcome, BaseException):
            failed[ticker] = f"{type(outcome).__name__} {outcome}"
            continue
        avg = outcome or known.get(ticker) or known.get(_OLD_TICKERS.get(ticker))
        if avg is None and not known:
            failed[ticker] = "no trade history and stockcircle unavailable"
            continue
        _avg_store[ticker] = (day, todo[ticker], avg)
    _warn_failures("average cost lookup", failed, len(todo))

    from utils.failure_alert import record_failure, record_success

    # Against wanted, not todo: a retry of the one ticker that keeps failing is not a dead source.
    if len(failed) == len(wanted):
        ticker, reason = next(iter(failed.items()))
        record_failure("ARK averages", after_s=2 * 60 * 60, detail=f"{ticker} {reason}"[:120])
    else:
        record_success("ARK averages")
    return not failed


def _ark_shape_failure(key: str, etf: str) -> None:
    global _arkfunds_healthy
    from utils.failure_alert import record_failure

    logger.warning("ARK %s response missing '%s' list (%s)", key, key, etf)
    _arkfunds_healthy = False
    record_failure("arkfunds.io", after_s=10 * 60, detail=f"response missing '{key}' list")
    return None


def _normalized_trades(trades: list, etf: str) -> list[dict]:
    rows = []
    for t in trades:
        raw = t.get("direction") if isinstance(t, dict) else None
        direction = raw.strip().upper() if isinstance(raw, str) else ""
        if direction not in ("BUY", "SELL"):
            logger.warning("ARK trade row with unknown direction skipped (%s): %r", etf, raw)
            continue
        rows.append({**t, "direction": direction})
    return rows


async def _fetch_ark_etf_trades(
    session: aiohttp.ClientSession, etf: str, date_from: str
) -> list[dict] | None:
    global _arkfunds_healthy
    url = f"https://arkfunds.io/api/v2/etf/trades?symbol={etf}&date_from={date_from}"
    try:
        async with session.get(url, headers=YF_HEADERS, timeout=T_SLOW) as r:
            if r.status != 200:
                logger.warning("ARK trades fetch bad status (%s): %d", etf, r.status)
                _arkfunds_healthy = False
                return None
            data = await r.json(content_type=None)
            trades = data.get("trades") if isinstance(data, dict) else None
            if not isinstance(trades, list):
                return _ark_shape_failure("trades", etf)
            return _normalized_trades(trades, etf)
    except Exception as e:
        logger.warning("ARK trades fetch failed (%s): %s %s", etf, type(e).__name__, e)
        _arkfunds_healthy = False
        return None


async def _fetch_ark_etf_holdings(
    session: aiohttp.ClientSession, etf: str
) -> dict[str, dict] | None:
    global _arkfunds_healthy
    url = f"https://arkfunds.io/api/v2/etf/holdings?symbol={etf}"
    try:
        async with session.get(url, headers=YF_HEADERS, timeout=T_SLOW) as r:
            if r.status != 200:
                logger.warning("ARK holdings fetch bad status (%s): %d", etf, r.status)
                _arkfunds_healthy = False
                return None
            data = await r.json(content_type=None)
            rows = data.get("holdings") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                return _ark_shape_failure("holdings", etf)
            return {
                h["ticker"]: {
                    "shares": h.get("shares", 0),
                    "market_value": h.get("market_value", 0.0),
                }
                for h in rows
                if isinstance(h, dict) and isinstance(h.get("ticker"), str)
            }
    except Exception as e:
        logger.warning("ARK holdings fetch failed (%s): %s %s", etf, type(e).__name__, e)
        _arkfunds_healthy = False
        return None


def _combined_from_holdings(holdings: dict[str, dict]) -> dict[str, dict]:
    agg: dict[str, dict] = {}
    for etf_holdings in holdings.values():
        for ticker, h in (etf_holdings or {}).items():
            # arkfunds appends an exchange code to some tickers ("SYM UQ").
            row = agg.setdefault(ticker.split(" ")[0], {"market_value": 0.0, "shares": 0})
            row["market_value"] += h.get("market_value") or 0.0
            row["shares"] += h.get("shares") or 0
    ranked = sorted(agg.items(), key=lambda kv: kv[1]["market_value"], reverse=True)
    return {ticker: {"rank": i + 1, **row} for i, (ticker, row) in enumerate(ranked)}


def _refine_shares(combined: dict[str, dict], holdings: dict[str, dict]) -> None:
    # arkfunds has exact counts but can serve a fund's holdings months late, so its sum counts only
    # when it fits the rounded page.
    exact = _combined_from_holdings(holdings)
    for ticker, row in combined.items():
        low, high = row["shares_range"]
        shares = exact.get(ticker, {}).get("shares", 0)
        if low <= shares <= high:
            row["shares"] = shares


async def _fetch_ark_raw(lookback_days: int, date_selector) -> dict:
    failed = {"dates": [], "by_etf": {}, "holdings": {}, "failed": True}
    if not await check_arkfunds_health():
        return failed

    date_from = (datetime.now(KST) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    session = _get_session()
    all_results = await asyncio.gather(
        *[_fetch_ark_etf_trades(session, etf, date_from) for etf in ARK_ETFS],
        *[_fetch_ark_etf_holdings(session, etf) for etf in ARK_ETFS],
    )
    n = len(ARK_ETFS)
    trade_results = all_results[:n]
    holding_results = all_results[n:]
    missing = [
        f"{etf} {kind}"
        for kind, results in (("trades", trade_results), ("holdings", holding_results))
        for etf, res in zip(ARK_ETFS, results)
        if res is None
    ]
    if missing:
        logger.warning("ARK fetch incomplete, no card built: %s", ", ".join(missing))
        return failed
    holdings = dict(zip(ARK_ETFS, holding_results))

    all_trades: list[dict] = []
    for trades in trade_results:
        all_trades.extend(trades)

    if _arkfunds_healthy and lookback_days > 7:
        newest = max((t["date"] for t in all_trades if t.get("date")), default="")
        cutoff = (datetime.now(KST) - timedelta(days=7)).strftime("%Y-%m-%d")
        if newest < cutoff:
            from utils.failure_alert import record_failure

            record_failure(
                "arkfunds.io stale", after_s=60 * 60, detail=f"newest trade {newest or 'none'}"
            )
        else:
            from utils.failure_alert import record_success

            record_success("arkfunds.io stale")

    # arkfunds.io lags 1-2+ days behind cathiesark.com and can skip a day for good (2026-12-18);
    # add only dates arkfunds has no row for.
    # Whole dates only: the sources spell some tickers differently (ETHQ.U vs ETHQ, 2026-12-08).
    extra = await _fetch_cathiesark_trades(session)
    if extra:
        af_dates = {t.get("date") for t in all_trades}
        # The page is the latest ~100 rows, so its oldest date can be cut short.
        page_oldest = min(r["date"] for r in extra)
        candidates = [
            r
            for r in extra
            if r["date"] not in af_dates
            and r["date"] > page_oldest
            and r["date"] >= date_from
            and r["fund"] in ARK_ETFS
        ]
        added = _normalized_trades(candidates, "cathiesark")
        if added:
            all_trades.extend(added)
            logger.info(
                "ARK trades: +%d cathiesark rows (%s)",
                len(added),
                ", ".join(sorted({r["date"] for r in added})),
            )

    if not all_trades:
        return {"dates": [], "by_etf": {}, "holdings": holdings}

    all_dates = sorted({t["date"] for t in all_trades if t.get("date")}, reverse=True)
    dates = date_selector(all_dates)

    by_etf: dict[str, dict[str, list[dict]]] = {}
    for t in all_trades:
        if t.get("date") not in dates:
            continue
        etf = t.get("fund", "?")
        date = t["date"]
        by_etf.setdefault(etf, {}).setdefault(date, []).append(t)

    for etf in by_etf:
        for date in by_etf[etf]:
            by_etf[etf][date].sort(key=lambda x: x.get("etf_percent", 0) or 0, reverse=True)

    return {"dates": dates, "by_etf": by_etf, "holdings": holdings, "seen_dates": all_dates}


_PANEL_TTL_S = 86400
_panel_gen = 0
_raw_cache = TTLKeyCache(_PANEL_TTL_S)
_raw_flight = SingleFlight()
_extended_cache = TTLKeyCache(_PANEL_TTL_S)
_extended_flight = SingleFlight()
_extended_last: tuple[int, dict] | None = None


async def _fetch_ark_raw_cached(lookback_days: int) -> dict:
    key = str(lookback_days)
    cached = _raw_cache.get(key)
    if cached is not None:
        return cached
    gen = _panel_gen

    async def _run() -> dict:
        full = await _fetch_ark_raw(lookback_days, lambda dates: dates)
        if gen == _panel_gen and not full.get("failed") and full.get("dates"):
            _raw_cache.set(key, full)
        return full

    return await _raw_flight.run((key, gen), _run)


def _select_dates(full: dict, selector) -> dict:
    dates = selector(list(full.get("dates", [])))
    keep = set(dates)
    by_etf = {
        etf: {d: list(trades) for d, trades in dates_dict.items() if d in keep}
        for etf, dates_dict in full.get("by_etf", {}).items()
    }
    by_etf = {etf: dd for etf, dd in by_etf.items() if dd}
    view = {"dates": dates, "by_etf": by_etf, "holdings": full.get("holdings", {})}
    if full.get("failed"):
        view["failed"] = True
    return view


async def fetch_ark_extended_trades() -> dict:
    cached = _extended_cache.get("extended")
    if cached is not None:
        return cached
    gen = _panel_gen

    async def _run() -> dict:
        global _extended_last
        full = await _fetch_ark_raw_cached(30)
        result = _select_dates(full, lambda dates: dates[1:])
        result["trade_prices"], priced = await _fetch_closes(
            _trade_price_pairs(result["by_etf"], result["dates"])
        )
        if gen == _panel_gen and not result.get("failed") and result.get("dates"):
            _extended_cache.set("extended", result, ttl=None if priced else 60)
            _extended_last = (gen, result)
        return result

    if _extended_last is not None and _extended_last[0] == gen:
        fire_and_forget(_extended_flight.run(("extended", gen), _run), "ark_extended_refresh")
        return _extended_last[1]
    return await _extended_flight.run(("extended", gen), _run)


# Data with gaps (a failed price, average or holdings page) is refetched this often, not daily.
_GAP_RETRY_S = 600
_avg_flight = SingleFlight()


def _top_tickers(combined: dict) -> list[str]:
    return sorted(combined, key=lambda t: combined[t]["rank"])[:ARK_TOP_ROWS]


async def _rebuild_day(prev: dict | None) -> dict:
    global _panel_gen
    result = await _fetch_ark_raw(lookback_days=14, date_selector=lambda dates: dates[:1])
    if result.get("failed") or not result.get("dates"):
        # Not cached: a failed 20:00 run must not freeze an empty ARK message until the next evening.
        logger.warning("ark trades fetch returned no dates - result not cached")
        return result

    day = result["dates"][0]
    combined = await _fetch_cathiesark_combined_holdings(_get_session())
    from_page = bool(combined)
    # A retry fills gaps; it must not bring back an older day or arkfunds' incomplete share counts.
    if prev is not None and (day < prev["dates"][0] or (prev["from_page"] and not from_page)):
        return prev
    if from_page:
        _refine_shares(combined, result["holdings"])
    else:
        combined = _combined_from_holdings(result["holdings"])
        logger.info(
            "combined holdings rebuilt from arkfunds per-ETF data (%d tickers)", len(combined)
        )
    pairs = _trade_price_pairs(result["by_etf"], [day]) | {(t, day) for t in _top_tickers(combined)}
    result["trade_prices"], priced = await _fetch_closes(pairs)
    result["combined_holdings"] = combined
    result["from_page"] = from_page
    result["avg_costs"] = _current_avgs(result)
    result["avgs_due"] = 0.0
    result["retry_at"] = math.inf if from_page and priced else time.monotonic() + _GAP_RETRY_S

    # A retry that outlived the entry it was meant to repair must not replace a newer one.
    if _ark_trades_cache.get() is not prev:
        return result
    _ark_trades_cache.set(result)
    if prev is None or prev["dates"] != result["dates"]:
        _panel_gen += 1
        _raw_cache.clear()
        _extended_cache.clear()
        _recent_tickers_cache.clear()
    fire_and_forget(warm_ark_panel_data(), "ark_panel_warm")
    return result


async def _latest_day() -> dict:
    cached = _ark_trades_cache.get()
    if cached is not None:
        now = time.monotonic()
        if now >= cached["retry_at"]:
            cached["retry_at"] = now + _GAP_RETRY_S
            fire_and_forget(_rebuild_day(cached), "ark_day_retry")
        return cached

    # Bounded wait for the lock — protects ark_loop from hanging indefinitely if a
    # prior scrape call stalls at the OS/network layer while holding the lock.
    try:
        await asyncio.wait_for(_ark_trades_lock.acquire(), timeout=120)
    except asyncio.TimeoutError:
        logger.warning("fetch_ark_trades: lock acquire timed out after 120s, returning empty")
        return {"dates": [], "by_etf": {}, "holdings": {}}
    try:
        return _ark_trades_cache.get() or await _rebuild_day(None)
    finally:
        _ark_trades_lock.release()


async def _fill_avgs(data: dict) -> None:
    async def _run() -> None:
        complete = await _refresh_avgs(_top_tickers(data["combined_holdings"]), data)
        data["avg_costs"] = _current_avgs(data)
        data["avgs_due"] = math.inf if complete else time.monotonic() + _GAP_RETRY_S

    if time.monotonic() >= data["avgs_due"]:
        await _avg_flight.run(id(data), _run)


def ark_averages_empty() -> bool:
    return not _avg_store


async def wait_for_first_averages(data: dict, timeout: float) -> None:
    if ark_averages_empty():
        try:
            await asyncio.wait_for(_fill_avgs(data), timeout)
        except TimeoutError:
            logger.warning("ARK averages not ready after %.0fs", timeout)


async def fetch_ark_trades(*, wait_averages: bool = True) -> dict:
    """Latest trade day. Averages come from the last run and refresh in the background; only a
    caller that has none at all (first use after a restart) waits, unless wait_averages is False."""
    data = await _latest_day()
    if data.get("dates") and time.monotonic() >= data["avgs_due"]:
        if wait_averages and ark_averages_empty():
            await _fill_avgs(data)
        else:
            fire_and_forget(_fill_avgs(data), "ark_averages")
    return data


_ranking_flight = SingleFlight()
_ranking_last: tuple[dict, dict, float] | None = None


async def fetch_ark_ranking() -> dict:
    data = await fetch_ark_trades()
    if not data.get("dates"):
        return data

    async def _run() -> dict:
        global _ranking_last
        await _fill_avgs(data)
        combined, day = data["combined_holdings"], data["dates"][0]
        rest = [t for t in combined if combined[t]["rank"] > ARK_TOP_ROWS]
        (prices, priced), averaged = await asyncio.gather(
            _fetch_closes({(t, day) for t in rest}), _refresh_avgs(rest, data)
        )
        result = {**data, "trade_prices": data["trade_prices"] | prices}
        result["avg_costs"] = _current_avgs(result)
        complete = priced and averaged and data["avgs_due"] == math.inf
        retry_at = math.inf if complete else time.monotonic() + _GAP_RETRY_S
        _ranking_last = (data, result, retry_at)
        return result

    last = _ranking_last
    if last is not None and last[0] is data:
        if time.monotonic() >= last[2]:
            fire_and_forget(_ranking_flight.run(id(data), _run), "ark_ranking_retry")
        return last[1]
    return await _ranking_flight.run(id(data), _run)


_recent_tickers_cache = TTLKeyCache(_PANEL_TTL_S)
_recent_tickers_flight = SingleFlight()


async def fetch_ark_recent_tickers(lookback_days: int = 30) -> list[tuple[str, str]]:
    key = str(lookback_days)
    cached = _recent_tickers_cache.get(key)
    if cached is not None:
        return cached
    gen = _panel_gen

    async def _run() -> list[tuple[str, str]]:
        tickers = await _fetch_ark_recent_tickers_uncached(lookback_days)
        if gen == _panel_gen and tickers:
            _recent_tickers_cache.set(key, tickers)
        return tickers

    return await _recent_tickers_flight.run((key, gen), _run)


def stored_ark_recent_tickers(lookback_days: int = 30) -> list[tuple[str, str]] | None:
    return _recent_tickers_cache.get(str(lookback_days))


async def warm_ark_panel_data() -> None:
    results = await asyncio.gather(
        fetch_ark_recent_tickers(),
        fetch_ark_extended_trades(),
        fetch_ark_ranking(),
        return_exceptions=True,
    )
    for r in results:
        if isinstance(r, Exception):
            logger.warning("ark panel warm failed: %s %s", type(r).__name__, r)


async def _fetch_ark_recent_tickers_uncached(lookback_days: int) -> list[tuple[str, str]]:
    result = await _fetch_ark_raw_cached(lookback_days)
    latest: dict[str, str] = {}
    for etf, dates_dict in result.get("by_etf", {}).items():
        for date, trades in dates_dict.items():
            for t in trades:
                tkr = (t.get("ticker") or "").upper()
                if not tkr:
                    continue
                if tkr not in latest or date > latest[tkr]:
                    latest[tkr] = date
    sorted_tickers = sorted(latest.items(), key=lambda x: x[1], reverse=True)
    return sorted_tickers[:25]


async def fetch_ark_ticker_trades(ticker: str, lookback_days: int = 30) -> list[dict] | None:
    ticker = ticker.upper()
    result = await _fetch_ark_raw_cached(lookback_days)
    if result.get("failed"):
        return None
    all_trades: list[dict] = []
    for etf, dates_dict in result.get("by_etf", {}).items():
        for date, trades in dates_dict.items():
            for t in trades:
                if (t.get("ticker") or "").upper() == ticker:
                    all_trades.append({**t, "_etf": etf})
    all_trades.sort(key=lambda x: x.get("date", ""), reverse=True)

    prices, _complete = await _fetch_closes({(ticker, t["date"]) for t in all_trades})
    for t in all_trades:
        t["_price"] = prices.get((ticker, t["date"]))

    return all_trades
