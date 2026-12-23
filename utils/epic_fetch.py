"""Epic Games Store weekly free-game fetch, plus subscriber CRUD."""

from datetime import datetime, timezone

import aiohttp

from utils.cache import TTLCache
from utils.db_storage import make_subscriber_crud
from utils.http_session import get_json_with_retry


_PATH = "/freeGamesPromotions?locale=ko&country=KR&allowCountries=KR"
_HOSTS = (
    "https://store-site-backend-static-ipv4.ak.epicgames.com",
    "https://store-site-backend-static.epicgames.com",
)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=10)
STORE_URL = "https://store.epicgames.com/ko/p/"

_cache = TTLCache(ttl=300)

(
    add_epic_subscriber,
    remove_epic_subscriber,
    is_epic_subscriber,
    get_epic_subscribers,
) = make_subscriber_crud("epic_subscribers")


def _parse_iso(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _slug(el: dict) -> str | None:
    for mappings in (
        el.get("offerMappings"),
        (el.get("catalogNs") or {}).get("mappings"),
    ):
        for m in mappings or []:
            if isinstance(m, dict) and m.get("pageSlug"):
                return str(m["pageSlug"])
    return str(el["productSlug"]) if el.get("productSlug") else None


def _free_windows(groups: object) -> list[tuple[datetime, datetime]]:
    """(start, end) of every 100%-off offer in a promotionalOffers-style list."""
    out = []
    for group in groups or []:
        for offer in (group or {}).get("promotionalOffers") or []:
            if (offer.get("discountSetting") or {}).get("discountPercentage") != 0:
                continue
            start, end = _parse_iso(offer.get("startDate")), _parse_iso(offer.get("endDate"))
            if start and end:
                out.append((start, end))
    return out


def parse_free_games(data: object, now: datetime) -> tuple[list[dict], list[dict]] | None:
    """(free_now, upcoming) as {id, title, description, url, start, end}; None for an unexpected payload."""
    try:
        elements = data["data"]["Catalog"]["searchStore"]["elements"]
    except (KeyError, TypeError):
        return None
    if not isinstance(elements, list):
        return None
    current: list[dict] = []
    upcoming: list[dict] = []
    for el in elements:
        if not isinstance(el, dict) or not el.get("id") or not el.get("title"):
            continue
        promos = el.get("promotions") or {}
        slug = _slug(el)
        base = {
            "id": str(el["id"]),
            "title": str(el["title"]),
            "description": str(el.get("description") or ""),
            "url": STORE_URL + slug if slug else "",
        }
        for start, end in _free_windows(promos.get("promotionalOffers")):
            if start <= now < end:
                current.append(dict(base, start=start, end=end))
                break
        else:
            future = sorted(_free_windows(promos.get("upcomingPromotionalOffers")))
            if future:
                upcoming.append(dict(base, start=future[0][0], end=future[0][1]))
    return current, upcoming


async def fetch_epic_free_games(record: bool = True) -> tuple[list[dict], list[dict]] | None:
    """(free_now, upcoming); None when the fetch fails (counted for the operator alert unless record=False)."""
    cached = _cache.get()
    if cached is not None:
        return cached

    from utils.failure_alert import record_failure, record_success

    parsed = None
    for host in _HOSTS:
        data = await get_json_with_retry(
            host + _PATH, headers=_HEADERS, source="Epic", attempts=2, backoff=2.0, timeout=_TIMEOUT
        )
        parsed = parse_free_games(data, datetime.now(timezone.utc)) if data else None
        if parsed is not None:
            break
    if parsed is None:
        if record:
            record_failure(
                "Epic", after_s=20 * 60, detail="freeGamesPromotions failed or bad payload"
            )
        return None
    if record:
        record_success("Epic")
    _cache.set(parsed)
    return parsed
