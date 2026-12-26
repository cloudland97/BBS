import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.cards import Card
from utils.db_storage import _load_category, get_spurs_transfer_uids, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.failure_alert import notify_reseed
from utils.market_fetch import get_kr_brief_uids, get_us_brief_uids
from utils.telegram_channel import fetch_telegram_posts
from utils.telegram_format import (
    clean_brief_text,
    clean_transfer_text,
    format_kr_brief,
    format_spurs_transfer,
    format_us_brief,
    is_kr_brief,
    is_spurs_transfer,
    is_us_brief,
)

logger = logging.getLogger(__name__)

_CATEGORY = "telegram"
_BURST_MAX = 10
_DUE_SLACK_S = 30
_monotonic = time.monotonic
_next_due: dict[str, float] = {}


@dataclass(frozen=True)
class _Channel:
    slug: str
    name: str
    failure_source: str
    clean: Callable[[str], str]
    is_relevant: Callable[[str], bool]
    build: Callable[[dict], Card]
    get_uids: Callable[[], list[int]]
    dm_source: str
    max_age: timedelta
    interval_s: int

    def key(self, post: dict) -> str:
        return f"{self.slug}:{post['key'].removeprefix('tg:')}"


_CHANNELS = (
    _Channel(
        "romano",
        "FabrizioRomanoTG",
        "Romano Telegram",
        clean_transfer_text,
        is_spurs_transfer,
        format_spurs_transfer,
        get_spurs_transfer_uids,
        "spurs_transfer",
        timedelta(hours=12),
        interval_s=1800,
    ),
    _Channel(
        "kiwoom",
        "hedgecat0301",
        "Kiwoom Telegram",
        clean_brief_text,
        is_kr_brief,
        format_kr_brief,
        get_kr_brief_uids,
        "kr_brief",
        timedelta(hours=6),
        interval_s=300,
    ),
    _Channel(
        "seo",
        "ehdwl",
        "Seo Telegram",
        clean_brief_text,
        is_us_brief,
        format_us_brief,
        get_us_brief_uids,
        "us_brief",
        timedelta(hours=6),
        interval_s=300,
    ),
)

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(telegram_channel_loop, get_definition("telegram_channel_loop"))


@tasks.loop(seconds=300)
@loop_error_handler("telegram_channel_loop")
async def telegram_channel_loop():
    if _ctx is None:
        return
    error: Exception | None = None
    # Read once per tick: a slow first channel must not push the second one's deadline back.
    now = _monotonic()
    for channel in _CHANNELS:
        if now < _next_due.get(channel.slug, now) - _DUE_SLACK_S:
            continue
        try:
            if await _check_channel(channel):
                _next_due[channel.slug] = now + channel.interval_s
        except Exception as e:
            logger.warning("%s check failed: %s %s", channel.slug, type(e).__name__, e)
            error = error or e
    if error is not None:
        raise error


async def _check_channel(channel: _Channel) -> bool:
    """Return False when the next tick must retry instead of waiting for the channel interval."""
    posts = await fetch_telegram_posts(channel.name, channel.failure_source)
    if not posts:
        return False
    relevant = [
        (channel.key(post), text, post)
        for post in sorted(posts, key=lambda p: p["ts"])
        if channel.is_relevant(text := channel.clean(post["text"]))
    ]

    seen = _load_category(_CATEGORY)
    seed_key = f"{channel.slug}:seeded"
    if seed_key not in seen:
        for key, _text, _post in relevant:
            mark_notification_sent(_CATEGORY, key)
        mark_notification_sent(_CATEGORY, seed_key)
        logger.info("%s telegram seeded %d existing posts (no alerts)", channel.slug, len(relevant))
        return True

    uids = channel.get_uids()
    cutoff = datetime.now(timezone.utc) - channel.max_age
    texts: set[str] = set()
    fresh = []
    for key, text, post in relevant:
        if key in seen:
            texts.add(text)
            continue
        if post["ts"] < cutoff:
            continue
        if text in texts or not uids:
            mark_notification_sent(_CATEGORY, key)
            reason = "same text" if text in texts else "no subscribers"
            logger.info("telegram %s skipped: %s", key, reason)
        else:
            fresh.append((key, post))
        texts.add(text)
    if len(fresh) > _BURST_MAX:
        for key, _post in fresh:
            mark_notification_sent(_CATEGORY, key)
        notify_reseed(channel.failure_source, f"{len(fresh)} new posts in one poll")
        return True

    settled = True
    for key, post in fresh:
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=key,
            uids=uids,
            builder=lambda p=post: channel.build(p),
            label=f"telegram {key}",
            source=channel.dm_source,
            give_up_after_s=60 * 60,
        )
        if result.status == "released":
            settled = False
        elif result.status == "sent":
            logger.info("telegram %s sent -> %d users", key, result.delivered)
    return settled
