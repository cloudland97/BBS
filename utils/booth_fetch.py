import asyncio
import html
import logging
import re
from datetime import datetime, timezone

import aiohttp

from utils import failure_alert
from utils.cache import SingleFlight, TTLCache, TTLKeyCache
from utils.database import get_db
from utils.db_storage import latest_notification_time, make_subscriber_crud
from utils.http_session import BROWSER_HEADERS, get_json_with_retry, get_session

logger = logging.getLogger(__name__)

# The feed returns HTTP 403 for non-browser user agents, so send a browser UA.
# Events come oldest-first; eventId ("sha256:...") is the dedup key and carries no ISO
# timestamp, so only the 180-day age prune ever removes it.
_FEED_API = "https://wasans.cloud/api/booth-signal/v1/events?limit=100"
_HEADERS = {**BROWSER_HEADERS, "Accept": "application/json"}

_events_cache = TTLCache(ttl=300)

_MAX_RETRIES = 3
_RETRY_BACKOFF = 2.0

# A healthy feed also answers 200 with an empty list, so a dead upstream collector is invisible to
# the fetch-failure alert. The feed's own window is 36h, and the 22 days before 2026-09-16 had no
# zero-event day.
_STALL_ALERT_HOURS = 48
_STALL_SOURCE = "Booth signal feed (no events)"
_ITEM_URL_RE = re.compile(
    r"https://(?:[a-z0-9-]+\.)?booth\.pm/(?:[a-z]{2}(?:-[a-z]{2})?/)?items/[0-9]{1,12}(?![0-9])"
)
# Invites too: Discord turns a bare discord.gg code in a message into a "join server" card.
_URL_RE = re.compile(r"https?://\S+|(?:discord\.gg|discord(?:app)?\.com/invite)/\S+", re.IGNORECASE)
_TITLE_MAX = 100
_BAD_URL_SOURCE = "Booth feed link"


(
    add_booth_subscriber,
    remove_booth_subscriber,
    is_booth_subscriber,
    get_booth_subscribers,
) = make_subscriber_crud("booth_subscribers")

BOOTH_KINDS = ("all", "char", "world")


def get_booth_kind(user_id: int) -> str:
    with get_db() as conn:
        row = conn.execute(
            "SELECT kind FROM booth_subscribers WHERE user_id = ?", (user_id,)
        ).fetchone()
    return row["kind"] if row and row["kind"] in BOOTH_KINDS else "all"


def set_booth_kind(user_id: int, kind: str) -> None:
    if kind not in BOOTH_KINDS:
        raise ValueError(f"invalid booth kind: {kind!r}")
    with get_db() as conn:
        conn.execute("UPDATE booth_subscribers SET kind = ? WHERE user_id = ?", (kind, user_id))


def get_booth_subscribers_by_kind() -> dict[str, list[int]]:
    out: dict[str, list[int]] = {k: [] for k in BOOTH_KINDS}
    with get_db() as conn:
        rows = conn.execute("SELECT user_id, kind FROM booth_subscribers").fetchall()
    for row in rows:
        out[row["kind"] if row["kind"] in BOOTH_KINDS else "all"].append(row["user_id"])
    return out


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
    if name in _CHAR_CATEGORIES:
        return "char"
    if name in _WORLD_CATEGORIES:
        return "world"
    return None


def _item_id(url: str) -> str:
    return url.split("?")[0].rstrip("/").rsplit("/", 1)[-1]


async def _lookup_kind(item_id: str) -> str | None:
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
        _kind_cache.set(item_id, None, ttl=24 * 3600)
        return None
    except Exception as e:
        return _lookup_failed(item_id, e)
    failure_alert.record_success("Booth item category")
    kind = kind_from_category(name)
    _kind_cache.set(item_id, kind)
    return kind


def _lookup_failed(item_id: str, e: Exception) -> None:
    logger.warning("Booth item category lookup failed: %s", type(e).__name__)
    failure_alert.record_failure("Booth item category", after_s=45 * 60, detail=type(e).__name__)
    _kind_cache.set(item_id, _KIND_FAILED, ttl=_KIND_FAIL_TTL)
    return None


async def fetch_item_kind(url: str) -> str | None:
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


def booth_item_url(raw: str) -> str | None:
    """The item link in raw, without its query, or None when raw is anything but one Booth item.

    Matched on the string that is sent, not on a parsed view of it: a parser strips newlines and
    stops at spaces, and whatever follows a valid prefix would have gone out with it."""
    found = _ITEM_URL_RE.match(raw)
    if found is None:
        return None
    rest = raw[found.end() :]
    return found.group(0) if rest in ("", "/") or rest[0] in "?#" else None


def _plain_title(raw: str) -> str:
    text = _URL_RE.sub("", html.unescape(raw))
    return re.sub(r"\s+", " ", text).strip().replace("](", "] (")[:_TITLE_MAX]


def _normalize_event(raw: dict) -> dict | None:
    event_id = raw.get("eventId")
    if not event_id or not raw.get("productUrl"):
        return None
    # The title is a forum post's title and the link goes out bare to every subscriber, so
    # whoever writes that post could otherwise send them anywhere under a clickable label.
    url = booth_item_url(str(raw["productUrl"]))
    if url is None:
        return None
    return {
        "eventId": str(event_id),
        "sourcePageId": str(raw.get("sourcePageId") or ""),
        "boothId": str(raw.get("boothId") or ""),
        "title": _plain_title(str(raw.get("title") or "")),
        "url": url,
        "detectedAt": str(raw.get("detectedAt") or ""),
    }


def _check_feed_stall(events: list[dict]) -> None:
    if events:
        failure_alert.record_success(_STALL_SOURCE)
        return
    last = latest_notification_time("booth")
    if last is None:
        return
    hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
    if hours < _STALL_ALERT_HOURS:
        return
    failure_alert.record_failure(
        _STALL_SOURCE,
        after_s=0,
        detail=f"feed reachable but empty; last event {hours:.0f}h ago",
    )


async def fetch_booth_events() -> list[dict]:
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

    if data is None:
        failure_alert.record_failure(
            "Booth signal feed", after_s=60 * 60, detail=f"all {_MAX_RETRIES} retries failed"
        )
        return []

    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        logger.warning("Booth feed response missing 'events' array")
        failure_alert.record_failure(
            "Booth signal feed", after_s=60 * 60, detail="response missing 'events' array"
        )
        return []
    failure_alert.record_success("Booth signal feed")

    events: list[dict] = []
    off_site = 0
    for raw in raw_events:
        if not isinstance(raw, dict):
            continue
        normalized = _normalize_event(raw)
        if normalized is not None:
            events.append(normalized)
        elif raw.get("eventId") and raw.get("productUrl"):
            off_site += 1
    # Dropped links are paged: a changed URL shape would otherwise silence the alert.
    if off_site:
        failure_alert.record_failure(
            _BAD_URL_SOURCE, after_s=0, detail=f"{off_site} event(s) dropped: not a booth.pm item"
        )
    else:
        failure_alert.record_success(_BAD_URL_SOURCE)

    _check_feed_stall(events)
    _events_cache.set(events)
    return events


def group_events_by_source(events: list[dict]) -> list[list[dict]]:
    groups: dict[str, list[dict]] = {}
    for event in events:
        key = event.get("sourcePageId") or event["eventId"]
        groups.setdefault(key, []).append(event)
    return list(groups.values())
