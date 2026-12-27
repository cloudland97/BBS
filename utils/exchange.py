import asyncio
import logging
import time
from datetime import date, datetime, timedelta

import aiohttp

from config import KST, YF_HEADERS
from utils import failure_alert
from utils.cache import SingleFlight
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
# Short, so the 09:00 card picks up today's rates soon after an outage ends.
_OUTAGE_TTL_SEC = 120.0
_LAST_GOOD_MAX_AGE_DAYS = 7
_last_good: dict | None = None
_EXRATE_WAIT_S = 3.0
_exrate_flight = SingleFlight()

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
    async with session.get(
        _BASE_URL, params={"tr_date": date_str}, headers=YF_HEADERS, timeout=T_FAST
    ) as r:
        r.raise_for_status()
        text = await r.text()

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


def _recent_last_good(today: date) -> dict | None:
    if _last_good is None:
        return None
    age = (today - date.fromisoformat(_last_good["date"])).days
    return _last_good if age <= _LAST_GOOD_MAX_AGE_DAYS else None


def _empty() -> dict:
    return {"date": None, "rates": {}, "diffs": {}, "updowns": {}}


async def fetch_exrate() -> ExrateData:
    today = datetime.now(KST)
    date_key = today.strftime("%Y-%m-%d")
    cached = _cache_get(date_key)
    if cached is not None:
        return cached
    try:
        # Scheduled DMs share this fetch, so a slow smbs must not hold them; the walk keeps
        # running and fills the cache for the next card.
        return await asyncio.wait_for(
            _exrate_flight.run(date_key, lambda: _refresh_exrate(today)), _EXRATE_WAIT_S
        )
    except TimeoutError:
        logger.info("smbs refresh still running after %.0fs", _EXRATE_WAIT_S)
        return _recent_last_good(today.date()) or _empty()


async def _refresh_exrate(today: datetime) -> dict:
    global _last_good
    date_key = today.strftime("%Y-%m-%d")

    session = get_session()
    partial: dict | None = None
    error: str | None = None
    for delta in range(7):
        candidate = today - timedelta(days=delta)
        date_str = candidate.strftime("%Y-%m-%d")
        try:
            data = await _fetch_for_date(session, date_str)
        except Exception as e:
            error = type(e).__name__
            logger.warning("smbs fetch failed (%s): %s %s", date_str, error, e)
            if _recent_last_good(today.date()) is not None:
                break
            # With nothing to fall back on, one failed request must not blank FX, gold and
            # silver while an older day still answers (2026-11-28).
            continue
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
        stand_in_ttl = _OUTAGE_TTL_SEC if error else _FALLBACK_TTL_SEC
        _cache_set(date_key, result, ttl=None if delta == 0 else stand_in_ttl)
        _last_good = result
        failure_alert.record_success("smbs.biz exchange rates")
        failure_alert.record_success(_PARTIAL_LABEL)
        return result

    if error is not None:
        fallback = _recent_last_good(today.date()) or partial or _empty()
        _cache_set(date_key, fallback, ttl=_OUTAGE_TTL_SEC)
        failure_alert.record_failure("smbs.biz exchange rates", after_s=20 * 60, detail=error)
        return fallback

    if partial is not None:
        logger.warning(
            "smbs exchange rate: no complete day in the last 7 days, serving partial %s",
            partial["date"],
        )
        _cache_set(date_key, partial, ttl=_FALLBACK_TTL_SEC)
        missing = {symbol for symbol, _, _ in _META} - set(partial["rates"])
        failure_alert.record_failure(
            _PARTIAL_LABEL, after_s=60 * 60, detail=f"missing {sorted(missing)}"
        )
        failure_alert.record_success("smbs.biz exchange rates")
        return partial

    logger.warning("smbs exchange rate fetch failed: no data in last 7 days")
    failure_alert.record_failure(
        "smbs.biz exchange rates", after_s=20 * 60, detail="no usable data in the last 7 days"
    )
    return _recent_last_good(today.date()) or _empty()
