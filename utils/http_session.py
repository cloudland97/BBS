"""Shared aiohttp ClientSession singleton."""

import asyncio
import logging

import aiohttp

logger = logging.getLogger(__name__)
_session: aiohttp.ClientSession | None = None

# Shared `total=` timeout tiers; a site needing another value keeps its own constant.
T_FAST = aiohttp.ClientTimeout(total=10)
T_NORMAL = aiohttp.ClientTimeout(total=15)
T_SLOW = aiohttp.ClientTimeout(total=30)


def get_session() -> aiohttp.ClientSession:
    """Return the shared ClientSession, creating it if needed.
    Must be called from within a running event loop."""
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30, connect=10))
        logger.debug("aiohttp shared session created")
    return _session


def recycle_session(reason: str) -> None:
    """Swap in a fresh shared session; the old one closes once in-flight requests had time to end."""
    global _session
    old, _session = _session, None
    logger.warning("aiohttp shared session recycled: %s", reason)
    if old is not None and not old.closed:
        from utils.tasks import fire_and_forget

        fire_and_forget(_close_later(old), "http_session_recycle")


async def _close_later(old: aiohttp.ClientSession) -> None:
    # Outlasts the longest request timeout in use (f1db._DOWNLOAD_TIMEOUT, 120s).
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
    """GET JSON with linear backoff; None once all attempts fail. `source` labels the logs.
    empty_ok: a 204 No Content returns {} instead of counting as a failure."""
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
    """Close the shared session. Call on bot shutdown."""
    global _session
    if _session and not _session.closed:
        await _session.close()
        _session = None
        logger.debug("aiohttp shared session closed")
