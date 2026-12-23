import asyncio
import logging
import math
import time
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
    _scrape_stockcircle_top,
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


async def _fetch_historical_close(
    session: aiohttp.ClientSession, ticker: str, date: str
) -> float | None:
    key = (ticker, date)
    if key in _tp_cache:
        return _tp_cache[key]
    try:
        # ARK trade dates are US market dates, so anchor the window to ET rather
        # than to whatever zone the host happens to run in.
        dt = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=ET)
        p1 = int(dt.timestamp())
        p2 = p1 + 86400 * 4
        url = (
            f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
            f"?interval=1d&period1={p1}&period2={p2}"
        )
        async with session.get(url, headers=YF_HEADERS, timeout=T_FAST) as r:
            data = await r.json(content_type=None)
            closes = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
            for c in closes:
                if c is not None:
                    price = round(c, 2)
                    _tp_cache_set(key, price)
                    return price
    except Exception as e:
        logger.debug("YF trade price fetch failed for %s: %s", key, e)
    return None


def _trade_price_pairs(by_etf: dict, dates: list) -> set[tuple[str, str]]:
    return {
        (t["ticker"], t["date"])
        for dates_dict in by_etf.values()
        for date in dates
        for t in dates_dict.get(date, [])
        if t.get("ticker") and t.get("date")
    }


async def _fetch_trade_prices(by_etf: dict, dates: list, held: tuple[str, ...] = ()) -> dict:
    pairs = _trade_price_pairs(by_etf, dates) | {(t, d) for t in held for d in dates}
    if not pairs:
        return {}

    async def _one(session, ticker, date):
        price = await _fetch_historical_close(session, ticker, date)
        return (ticker, date), price

    session = _get_session()
    outcomes = await asyncio.gather(
        *[_one(session, t, d) for t, d in pairs], return_exceptions=True
    )

    return {k: v for o in outcomes if isinstance(o, tuple) for k, v in [o] if v is not None}


async def _fetch_latest_close(
    session: aiohttp.ClientSession, ticker: str
) -> tuple[float, str] | None:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=5d"
    try:
        async with session.get(url, headers=YF_HEADERS, timeout=T_FAST) as r:
            data = await r.json(content_type=None)
            result = data["chart"]["result"][0]
            closes = result["indicators"]["quote"][0]["close"]
            for ts, c in reversed(list(zip(result["timestamp"], closes))):
                if c is not None:
                    return float(c), datetime.fromtimestamp(ts, ET).date().isoformat()
    except Exception as e:
        logger.debug("YF latest close fetch failed for %s: %s", ticker, e)
    return None


async def fetch_latest_closes(tickers: list[str]) -> dict[str, tuple[float, str]]:
    if not tickers:
        return {}
    session = _get_session()
    outcomes = await asyncio.gather(
        *[_fetch_latest_close(session, t) for t in tickers], return_exceptions=True
    )
    return {t: o for t, o in zip(tickers, outcomes) if isinstance(o, tuple)}


