import html
import logging
import re
from datetime import datetime, timezone

import aiohttp

from utils.http_session import get_session

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_TIMEOUT = aiohttp.ClientTimeout(total=15, connect=10)


def _parse_time(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_telegram_posts(page: str) -> list[dict]:
    posts = []
    for block in page.split("tgme_widget_message_wrap")[1:]:
        post_id = re.search(r'data-post="([^"/]+/\d+)"', block)
        when = re.search(r'<time datetime="([^"]+)" class="time"', block)
        ts = _parse_time(when.group(1)) if when else None
        if post_id is None or ts is None:
            continue
        body = re.search(
            r'<div class="tgme_widget_message_text js-message_text"[^>]*>(.*?)</div>', block, re.S
        )
        raw = body.group(1) if body else ""
        text = html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", raw)))
        posts.append(
            {
                "key": f"tg:{post_id.group(1).rpartition('/')[2]}",
                "text": re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t\xa0]+", " ", text)).strip(),
                "links": [html.unescape(u) for u in re.findall(r'href="(https?://[^"]+)"', raw)],
                "url": f"https://t.me/{post_id.group(1)}",
                "ts": ts,
            }
        )
    return posts


async def fetch_telegram_posts(channel: str, source: str) -> list[dict] | None:
    from utils.failure_alert import record_failure, record_success

    url = f"https://t.me/s/{channel}"
    try:
        async with get_session().get(url, headers=_HEADERS, timeout=_TIMEOUT) as r:
            r.raise_for_status()
            posts = parse_telegram_posts(await r.text())
        # A redesign can leave the posts countable but every body unmatched.
        detail = "" if any(p["text"] for p in posts) else "no readable posts on the channel page"
    except Exception as e:
        detail = type(e).__name__
    if detail:
        logger.warning("%s fetch failed: %s", source, detail)
        record_failure(source, after_s=6 * 3600, detail=detail)
        return None
    record_success(source)
    return posts
