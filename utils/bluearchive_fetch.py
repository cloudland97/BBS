"""Nexon forum fetch and Blue Archive event subscriber CRUD."""

import html
import logging

import aiohttp

from utils.db_storage import make_subscriber_crud
from utils.cache import TTLCache
from utils.http_session import get_json_with_retry

logger = logging.getLogger(__name__)

# Nexon official Blue Archive KR community forum event board (public, no auth).
_FORUM_API = (
    "https://forum.nexon.com/api/v1/board/1039/threads"
    # paginationType=PAGING returns HTTP 500 since ~2026-08-21; MORE is what the
    # forum's own web client sends.
    "?alias=bluearchive&pageNo=1&pageSize=15&paginationType=MORE&hideType=WEB"
)
_POST_URL = "https://forum.nexon.com/bluearchive/board_view?board=1039&thread={thread_id}"

# The forum API returns HTTP 500 ({"errorCode":1,"error":"unknown error"}) unless the
# request fully mimics the browser's same-origin XHR. The anti-bot gate checks the
# Origin / Sec-Fetch-* headers (a minimal UA+Referer+XHR set is NOT reliably enough),
# so send the complete browser XHR header set.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "X-Requested-With": "XMLHttpRequest",
    "Origin": "https://forum.nexon.com",
    "Referer": "https://forum.nexon.com/bluearchive/board_list?board=1039",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
}

# In-memory thread-list cache (resets on restart).
_threads_cache = TTLCache(ttl=300)

# Retry policy for the intermittent HTTP 500 responses (backoff seconds: 2, 4).
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0


(
    add_bluearchive_subscriber,
    remove_bluearchive_subscriber,
    is_bluearchive_subscriber,
    get_bluearchive_subscribers,
) = make_subscriber_crud("bluearchive_subscribers")


def _normalize_thread(raw: dict) -> dict | None:
    """Normalized event dict from a raw forum thread; None without threadId."""
    thread_id = raw.get("threadId")
    if thread_id is None:
        return None
    return {
        "threadId": int(thread_id),
        "title": html.unescape(str(raw.get("title") or "")),
        "create_date": int(raw.get("createDate") or 0),
        "url": _POST_URL.format(thread_id=thread_id),
    }


async def fetch_bluearchive_threads() -> list[dict]:
    """Latest Blue Archive event threads as {threadId, title, create_date, url}, newest first.
    Best-effort: on any error, logs a warning and returns [].
    """
    cached = _threads_cache.get()
    if cached is not None:
        return cached

    # The forum API intermittently returns HTTP 500 even with correct headers; the
    # backoff is off the hot path (30 min poll, background welcome DM).
    data = await get_json_with_retry(
        _FORUM_API,
        headers=_HEADERS,
        source="Blue Archive forum",
        attempts=_MAX_RETRIES,
        backoff=_RETRY_BACKOFF,
        timeout=aiohttp.ClientTimeout(total=15, connect=10),
    )

    from utils.failure_alert import record_failure, record_success

    if data is None:
        record_failure(
            "Nexon forum (bluearchive)",
            after_s=60 * 60,
            detail=f"all {_MAX_RETRIES} retries failed",
        )
        return []

    raw_threads = data.get("threads")
    if not isinstance(raw_threads, list):
        logger.warning("Blue Archive forum response missing 'threads' array")
        record_failure(
            "Nexon forum (bluearchive)", after_s=60 * 60, detail="response missing 'threads' array"
        )
        return []

    threads: list[dict] = []
    for raw in raw_threads:
        if not isinstance(raw, dict):
            continue
        normalized = _normalize_thread(raw)
        if normalized is not None:
            threads.append(normalized)
    if raw_threads and not threads:
        # Rows arrived but none carry threadId: the thread schema changed.
        record_failure(
            "Nexon forum (bluearchive)",
            after_s=60 * 60,
            detail=f"{len(raw_threads)} threads, 0 normalized",
        )
    else:
        record_success("Nexon forum (bluearchive)")

    # The forum's default order mixes in pinned/notice posts.
    threads.sort(key=lambda t: t["create_date"], reverse=True)

    _threads_cache.set(threads)
    return threads