async def _estimate_avg_cost(ticker: str, held: int) -> float | None:
    """Moving average cost at the close; None when the trades (from 2020-09) sum to less than held."""
    session = _get_session()
    trades_url = "https://arkfunds.io/api/v2/stock/trades?date_from=2014-01-01&limit=5000&symbol="
    chart_url = (
        f"https://query2.finance.yahoo.com/v8/finance/chart/{ticker}"
        "?interval=1d&range=10y&events=split"
    )
    try:
        async with _estimate_slots:
            rows = []
            for symbol in filter(None, (ticker, _OLD_TICKERS.get(ticker))):
                async with session.get(
                    trades_url + symbol, headers=YF_HEADERS, timeout=T_SLOW
                ) as r:
                    r.raise_for_status()
                    rows += (await r.json(content_type=None))["trades"]
            async with session.get(chart_url, headers=YF_HEADERS, timeout=T_SLOW) as r:
                chart = (await r.json(content_type=None))["chart"]["result"][0]
        rows = [t for t in rows if t["fund"] in ARK_ETFS]

        def day_of(ts: int) -> str:
            return datetime.fromtimestamp(ts, ET).date().isoformat()

        closes = {
            day_of(ts): close
            for ts, close in zip(chart["timestamp"], chart["indicators"]["quote"][0]["close"])
            if close
        }
        # Yahoo closes are split-adjusted, ARK share counts are not.
        splits = [
            (day_of(s["date"]), s["numerator"] / s["denominator"])
            for s in chart.get("events", {}).get("splits", {}).values()
        ]
        trades = [
            (t["date"], t["direction"].strip().upper() == "SELL", t["shares"] or 0) for t in rows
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
    except Exception as e:
        logger.warning("ARK average estimate failed (%s): %s %s", ticker, type(e).__name__, e)
        return None


async def _avg_costs(known: dict, top: tuple[str, ...], combined: dict) -> dict[str, float]:
    avg = dict(known)
    for ticker, listed_as in _OLD_TICKERS.items():
        if listed_as in avg:
            avg.setdefault(ticker, avg[listed_as])
    held = [combined[t].get("shares", 0) for t in top]
    estimates = await asyncio.gather(*map(_estimate_avg_cost, top, held))
    return avg | {t: price for t, price in zip(top, estimates) if price}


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
                    "weight": h.get("weight", 0.0),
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
    agg: dict[str, float] = {}
    for etf_holdings in holdings.values():
        for ticker, h in (etf_holdings or {}).items():
            agg[ticker] = agg.get(ticker, 0.0) + (h.get("market_value") or 0.0)
    ranked = sorted(agg.items(), key=lambda kv: kv[1], reverse=True)
    return {ticker: {"rank": i + 1, "market_value": mv} for i, (ticker, mv) in enumerate(ranked)}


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

    # arkfunds.io lags 1-2+ days behind cathiesark.com; add only dates arkfunds has no row for.
    # Whole dates only: the sources spell some tickers differently (ETHQ.U vs ETHQ, 2026-12-08).
    extra = await _fetch_cathiesark_trades(session)
    if extra:
        af_newest = max((t["date"] for t in all_trades if t.get("date")), default="")
        # The page is the latest ~100 rows, so its oldest date can be cut short.
        page_oldest = min(r["date"] for r in extra)
        candidates = [
            r
            for r in extra
            if r["date"] > af_newest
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

    return {"dates": dates, "by_etf": by_etf, "holdings": holdings}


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
        result["trade_prices"] = await _fetch_trade_prices(
            result.get("by_etf", {}), result.get("dates", [])
        )
        pair_count = len(_trade_price_pairs(result.get("by_etf", {}), result.get("dates", [])))
        priced_fully = len(result["trade_prices"]) >= pair_count
        if gen == _panel_gen and not result.get("failed") and result.get("dates"):
            # A pair Yahoo never prices (delisted, OTC) must not force a refetch on every press.
            _extended_cache.set("extended", result, ttl=None if priced_fully else 60)
            _extended_last = (gen, result)
        return result

    if _extended_last is not None and _extended_last[0] == gen:
        fire_and_forget(_extended_flight.run(("extended", gen), _run), "ark_extended_refresh")
        return _extended_last[1]
    return await _extended_flight.run(("extended", gen), _run)


async def fetch_ark_trades() -> dict:
    global _panel_gen
    cached = _ark_trades_cache.get()
    if cached is not None:
        return cached

    # Bounded wait for the lock — protects ark_loop from hanging indefinitely if a
    # prior scrape call stalls at the OS/network layer while holding the lock.
    try:
        await asyncio.wait_for(_ark_trades_lock.acquire(), timeout=120)
    except asyncio.TimeoutError:
        logger.warning("fetch_ark_trades: lock acquire timed out after 120s, returning empty")
        return {"dates": [], "by_etf": {}, "holdings": {}}

    try:
        cached = _ark_trades_cache.get()
        if cached is not None:
            return cached

        result = await _fetch_ark_raw(
            lookback_days=14,
            date_selector=lambda dates: dates[:1],
        )
        sc, combined = await asyncio.gather(
            _scrape_stockcircle_top(),
            _fetch_cathiesark_combined_holdings(_get_session()),
        )
        if not combined:
            combined = _combined_from_holdings(result.get("holdings", {}))
            if combined:
                logger.info(
                    "combined holdings rebuilt from arkfunds per-ETF data (%d tickers)",
                    len(combined),
                )
        result["combined_holdings"] = combined
        top = tuple(sorted(combined, key=lambda t: combined[t]["rank"])[:ARK_TOP_ROWS])
        result["trade_prices"], result["avg_costs"] = await asyncio.gather(
            _fetch_trade_prices(result.get("by_etf", {}), result.get("dates", []), top),
            _avg_costs(sc.get("avg", {}), top, combined),
        )
        if result.get("dates"):
            _ark_trades_cache.set(result)
            _panel_gen += 1
            _raw_cache.clear()
            _extended_cache.clear()
            _recent_tickers_cache.clear()
            fire_and_forget(warm_ark_panel_data(), "ark_panel_warm")
        else:
            # No dates means the scrape came back empty; skip the cache write so a
            # failed 20:00 run does not freeze an empty ARK message until the next evening.
            logger.warning("ark trades fetch returned no dates - result not cached")
        return result
    finally:
        _ark_trades_lock.release()


_ranking_flight = SingleFlight()
_ranking_last: tuple[int, dict] | None = None


async def fetch_ark_ranking() -> dict:
    data = await fetch_ark_trades()
    gen = _panel_gen
    if _ranking_last is not None and _ranking_last[0] == gen:
        return _ranking_last[1]

    async def _run() -> dict:
        global _ranking_last
        combined = data.get("combined_holdings", {})
        rest = tuple(t for t in combined if combined[t]["rank"] > ARK_TOP_ROWS)
        prices, avg = await asyncio.gather(
            _fetch_trade_prices({}, data.get("dates", []), rest),
            _avg_costs(data.get("avg_costs", {}), rest, combined),
        )
        result = {
            **data,
            "trade_prices": data.get("trade_prices", {}) | prices,
            "avg_costs": avg,
        }
        if gen == _panel_gen and result.get("dates"):
            _ranking_last = (gen, result)
        return result

    return await _ranking_flight.run(gen, _run)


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

    pairs = list({(ticker, t["date"]) for t in all_trades if t.get("date")})
    if pairs:
        session = _get_session()
        outcomes = await asyncio.gather(
            *[_fetch_historical_close(session, tkr, d) for tkr, d in pairs],
            return_exceptions=True,
        )
        price_map: dict[tuple[str, str], float] = {}
        for (tkr, d), outcome in zip(pairs, outcomes):
            if isinstance(outcome, float):
                price_map[(tkr, d)] = outcome
        for t in all_trades:
            t["_price"] = price_map.get((ticker, t.get("date")))

    return all_trades
