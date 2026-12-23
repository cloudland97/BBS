import logging
import time
from datetime import datetime, timedelta
import aiohttp

from config import KST, YF_HEADERS
from utils.contracts import ExrateData
from utils.http_session import T_FAST, get_session
from utils.market_assets import EXRATE_SPEC

# Keyed by KST calendar date, not elapsed TTL: a rate cached at 23:00 must not
# still be served to the next morning's briefing.
_exrate_cache: dict[str, tuple[dict, float | None]] = {}

# How long a fallback (older day's rates, or a partial page) is served. smbs
# publishes each currency separately in the small hours, so a whole-day cache
# would freeze a partial view.
_FALLBACK_TTL_SEC = 1800.0

logger = logging.getLogger(__name__)


def _cache_get(date_key: str) -> dict | None:
    entry = _exrate_cache.get(date_key)
    if entry is None:
        return None
    value, expires = entry
    if expires is not None and time.monotonic() >= expires:
        _exrate_cache.pop(date_key, None)
        return None
    return value


def _cache_set(date_key: str, value: dict, ttl: float | None = None) -> None:
    _exrate_cache.clear()
    expires = None if ttl is None else time.monotonic() + ttl
    _exrate_cache[date_key] = (value, expires)


def _is_complete(data: dict) -> bool:
    rates = data.get("rates") or {}
    return all(symbol in rates for symbol, _, _ in _META)


_BASE_URL = "http://www.smbs.biz/Flash/TodayExRate_flash.jsp"
_META = [(e["symbol"], e["updown_key"], e["diff_key"]) for e in EXRATE_SPEC]


async def _fetch_for_date(session: aiohttp.ClientSession, date_str: str) -> dict | None:
    try:
        async with session.get(
            _BASE_URL, params={"tr_date": date_str}, headers=YF_HEADERS, timeout=T_FAST
        ) as r:
            r.raise_for_status()
            text = await r.text()
    except Exception as e:
        logger.warning("smbs fetch failed (%s): %s", date_str, e)
        return None

    if len(text.strip()) < 100:
        return None

    qs = text.strip().lstrip("?")
    params = {}
    for part in qs.split("&"):
        if "=" in part:
            k, _, v = part.partition("=")
            params[k.strip()] = v.strip()

    rates, diffs, updowns = {}, {}, {}
    for symbol, updown_key, diff_key in _META:
        raw = params.get(symbol, "")
        if not raw:
            continue
        try:
            rate = float(raw.replace(",", ""))
        except ValueError:
            continue
        if not rate > 0:
            continue
        rates[symbol] = rate
        try:
            diffs[symbol] = float(params[diff_key].replace(",", ""))
        except (KeyError, ValueError):
            continue
        updowns[symbol] = params.get(updown_key, "3")

    if not rates:
        return None
    return {"rates": rates, "diffs": diffs, "updowns": updowns}


_PARTIAL_LABEL = "smbs.biz exchange rates (partial)"


async def fetch_exrate() -> ExrateData:
    today = datetime.now(KST)
    date_key = today.strftime("%Y-%m-%d")
    cached = _cache_get(date_key)
    if cached is not None:
        return cached

    from utils.failure_alert import record_failure, record_success

    session = get_session()
    partial: dict | None = None
    for delta in range(7):
        candidate = today - timedelta(days=delta)
        date_str = candidate.strftime("%Y-%m-%d")
        data = await _fetch_for_date(session, date_str)
        if not data:
            continue
        result = {"date": date_str, **data}
        if not _is_complete(data):
            logger.info("smbs exchange rate partial: %s %s", date_str, data["rates"])
            partial = partial or result
            continue
        logger.info("smbs exchange rate fetched: %s %s", date_str, data["rates"])
        # Today's complete row is final for the day; an older day is only a
        # stand-in until today's row fills up, so ask again after a while.
        _cache_set(date_key, result, ttl=None if delta == 0 else _FALLBACK_TTL_SEC)
        record_success("smbs.biz exchange rates")
        record_success(_PARTIAL_LABEL)
        return result

    if partial is not None:
        logger.warning(
            "smbs exchange rate: no complete day in the last 7 days, serving partial %s",
            partial["date"],
        )
        _cache_set(date_key, partial, ttl=_FALLBACK_TTL_SEC)
        missing = {symbol for symbol, _, _ in _META} - set(partial["rates"])
        record_failure(_PARTIAL_LABEL, after_s=60 * 60, detail=f"missing {sorted(missing)}")
        record_success("smbs.biz exchange rates")
        return partial

    logger.warning("smbs exchange rate fetch failed: no data in last 7 days")
    record_failure(
        "smbs.biz exchange rates", after_s=20 * 60, detail="no usable data in the last 7 days"
    )
    return {"date": None, "rates": {}, "diffs": {}, "updowns": {}}
