"""Escape from Tarkov news and server-status fetch, plus subscriber CRUD."""

import html
import re
from datetime import datetime, timezone

import aiohttp

from utils.cache import TTLCache
from utils.db_storage import make_subscriber_crud
from utils.http_session import get_json_with_retry


_SITE = "https://www.escapefromtarkov.com"
_NEWS_API = f"{_SITE}/site/api/v1/news-list/0/en?page=1"
_STEAM_API = (
    "https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/"
    "?appid=3932890&feeds=steam_community_announcements&count=10"
)
_STATUS_API = "https://status.escapefromtarkov.com/api/message/list"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=10)

_news_cache = TTLCache(ttl=300)

(
    add_tarkov_subscriber,
    remove_tarkov_subscriber,
    is_tarkov_subscriber,
    get_tarkov_subscribers,
) = make_subscriber_crud("tarkov_subscribers")


def strip_markup(text: str, limit: int = 300) -> str:
    """Plain text from HTML / Steam BBCode, whitespace collapsed, capped at `limit` chars."""
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = re.sub(r"\[/?[a-zA-Z*][^\]]*\]", " ", text)
    text = re.sub(r"\{STEAM_CLAN_IMAGE\}\S*", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def normalize_title(title: str) -> str:
    return re.sub(r"[^0-9a-zЀ-ӿ]+", " ", (title or "").lower()).strip()


def _parse_iso(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _site_item(raw: dict) -> dict | None:
    post_id, name = raw.get("id"), str(raw.get("name") or "")
    ts = _parse_iso(str(raw.get("date") or ""))
    if post_id is None or not name or ts is None:
        return None
    return {
        "key": f"news:{post_id}",
        "alt_key": f"news:t:{normalize_title(name)}",
        "title": html.unescape(name),
        "text": strip_markup(str(raw.get("smallDescr") or "")),
        "url": _SITE + str(raw.get("link") or ""),
        "ts": ts,
        "type_id": raw.get("type_id"),
    }


def _steam_item(raw: dict) -> dict | None:
    name = str(raw.get("title") or "")
    if not name or not raw.get("date"):
        return None
    try:
        ts = datetime.fromtimestamp(int(raw["date"]), timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    key = f"news:t:{normalize_title(name)}"
    return {
        "key": key,
        "alt_key": key,
        "title": html.unescape(name),
        "text": strip_markup(str(raw.get("contents") or "")),
        "url": str(raw.get("url") or ""),
        "ts": ts,
        "type_id": None,
    }


async def _get(url: str, source: str) -> dict | list | None:
    return await get_json_with_retry(
        url, headers=_HEADERS, source=source, attempts=2, backoff=2.0, timeout=_TIMEOUT
    )


async def fetch_tarkov_news(record: bool = True) -> list[dict]:
    """Newest-first news items {key, alt_key, title, text, url, ts, type_id}; Steam when the site fails.
    record=False keeps user-triggered calls out of the failure streak."""
    cached = _news_cache.get()
    if cached is not None:
        return cached

    from utils.failure_alert import record_failure, record_success

    items: list[dict] = []
    data = await _get(_NEWS_API, "Tarkov site")
    rows = data.get("list") if isinstance(data, dict) else None
    if isinstance(rows, list):
        items = [it for it in (_site_item(r) for r in rows if isinstance(r, dict)) if it]
    if items:
        if record:
            record_success("Tarkov site")
    else:
        if record:
            record_failure(
                "Tarkov site", after_s=60 * 60, detail="news-list failed or empty; using Steam"
            )
        steam = await _get(_STEAM_API, "Tarkov Steam news")
        news = steam.get("appnews", {}).get("newsitems") if isinstance(steam, dict) else None
        if isinstance(news, list):
            items = [it for it in (_steam_item(r) for r in news if isinstance(r, dict)) if it]

    items.sort(key=lambda it: it["ts"], reverse=True)
    if items:
        _news_cache.set(items)
    return items


async def fetch_tarkov_status_messages() -> list[dict] | None:
    """Raw status-page messages; None when the endpoint fails (counted for the operator alert)."""
    from utils.failure_alert import record_failure, record_success

    data = await _get(_STATUS_API, "Tarkov status")
    if not isinstance(data, list):
        record_failure("Tarkov status", after_s=10 * 60, detail="message/list failed or not a list")
        return None
    record_success("Tarkov status")
    return [m for m in data if isinstance(m, dict)]
