"""Booth free-asset feed fetch (booth-signal, see drjin97/booth-signal-android) and subscriber CRUD.
The feed is a snapshot of what is free now (36 h / 2,000 events), not a stream: [] is valid."""

import asyncio
import html
import logging
from datetime import datetime, timezone

import aiohttp

from utils.cache import SingleFlight, TTLCache, TTLKeyCache
from utils.database import get_db
from utils.db_storage import latest_notification_time, make_subscriber_crud
from utils.http_session import get_json_with_retry, get_session

logger = logging.getLogger(__name__)

# The feed returns HTTP 403 for non-browser user agents, so send a browser UA.
# Events come oldest-first; eventId ("sha256:...") is the dedup key and carries no ISO
# timestamp, so cleanup_old_state never prunes it and the first-run seed stays reliable.
_FEED_API = "https://wasans.cloud/api/booth-signal/v1/events?limit=50"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

# In-memory event-list cache (resets on restart).
_events_cache = TTLCache(ttl=300)

# Retry policy for transient errors (backoff seconds: 2, 4).
_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0

# A healthy feed answers 200 with an empty list whenever nothing is free right
# now, so a dead upstream collector is invisible to the fetch-failure alert.
# Past this many hours without a single event the silence stops being a quiet
# day: the server's own active window is 36h, and the 22 days before
# 2026-09-16 had no zero-event day at all.
_STALL_ALERT_HOURS = 48
_STALL_SOURCE = "Booth signal feed (no events)"


(
    add_booth_subscriber,
    remove_booth_subscriber,
    is_booth_subscriber,
    get_booth_subscribers,
) = make_subscriber_crud("booth_subscribers")

BOOTH_KINDS = ("all", "char", "world")


def get_booth_kind(user_id: int) -> str:
    """Return the subscriber's item filter, "all" when there is no row."""
    with get_db() as conn:
        row = conn.execute(
            "SELECT kind FROM booth_subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["kind"] if row and row["kind"] in BOOTH_KINDS else "all"


def set_booth_kind(user_id: int, kind: str) -> None:
    """Set the item filter of an existing subscriber row."""
    if kind not in BOOTH_KINDS:
        raise ValueError(f"invalid booth kind: {kind!r}")
    with get_db() as conn:
        conn.execute("UPDATE booth_subscribers SET kind = ? WHERE user_id = ?", (kind, user_id))


def get_booth_subscribers_by_kind() -> dict[str, list[int]]:
    """Return {kind: [user_id, ...]}; unknown stored kinds count as "all"."""
    out: dict[str, list[int]] = {k: [] for k in BOOTH_KINDS}
    with get_db() as conn:
        rows = conn.execute("SELECT user_id, kind FROM booth_subscribers").fetchall()
    for row in rows:
        out[row["kind"] if row["kind"] in BOOTH_KINDS else "all"].append(row["user_id"])
    return out


# booth.pm item JSON: category.name under the "3D Models" parent (English locale).
_CHAR_CATEGORIES = frozenset(
    {
        "3D Characters",
        "3D Clothing",
        "3D Accessories",
        "3D Hair",
        "3D Shoes",
        "3D Textures",
        "3D Motion & Animation",
    }
)
_WORLD_CATEGORIES = frozenset({"3D Environments / World", "3D Props", "3D Models (Other)"})
_ITEM_JSON = "https://booth.pm/en/items/{item_id}.json"
_KIND_TTL = 7 * 24 * 3600
_KIND_FAIL_TTL = 600
_KIND_FAILED = object()
_KIND_MISS = object()
_kind_cache = TTLKeyCache(default_ttl=_KIND_TTL)
_kind_flight = SingleFlight()


def kind_from_category(name: object) -> str | None:
    """Map a Booth category name to "char" / "world"; None when unmapped."""
    if name in _CHAR_CATEGORIES:
        return "char"
    if name in _WORLD_CATEGORIES:
        return "world"
    return None


def _item_id(url: str) -> str:
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]


async def _lookup_kind(item_id: str) -> str | None:
    from utils.failure_alert import record_success

    try:
        async with asyncio.timeout(10):
            session = get_session()
            async with session.get(
                _ITEM_JSON.format(item_id=item_id),
                headers=_HEADERS,
                timeout=aiohttp.ClientTimeout(total=10, connect=5),
            ) as resp:
                resp.raise_for_status()
                data = await resp.json(content_type=None)
        name = data["category"]["name"]
    except aiohttp.ClientResponseError as e:
        if e.status != 404:
            return _lookup_failed(item_id, e)
        # Delisted, not yet public, or a non-item URL: not an outage.
        _kind_cache.set(item_id, None, ttl=24 * 3600)
        return None
    except Exception as e:
        return _lookup_failed(item_id, e)
    record_success("Booth item category")
    kind = kind_from_category(name)
    _kind_cache.set(item_id, kind)
    return kind


