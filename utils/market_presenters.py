import asyncio
import logging

from utils.i18n import t as _t
from utils.ark_fetch import check_arkfunds_health
from utils.ark_format import ark_card, ark_unavailable_card
from utils import fetch_ark_trades
from utils.market_fetch import fetch_market_data
from utils.cache import SingleFlight, TTLCache
from utils.cards import ACCENT_MSTR, Card
from utils.market_format import build_market_card
from utils.treasury_fetch import _treasury_cache, fetch_treasury_data
from utils.treasury_sec import (
    fetch_recent_filings,
    get_last_filing_date,
    holdings_card,
    purchase_card,
)

logger = logging.getLogger(__name__)


def _unwrap_optional_result(result, fallback, warn_msg: str):
    if isinstance(result, Exception):
        logger.warning(warn_msg, repr(result))
        return fallback
    return result


def _mstr_supply_pct(treasury: dict) -> float | None:
    """Read percentage_of_total_supply for Strategy BTC holdings."""
    mstr_btc = (treasury.get("strategy") or {}).get("btc") or {}
    return mstr_btc.get("percentage_of_total_supply")


# Latest Strategy 8-K with a BTC flow; short TTL so a new Monday filing shows within ~15 min.
_mstr_filing_cache = TTLCache(ttl=600)
_mstr_filing_flight = SingleFlight()
# Whole-lookup cap: per-request SEC timeouts can chain over many 8-Ks, and market_loop
# must not hold a scheduled DM behind them.
_MSTR_FILING_TIMEOUT_SEC = 25  # above one SEC document timeout (_DOC_TIMEOUT 20 s)


async def _latest_mstr_filing() -> dict | None:
    """Newest parsed Strategy 8-K that bought or sold BTC, with its filing date, or None."""
    cached = _mstr_filing_cache.get()
    if cached is not None:
        return cached
    return await _mstr_filing_flight.run("mstr", _latest_mstr_filing_uncached)


async def _latest_mstr_filing_uncached() -> dict | None:
    recent = await fetch_recent_filings(n=1)
    for f in recent.get("strategy") or []:
        parsed = f.get("parsed") or {}
        if parsed.get("acquired") and parsed.get("total_held") and parsed.get("total_avg_price"):
            hit = {**parsed, "date": f.get("date")}
            _mstr_filing_cache.set(hit)
            return hit
    # Not cached: fetch_recent_filings also returns [] on errors, so the next card retries.
    return None


async def fetch_latest_mstr_filing() -> dict | None:
    """Latest BTC 8-K for the market card and the daily feed, bounded by the timeout above."""
    return await asyncio.wait_for(_latest_mstr_filing(), timeout=_MSTR_FILING_TIMEOUT_SEC)


_bg_tasks: set[asyncio.Task] = set()
# Panel clicks accept a stored market snapshot this old; feed_loop refreshes it every 10 min.
_CLICK_MAX_STALE_S = 15 * 60


async def _bounded_last_good(coro, budget: float, stale):
    """Await coro up to budget seconds; on timeout return stale() while the fetch finishes in background."""
    task = asyncio.ensure_future(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        return await asyncio.wait_for(asyncio.shield(task), budget)
    except TimeoutError:
        logger.warning("market extras fetch over %.1fs budget; serving last good", budget)
        return stale()


async def fetch_market_extras(budget: float | None = None) -> dict:
    """Treasury data behind the market card's MSTR line (+ "mstr_filing" when available); never raises.
    budget: per-source seconds for panel callers; late sources fall back to last-good values.
    """
    tsy_coro, filing_coro = fetch_treasury_data(), fetch_latest_mstr_filing()
    if budget is not None:
        tsy_coro = _bounded_last_good(
            tsy_coro, budget, lambda: _treasury_cache.get_stale(max_age=24 * 3600)
        )
        filing_coro = _bounded_last_good(
            filing_coro, budget, lambda: _mstr_filing_cache.get_stale(max_age=7 * 24 * 3600)
        )
    tsy_res, filing_res = await asyncio.gather(tsy_coro, filing_coro, return_exceptions=True)
    treasury = _unwrap_optional_result(tsy_res, {}, "market treasury fetch failed: %s") or {}
    filing = _unwrap_optional_result(filing_res, None, "market MSTR filing fetch failed: %s")
    return {**treasury, "mstr_filing": filing} if filing else treasury


async def fetch_bbbit_content() -> tuple[Card, bool]:
    """Build the MSTR card for the /bbs MSTR button; the bool says whether a filing (and so a pager) exists.
    With an SEC 8-K the card shows NEW + HOLD + SUPPLY rows, otherwise HOLD + SUPPLY only.
    """
    tsy_res, recent_res = await asyncio.gather(
        fetch_treasury_data(),
        fetch_recent_filings(n=4),
        return_exceptions=True,
    )
    treasury = _unwrap_optional_result(tsy_res, {}, "bbmstr treasury fetch failed: %s")
    recent = _unwrap_optional_result(recent_res, {}, "bbmstr filings fetch failed: %s")
    filings = recent.get("strategy", []) if isinstance(recent, dict) else []
    supply_pct = _mstr_supply_pct(treasury)
    mstr_btc = (treasury.get("strategy") or {}).get("btc") or {}

    if filings:
        return purchase_card(filings[0], supply_pct=supply_pct), True

    last_date = await get_last_filing_date("strategy")
    card = holdings_card("strategy", mstr_btc, last_date)
    if card is None:
        card = Card(ACCENT_MSTR, "🏦 MSTR", sections=[_t("tsy_no_data")])
    return card, False


async def fetch_bbmk_content() -> Card:
    """Fetch market data and build the bbmk card."""
    data, treasury = await asyncio.gather(
        fetch_market_data(max_stale_s=_CLICK_MAX_STALE_S),
        fetch_market_extras(budget=3.0),
        return_exceptions=True,
    )
    data = _unwrap_optional_result(data, {}, "bbmk market data fetch failed: %s")
    treasury = _unwrap_optional_result(treasury, {}, "bbmk market extras fetch failed: %s")
    return build_market_card(data, _t("mkt_instant"), treasury=treasury)


async def fetch_bbark_content(traded_only: bool = False) -> Card:
    """Fetch ARK trades and build the ARK card.
    traded_only=True (subscription DM) limits the top table to tickers traded on the latest date.
    """
    if not await check_arkfunds_health():
        return ark_unavailable_card(_t("ark_source_down"))
    data = await fetch_ark_trades()
    return ark_card(data, traded_only=traded_only)
