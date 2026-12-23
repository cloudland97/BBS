"""Corporate BTC treasury holdings from CoinGecko public API."""

import logging

import aiohttp

from utils.cache import SingleFlight, TTLCache
from utils.http_session import T_NORMAL, get_session as _get_session

logger = logging.getLogger(__name__)

_BTC_URL = "https://api.coingecko.com/api/v3/companies/public_treasury/bitcoin"

# (output_key, display_name, symbol, country_flag, coingecko_symbol)
TREASURY_COMPANIES: list[tuple[str, str, str, str, str]] = [
    ("strategy", "Strategy", "MSTR", "🇺🇸", "MSTR.US"),
]

_treasury_cache = TTLCache(ttl=3600)
_treasury_flight = SingleFlight()


async def _fetch_companies(session: aiohttp.ClientSession, url: str) -> list[dict] | None:
    """Companies from a CoinGecko treasury endpoint; None (not []) on failure, so down != empty."""
    try:
        async with session.get(url, timeout=T_NORMAL) as r:
            if r.status != 200:
                logger.warning("treasury fetch bad status %d: %s", r.status, url)
                return None
            data = await r.json(content_type=None)
            companies = data.get("companies")
            return companies if isinstance(companies, list) else []
    except Exception as e:
        logger.warning("treasury fetch failed (%s): %s", url, e)
        return None


def _find_company(companies: list[dict], symbol: str) -> dict | None:
    # By ticker: several listed companies have "strategy" in their name.
    for c in companies:
        if str(c.get("symbol", "")).upper() == symbol:
            return c
    return None


async def fetch_treasury_data() -> dict:
    """BTC treasury holdings by name_match: {display_name, symbol, flag, btc (dict|None), eth (None)}.
    A failed fetch is never cached, so a single blip cannot freeze btc=None for the full cache TTL.
    """
    cached = _treasury_cache.get()
    if cached is not None:
        return cached
    return await _treasury_flight.run("treasury", _fetch_treasury_uncached)


async def _fetch_treasury_uncached() -> dict:
    session = _get_session()
    btc_list = await _fetch_companies(session, _BTC_URL)

    output: dict = {}
    for key, display_name, symbol, flag, gecko_symbol in TREASURY_COMPANIES:
        output[key] = {
            "display_name": display_name,
            "symbol": symbol,
            "flag": flag,
            "btc": _find_company(btc_list or [], gecko_symbol),
            "eth": None,
        }

    from utils.failure_alert import record_failure, record_success

    if btc_list is None:
        record_failure("CoinGecko treasury", after_s=60 * 60, detail="public_treasury fetch failed")
        stale = _treasury_cache.get_stale(max_age=24 * 3600)
        return stale if stale is not None else output

    # The live list has dozens of companies, so empty means the 'companies' key
    # moved, and a tracked company dropping out means its name match broke.
    missing = [v["display_name"] for v in output.values() if v["btc"] is None]
    if not btc_list:
        record_failure(
            "CoinGecko treasury", after_s=60 * 60, detail="response missing 'companies' list"
        )
    elif missing:
        record_failure(
            "CoinGecko treasury", after_s=60 * 60, detail=f"not in list: {', '.join(missing)}"
        )
    else:
        record_success("CoinGecko treasury")
    _treasury_cache.set(output)
    return output
