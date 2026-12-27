import asyncio
import logging
import time

from utils.cache import TTLKeyCache
from utils.http_session import T_FAST, get_json_with_retry

logger = logging.getLogger(__name__)

_BASE = "https://api.openf1.org/v1/"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
_SOURCE = "OpenF1"
_MIN_GAP_SEC = 0.5

_SESSIONS_FALLBACK_TTL_S = 600

_sessions_cache = TTLKeyCache(default_ttl=3600)
_drivers_cache = TTLKeyCache(default_ttl=3600)
_rc_cache = TTLKeyCache(default_ttl=600)
_last_sessions: dict[str, list] = {}
_last_call = 0.0


async def _get(path: str) -> list | None:
    global _last_call
    wait = _last_call + _MIN_GAP_SEC - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    try:
        data = await get_json_with_retry(
            _BASE + path, headers=_HEADERS, source=_SOURCE, attempts=2, backoff=2.0, timeout=T_FAST
        )
    finally:
        _last_call = time.monotonic()
    return data if isinstance(data, list) else None


async def fetch_openf1_sessions(year: int) -> list[dict] | None:
    key = str(year)
    cached = _sessions_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"sessions?year={year}")
    except Exception as e:
        logger.warning("OpenF1 sessions fetch failed: %s %s", type(e).__name__, e)
        data = None
    if data is None:
        # Free tier gets 401 from 30 min before a session to 30 min after it
        # (openf1.org, checked 2026-10-31); the season list is still valid then.
        last = _last_sessions.get(key)
        if last is not None:
            _sessions_cache.set(key, last, ttl=_SESSIONS_FALLBACK_TTL_S)
        return last
    _sessions_cache.set(key, data)
    _last_sessions[key] = data
    return data


async def fetch_session_result(session_key: int) -> list[dict] | None:
    try:
        return await _get(f"session_result?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 session_result fetch failed: %s %s", type(e).__name__, e)
        return None


async def fetch_session_drivers(session_key: int) -> list[dict] | None:
    key = str(session_key)
    cached = _drivers_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"drivers?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 drivers fetch failed: %s %s", type(e).__name__, e)
        return None
    if data:
        _drivers_cache.set(key, data)
    return data


async def fetch_race_control(session_key: int) -> list[dict] | None:
    key = str(session_key)
    cached = _rc_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"race_control?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 race_control fetch failed: %s %s", type(e).__name__, e)
        return None
    if data:
        _rc_cache.set(key, data)
    return data
