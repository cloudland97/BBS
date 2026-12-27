import asyncio
import logging

import aiohttp

from utils import upstream_samples
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)
_session: aiohttp.ClientSession | None = None

T_FAST = aiohttp.ClientTimeout(total=10)
T_NORMAL = aiohttp.ClientTimeout(total=15)
T_SLOW = aiohttp.ClientTimeout(total=30)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}


def get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=30, connect=10),
            trace_configs=[upstream_samples.trace_config()],
        )
        logger.debug("aiohttp shared session created")
    return _session


def recycle_session(reason: str) -> None:
    global _session
    old, _session = _session, None
    logger.warning("aiohttp shared session recycled: %s", reason)
    if old is not None and not old.closed:
        fire_and_forget(_close_later(old), "http_session_recycle")


async def _close_later(old: aiohttp.ClientSession) -> None:
    await asyncio.sleep(180)
    await old.close()


async def get_json_with_retry(
    url: str,
    *,
    headers: dict,
    source: str,
    attempts: int,
    backoff: float,
    timeout: aiohttp.ClientTimeout,
    empty_ok: bool = False,
) -> dict | None:
    session = get_session()
    for attempt in range(attempts):
        try:
            async with session.get(url, headers=headers, timeout=timeout) as r:
                if r.status == 200:
                    return await r.json(content_type=None)
                if r.status == 204 and empty_ok:
                    return {}
                if 400 <= r.status < 500 and r.status not in (408, 429):
                    logger.warning("%s bad status %d; not retrying", source, r.status)
                    return None
                logger.warning(
                    "%s bad status %d (attempt %d/%d)", source, r.status, attempt + 1, attempts
                )
        except Exception as e:
            logger.warning(
                "%s fetch failed (attempt %d/%d): %s %s",
                source,
                attempt + 1,
                attempts,
                type(e).__name__,
                e,
            )
        if attempt < attempts - 1:
            await asyncio.sleep(backoff * (attempt + 1))
    return None


async def close_session() -> None:
    global _session
    if _session and not _session.closed:
        await _session.close()
        _session = None
        logger.debug("aiohttp shared session closed")
