import asyncio
import logging
import math
import re
import time
from datetime import datetime, timedelta
from urllib.parse import quote as url_quote

import aiohttp

from config import (
    BOK_RATE,
    COINGECKO_IDS,
    ET,
    FED_RATE,
    KST,
    MARKET_YF_SYMBOLS,
    REER_COUNTRIES,
    YF_HEADERS,
)
from utils import failure_alert
from utils.cache import SingleFlight
from utils.contracts import CoinQuote, MarketQuote
from utils.database import get_db
from utils.exchange import fetch_exrate
from utils.http_session import T_FAST, get_session
from utils.result_utils import none_if_exc
from utils.tasks import fire_and_forget
from utils.market_kis import fetch_kis_indices, fetch_investor_trends
from utils.market_rates import (
    _fetch_bok_rate_from_web,
    _fetch_fed_rate_from_fomc,
    _last_recorded_rate,
)

logger = logging.getLogger(__name__)


# market_subscribers.mode: "all" | "kr" | "us"


def add_market_subscriber(user_id: int, mode: str = "all") -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO market_subscribers (user_id, mode) VALUES (?, ?)"
            " ON CONFLICT(user_id) DO UPDATE SET mode = excluded.mode",
            (user_id, mode),
        )


def remove_market_subscriber(user_id: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM market_subscribers WHERE user_id = ?", (user_id,))


def get_market_subscribers_for_time(time_type: str) -> list:
    """time_type: 'kr' or 'us' — returns user_id list subscribed to that time slot."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT user_id FROM market_subscribers WHERE mode = 'all' OR mode = ?",
            (time_type,),
        ).fetchall()
    return [row["user_id"] for row in rows]


def get_market_subscriber_mode(user_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT mode FROM market_subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["mode"] if row else None


_COINGECKO_IDS = COINGECKO_IDS

from utils.cache import TTLCache

_coin_cache = TTLCache(ttl=60)
# A dead CoinGecko must not pin old crypto prices into a briefing; older reads show N/A.
_COIN_STALE_MAX_AGE = 3600


async def fetch_coin_data() -> dict[str, CoinQuote]:
    """CoinGecko price, change%, market cap and rank.
    change_pct is None when the API omits the 24h move (renders as N/A, not 0.00%).
    """
    cached = _coin_cache.get()
    if cached is not None:
        return cached

    ids = ",".join(_COINGECKO_IDS.values())
    url = f"https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&ids={ids}"
    from utils.failure_alert import record_failure, record_success

    try:
        session = get_session()
        async with session.get(url) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            id_to_sym = {v: k for k, v in _COINGECKO_IDS.items()}
            result = {
                id_to_sym[item["id"]]: {
                    "price": item.get("current_price"),
                    "change_pct": item.get("price_change_percentage_24h"),
                    "rank": item.get("market_cap_rank"),
                    "marketcap": item.get("market_cap"),
                }
                for item in data
                if item.get("id") in id_to_sym
            }
            _coin_cache.set(result)
            # A 200 whose rows lost their ids or price field is not a healthy fetch.
            btc_price = (result.get("BTC-USD") or {}).get("price")
            if isinstance(btc_price, (int, float)) and not isinstance(btc_price, bool):
                record_success("CoinGecko (market)")
            else:
                record_failure("CoinGecko (market)", after_s=20 * 60, detail="no numeric BTC price")
            return result
    except Exception as e:
        logger.warning("CoinGecko fetch failed: %s %s", type(e).__name__, e)
        record_failure(
            "CoinGecko (market)", after_s=20 * 60, detail=f"{type(e).__name__}: {e}"[:120]
        )
        return _coin_cache.get_stale(max_age=_COIN_STALE_MAX_AGE) or {}


_YF_SYMBOLS = MARKET_YF_SYMBOLS


def _yf_previous_close(chart_result: dict) -> float | None:
    """Prior close from the series; meta.previousClose/chartPreviousClose invert the move's sign."""
    quote = chart_result.get("indicators", {}).get("quote") or []
    closes = (quote[0].get("close") if quote else None) or []
    meta = chart_result.get("meta", {})
    stamps = chart_result.get("timestamp") or []
    price_time = meta.get("regularMarketTime")
    if isinstance(price_time, int) and len(stamps) == len(closes):
        # Pre-open, the quote is still the prior session's close (2026-11-05/06 09:00
        # cards showed the move against two sessions back), so anchor on its date.
        offset = meta.get("gmtoffset") or 0
        # CME's session for date D+1 opens 18:00 ET on D, while Yahoo stamps the bar 00:00 ET D+1.
        roll = 6 * 3600 if meta.get("instrumentType") == "FUTURE" else 0
        price_day = (price_time + offset + roll) // 86400
        # The live futures bar is stamped with the quote time (2026-11-09 Mon 09:00 KST:
        # Sun 19:04 ET), so it needs the same roll or it counts as the previous session.
        before = [i for i, t in enumerate(stamps) if (t + offset + roll) // 86400 < price_day]
        if not before:
            return None
        base = before[-1]
        price = meta.get("regularMarketPrice")
        last = closes[base]
        if roll and base == len(stamps) - 1 and last is not None and price is not None:
            # Right after the 18:00 ET open Yahoo has no bar for the new session yet, so the
            # last bar is the settled prior session (2026-11-26 09:00 KST: 83.98 vs live 84.06).
            # Only a last close equal to the live price means the quote sits in it
            # (2026-11-11..18 cards showed 0.00%); then compare with the bar before.
            if math.isclose(last, price, rel_tol=1e-6):
                if len(before) < 2:
                    return None
                base = before[-2]
        prev = closes[base]
        return prev if prev else None
    valid = [c for c in closes if c is not None]
    if len(valid) < 2:
        return None
    prev = valid[-2]
    return prev if prev else None


_FUTURES_MONTH_CODES = dict(
    zip(
        ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"),
        "FGHJKMNQUVXZ",
    )
)


def _front_contract_symbol(symbol: str, meta: dict) -> str | None:
    """Explicit contract behind a continuous future, e.g. CL=F "Crude Oil Dec 26" -> CLZ26.NYM."""
    parts = (meta.get("shortName") or "").split()
    exchange = meta.get("exchangeName")
    if not symbol.endswith("=F") or len(parts) < 2 or not exchange:
        return None
    code, yy = _FUTURES_MONTH_CODES.get(parts[-2]), parts[-1]
    if not code or len(yy) != 2 or not yy.isdigit():
        return None
    return f"{symbol[:-2]}{code}{yy}.{exchange}"


async def _contract_quote(
    session: aiohttp.ClientSession, contract: str
) -> tuple[float | None, float | None]:
    # The continuous series splices the old contract's closes in on roll day (2026-10-21
    # CL=F: -4.56% shown, -0.68% on CLZ26), so price and base come from the contract itself.
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{url_quote(contract, safe='-.')}?interval=1d&range=5d"
    # Per root (CLZ26.NYM -> CL): the month code changes every roll.
    source = f"YF futures {contract.split('.')[0][:-3]}"
    try:
        async with session.get(url, headers=YF_HEADERS) as r:
            r.raise_for_status()
            result = (await r.json(content_type=None)).get("chart", {}).get("result", [])
        if not result:
            failure_alert.record_failure(source, after_s=24 * 3600, detail=contract)
            return None, None
        failure_alert.record_success(source)
        return result[0].get("meta", {}).get("regularMarketPrice"), _yf_previous_close(result[0])
    except Exception as e:
        logger.warning("YF contract fetch failed (%s): %s %s", contract, type(e).__name__, e)
        failure_alert.record_failure(source, after_s=24 * 3600, detail=contract)
        return None, None


async def _fetch_yf(session: aiohttp.ClientSession, symbol: str) -> MarketQuote | None:
    encoded = url_quote(symbol, safe="-.")
    # range=5d, not 2d: a 2-day window on a Monday morning holds only one bar
    # before the US open, leaving no previous close to compare against.
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{encoded}?interval=1d&range=5d"
    try:
        async with session.get(url, headers=YF_HEADERS) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            result = data.get("chart", {}).get("result", [])
            if not result:
                return None
            meta = result[0].get("meta", {})
            price = meta.get("regularMarketPrice")
            if price is None:
                return None
            prev = None
            contract = _front_contract_symbol(symbol, meta)
            if contract:
                # Price and base from one contract, so a roll mid-update cannot mix two contracts.
                contract_price, prev = await _contract_quote(session, contract)
                if prev is not None and contract_price is not None:
                    price = contract_price
            if prev is None:
                prev = _yf_previous_close(result[0])
            change_pct = ((price - prev) / prev * 100) if prev else None
            quote: MarketQuote = {"price": price, "change_pct": change_pct}
            if isinstance(meta.get("regularMarketTime"), int):
                quote["time"] = meta["regularMarketTime"]
            return quote
    except Exception as e:
        logger.warning("YF fetch failed (%s): %s %s", symbol, type(e).__name__, e)
        return None


async def fetch_yf_history(
    symbol: str, range_str: str = "3mo", interval: str = "1d"
) -> dict | None:
    """Yahoo Finance price history. Returns {'timestamps': [...], 'closes': [...], 'currency': str} or None."""
    encoded = url_quote(symbol, safe="-.")
    url = (
        f"https://query2.finance.yahoo.com/v8/finance/chart/{encoded}"
        f"?interval={interval}&range={range_str}"
    )
    try:
        session = get_session()
        async with session.get(url, headers=YF_HEADERS) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
            result = data.get("chart", {}).get("result", [])
            if not result:
                return None
            r0 = result[0]
            timestamps = r0.get("timestamp", [])
            _quote = r0.get("indicators", {}).get("quote", [])
            closes = _quote[0].get("close", []) if _quote else []
            currency = r0.get("meta", {}).get("currency", "")
            pairs = [(t, c) for t, c in zip(timestamps, closes) if c is not None]
            if not pairs:
                return None
            ts, cs = zip(*pairs)
            return {"timestamps": list(ts), "closes": list(cs), "currency": currency}
    except Exception as e:
        logger.warning("YF history fetch failed (%s): %s %s", symbol, type(e).__name__, e)
        return None


_REER_COUNTRIES = REER_COUNTRIES
_BIS_REER_BASE = "https://stats.bis.org/api/v1/data/BIS,WS_EER,1.0/M.R.B."
_BIS_REER_PARAMS = "?detail=dataonly&lastNObservations=2"
_reer_cache = TTLCache(ttl=86400)  # 24 hours — monthly data
# REER is a monthly series, so a week-old stale read is still the right month;
# beyond that the section is dropped rather than shown as current.
_REER_STALE_MAX_AGE = 7 * 86400


async def fetch_reer() -> dict[str, tuple[float, float | None, str]]:
    """BIS broad-basket REER (2020=100) as {country: (current, prev_or_None, period)}.
    Cached data or {} on failure.
    """
    cached = _reer_cache.get()
    if cached is not None:
        return cached

    async def _fetch_one(country: str) -> tuple[str, float, float | None, str] | None:
        url = _BIS_REER_BASE + country + _BIS_REER_PARAMS
        try:
            session = get_session()
            async with session.get(url, timeout=T_FAST) as r:
                r.raise_for_status()
                text = await r.text()
            obs = re.findall(r'TIME_PERIOD="([^"]+)"[^/]*OBS_VALUE="([^"]+)"', text)
            if not obs:
                return None
            obs.sort(key=lambda x: x[0])
            period, cur_val = obs[-1][0], float(obs[-1][1])
            prev_val = float(obs[-2][1]) if len(obs) >= 2 else None
            return country, cur_val, prev_val, period
        except Exception as e:
            logger.warning("REER fetch failed (%s): %s %s", country, type(e).__name__, e)
            return None

    from utils.failure_alert import record_failure, record_success

    try:
        results = await asyncio.gather(*[_fetch_one(c) for c in _REER_COUNTRIES])
    except Exception as e:
        logger.warning("REER gather failed: %s %s", type(e).__name__, e)
        results = []

    latest = {c: (v, pv, p) for r in results if r for c, v, pv, p in [r]}
    if latest:
        _reer_cache.set(latest)
        record_success("BIS REER")
        return latest

    record_failure("BIS REER", after_s=20 * 60, detail="no country returned an observation")
    return _reer_cache.get_stale(max_age=_REER_STALE_MAX_AGE) or {}


async def _fetch_yf_all() -> list:
    session = get_session()
    results = await asyncio.gather(*[_fetch_yf(session, sym) for sym in _YF_SYMBOLS])

    # Escalate to the operator only when the whole YF batch is down (all-None);
    # a single flaky symbol is routine and reset by the next good fetch.
    from utils.failure_alert import record_failure, record_success

    if results and all(r is None for r in results):
        record_failure(
            "Yahoo Finance",
            after_s=20 * 60,
            detail=f"all {len(results)} symbols returned no data",
        )
    else:
        record_success("Yahoo Finance")
        for sym, quote in zip(_YF_SYMBOLS, results):
            if quote is None:
                record_failure(f"YF {sym}", after_s=6 * 3600, detail="no quote")
            else:
                record_success(f"YF {sym}")
    return results


# Yahoo is 15-minute delayed, so at the KR/US open it can still show the
# previous session's close while KIS is already live; a normal gap-open alone
# can clear a couple percent, so the band must be wide enough to absorb that
# while still catching a genuinely broken/stale feed.
_INDEX_DIVERGENCE_BAND = 0.05


def index_quotes_disagree(kis: MarketQuote, yf: "MarketQuote | None") -> bool:
    """True when a KIS quote's price differs from the Yahoo quote's by more than
    _INDEX_DIVERGENCE_BAND. Returns False when either price is missing or zero.
    """
    if not yf:
        return False
    kis_price = kis.get("price")
    yf_price = yf.get("price")
    if kis_price is None or yf_price is None or not kis_price:
        return False
    return abs(kis_price - yf_price) / kis_price > _INDEX_DIVERGENCE_BAND


def _yf_quote_from_prior_day(yf: MarketQuote, tz=KST) -> bool:
    """Yahoo can serve the prior close well past the open (KRX 2026-11-06 ~09:25, NASDAQ 11-23)."""
    ts = yf.get("time")
    if ts is None:
        return False
    return datetime.fromtimestamp(ts, tz).date() < datetime.now(tz).date()


def _kis_pre_open_reset(kis: MarketQuote, yf: "MarketQuote | None") -> bool:
    """KIS zeroes the move before the KRX open (2026-11-03) while Yahoo keeps the last one."""
    yf_pct, yf_price, kis_price = (
        (yf or {}).get("change_pct"),
        (yf or {}).get("price"),
        kis.get("price"),
    )
    if kis.get("change_pct") != 0 or not yf_pct or not yf_price or not kis_price:
        return False
    return abs(kis_price - yf_price) / kis_price < 0.001


_MARKET_TTL_S = 60
_market_cache = TTLCache(_MARKET_TTL_S)
_market_flight = SingleFlight()

# Indices whose card price comes from KIS; Yahoo's history lags them after the close.
_KIS_PINNED_SYMBOLS = frozenset({"^KS11", "^KQ11"})
# Older quotes may predate the close (a 15-min-stale card at 15:31 holds an intraday price).
_PINNED_QUOTE_MAX_AGE_SEC = 300


def cached_market_quote(symbol: str) -> dict | None:
    """The symbol's quote from a market snapshot under 5 min old; never fetches."""
    cached = _market_cache.get_stale(max_age=_PINNED_QUOTE_MAX_AGE_SEC)
    return ((cached or {}).get("yf") or {}).get(symbol)


def pin_history_to_quote(
    symbol: str, history: dict, quote: dict | None, interval: str = "1d"
) -> None:
    """End a KIS index chart at the card's price: overwrite the last bar of the same session, or append a point when the quote's session is newer.
    Right after the KOSPI close Yahoo's bar still holds a pre-auction tick (2026-12-18: 5,117.82 vs close 5,150.48).
    """
    if symbol not in _KIS_PINNED_SYMBOLS or not quote:
        return
    if quote.get("prior_close") and not quote.get("time"):
        return  # session unknown
    price = quote.get("price")
    ts, closes = history.get("timestamps"), history.get("closes")
    if not price or not ts or not closes:
        return
    session = datetime.fromtimestamp(quote.get("time") or time.time(), KST).date()
    bar_day = datetime.fromtimestamp(ts[-1], KST).date()
    span = 7 if interval == "1wk" else 1  # a week bar spans 7 days
    if session < bar_day:
        return
    if session >= bar_day + timedelta(days=span):
        # Yahoo has no bar for this session yet, or the stored history predates it (stale up to a day).
        history["timestamps"] = [*ts, quote.get("time") or time.time()]
        history["closes"] = [*closes, price]
        return
    if abs(closes[-1] - price) >= 0.005:  # Yahoo floats (5150.47998) vs KIS 2-dp prices
        logger.info("chart %s: pin last close %.2f -> %.2f", symbol, closes[-1], price)
        closes[-1] = price


async def fetch_market_data(*, fresh: bool = False, max_stale_s: float | None = None) -> dict:
    """Market snapshot; fresh=False may return a result under 60 s old. Scheduled sends pass fresh=True.
    max_stale_s: serve a stored snapshot up to that old at once, refreshing in the background past the TTL.
    """
    if not fresh:
        cached = _market_cache.get()
        if cached is not None:
            return cached
        if max_stale_s is not None:
            stale = _market_cache.get_stale(max_age=max_stale_s)
            if stale is not None:
                fire_and_forget(
                    _market_flight.run("market", _fetch_market_data_uncached), "market_refresh"
                )
                return stale
    # A scheduled send must not join a fetch a panel user started before its slot.
    return await _market_flight.run("fresh" if fresh else "market", _fetch_market_data_uncached)


async def _fetch_market_data_uncached() -> dict:
    started = time.monotonic()
    (yf_results, inner_results) = await asyncio.gather(
        _fetch_yf_all(),
        asyncio.gather(
            _fetch_fed_rate_from_fomc(),
            _fetch_bok_rate_from_web(),
            fetch_coin_data(),
            fetch_investor_trends(),
            fetch_kis_indices(),
            fetch_exrate(),
            fetch_reer(),
            return_exceptions=True,
        ),
    )

    _names = ["fed", "bok", "coin_data", "investors", "kis_indices", "exrate", "reer"]
    for name, val in zip(_names, inner_results):
        if isinstance(val, Exception):
            logger.warning(
                "fetch_market_data subtask failed (%s): %s %s",
                name,
                type(val).__name__,
                val,
            )
    fed_tuple, bok_tuple, coin_data, investors, kis_indices, exrate, reer = [
        none_if_exc(v) for v in inner_results
    ]

    # Fallback is a dateless 2-tuple, which the card renders as stale: the last rate
    # rate_alert_loop recorded, else the config constant.
    if fed_tuple is None:
        fed = _last_recorded_rate("fed") or FED_RATE
        fed_tuple = (fed, fed)
    if bok_tuple is None:
        bok = _last_recorded_rate("bok") or BOK_RATE
        bok_tuple = (bok, bok)

    if not coin_data:
        coin_data = {}
    if not isinstance(investors, dict):
        investors = {}  # normalize None (subtask raised) to {} so callers need one guard

    # Replace YF results with KIS real-time index (keep YF if KIS fails)
    yf_dict: dict[str, MarketQuote | None] = dict(zip(_YF_SYMBOLS, yf_results))
    if isinstance(kis_indices, dict):
        # Aggregated once per pass, not per symbol: record_failure/record_success
        # reset each other's streak, so a per-symbol call would reset it every pass.
        compared = 0
        mismatched: list[str] = []
        for sym, kis_q in kis_indices.items():
            yf_q = yf_dict.get(sym)
            if yf_q is None or yf_q.get("price") is None or kis_q.get("price") is None:
                continue
            if _yf_quote_from_prior_day(yf_q):
                continue
            compared += 1
            if index_quotes_disagree(kis_q, yf_q):
                kis_price, yf_price = kis_q.get("price"), yf_q.get("price")
                logger.warning(
                    "KIS/YF index divergence: %s KIS %.2f vs YF %.2f (%.1f%% gap)",
                    sym,
                    kis_price,
                    yf_price,
                    abs(kis_price - yf_price) / kis_price * 100,
                )
                mismatched.append(f"{sym}: KIS {kis_price} vs YF {yf_price}")

        if mismatched:
            failure_alert.record_failure(
                "KIS/YF index divergence",
                after_s=10 * 60,
                detail=", ".join(mismatched)[:120],
            )
        elif compared:
            failure_alert.record_success("KIS/YF index divergence")

        # KIS still wins the override — the cross-check only logs/alerts.
        for sym, quote in kis_indices.items():
            merged = dict(quote)
            yf_q = yf_dict.get(sym) or {}
            if _kis_pre_open_reset(merged, yf_q):
                merged["change_pct"] = yf_q.get("change_pct")
                # A session that closed flat also reads as a 0.00% reset; only a
                # prior-day Yahoo quote proves the price is the last session's.
                if _yf_quote_from_prior_day(yf_q):
                    merged["prior_close"] = True
            elif merged.get("change_pct") is None:
                # KIS omitted the move; keep yfinance's.
                merged["change_pct"] = yf_q.get("change_pct")
            yf_price, kis_price = yf_q.get("price"), merged.get("price")
            same_move = abs((merged.get("change_pct") or 0) - (yf_q.get("change_pct") or 0)) < 0.05
            if "time" in yf_q and yf_price and kis_price and same_move:
                # KIS carries no timestamp; Yahoo's dates the quote only when both show one session.
                # Right after the open Yahoo still holds yesterday's move, so the moves differ.
                if abs(kis_price - yf_price) / kis_price < 0.001:
                    merged["time"] = yf_q["time"]
            yf_dict[sym] = merged

    nasdaq = yf_dict.get("^IXIC")
    if nasdaq and _yf_quote_from_prior_day(nasdaq, ET):
        nasdaq["prior_close"] = True

    result = {
        "fetched_at": time.time(),
        "yf": yf_dict,
        "rates": {"fed": fed_tuple, "bok": bok_tuple},
        "mcap": coin_data,
        "coin": coin_data,
        "investors": investors,
        "exrate": exrate,
        "reer": reer or {},
    }
    degraded = any(isinstance(v, Exception) for v in inner_results)
    stored = not degraded and coin_data and any(q is not None for q in yf_results)
    if stored:
        _market_cache.set(result)
    logger.info("market snapshot in %.2fs (stored=%s)", time.monotonic() - started, bool(stored))
    return result