def _lookup_failed(item_id: str, e: Exception) -> None:
    from utils.failure_alert import record_failure

    logger.warning("Booth item category lookup failed: %s", type(e).__name__)
    record_failure("Booth item category", after_s=45 * 60, detail=type(e).__name__)
    _kind_cache.set(item_id, _KIND_FAILED, ttl=_KIND_FAIL_TTL)
    return None


async def fetch_item_kind(url: str) -> str | None:
    """Return "char" / "world" for a Booth item URL; None when unknown (never raises)."""
    item_id = _item_id(url)
    if not item_id:
        return None
    cached = _kind_cache.get(item_id, _KIND_MISS)
    if cached is not _KIND_MISS:
        return None if cached is _KIND_FAILED else cached
    try:
        return await _kind_flight.run(item_id, lambda: _lookup_kind(item_id))
    except Exception as e:
        logger.warning("Booth item category lookup failed: %s", type(e).__name__)
        return None


async def classify_events(events: list[dict]) -> dict[str, str | None]:
    """Map eventId -> kind, pausing between uncached lookups.
    After one failed lookup the rest of the tick is left unknown (sent to both sides) instead of stalling.
    """
    out: dict[str, str | None] = {}
    down = False
    for event in events:
        item_id = _item_id(event["url"])
        uncached = _kind_cache.get(item_id, _KIND_MISS) is _KIND_MISS
        if uncached and down:
            out[event["eventId"]] = None
            continue
        if uncached:
            await asyncio.sleep(0.3)
        out[event["eventId"]] = await fetch_item_kind(event["url"])
        down = down or _kind_cache.get(item_id, _KIND_MISS) is _KIND_FAILED
    return out


def _normalize_event(raw: dict) -> dict | None:
    """Normalized dict from a raw feed event; None without eventId or productUrl."""
    event_id = raw.get("eventId")
    url = raw.get("productUrl")
    if not event_id or not url:
        return None
    return {
        "eventId": str(event_id),
        "sourcePageId": str(raw.get("sourcePageId") or ""),
        "boothId": str(raw.get("boothId") or ""),
        "title": html.unescape(str(raw.get("title") or "")),
        "url": str(url),
        "detectedAt": str(raw.get("detectedAt") or ""),
    }


def _check_feed_stall(events: list[dict]) -> None:
    """Alert once when a reachable feed (200 only) stays empty past the stall horizon."""
    from utils.failure_alert import record_failure, record_success

    if events:
        record_success(_STALL_SOURCE)
        return
    last = latest_notification_time("booth")
    if last is None:
        return  # nothing ever delivered: no baseline to call this a stall
    hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
    if hours < _STALL_ALERT_HOURS:
        return
    record_failure(
        _STALL_SOURCE,
        after_s=0,
        detail=f"feed reachable but empty; last event {hours:.0f}h ago",
    )


async def fetch_booth_events() -> list[dict]:
    """Latest Booth events, oldest first: {eventId, sourcePageId, boothId, title, url, detectedAt}.
    Best-effort: on any error, logs a warning and returns [].
    """
    cached = _events_cache.get()
    if cached is not None:
        return cached

    data = await get_json_with_retry(
        _FEED_API,
        headers=_HEADERS,
        source="Booth feed",
        attempts=_MAX_RETRIES,
        backoff=_RETRY_BACKOFF,
        timeout=aiohttp.ClientTimeout(total=15, connect=10),
    )

    from utils.failure_alert import record_failure, record_success

    if data is None:
        record_failure(
            "Booth signal feed", after_s=60 * 60, detail=f"all {_MAX_RETRIES} retries failed"
        )
        return []

    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        logger.warning("Booth feed response missing 'events' array")
        record_failure(
            "Booth signal feed", after_s=60 * 60, detail="response missing 'events' array"
        )
        return []
    record_success("Booth signal feed")

    events: list[dict] = []
    for raw in raw_events:
        if not isinstance(raw, dict):
            continue
        normalized = _normalize_event(raw)
        if normalized is not None:
            events.append(normalized)

    _check_feed_stall(events)
    _events_cache.set(events)
    return events


def group_events_by_source(events: list[dict]) -> list[list[dict]]:
    """Group events by sourcePageId (one DM per community post), preserving feed order.
    Events without a sourcePageId form their own group by eventId.
    """
    groups: dict[str, list[dict]] = {}
    for event in events:
        key = event.get("sourcePageId") or event["eventId"]
        groups.setdefault(key, []).append(event)
    return list(groups.values())
