import logging
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.db_storage import _load_category, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.failure_alert import notify_reseed, record_failure, record_success
from utils.tarkov_fetch import (
    fetch_tarkov_code_notes,
    fetch_tarkov_codes,
    fetch_tarkov_news,
    fetch_tarkov_status_messages,
    fetch_tarkov_telegram,
    get_tarkov_subscribers,
)
from utils.tarkov_format import (
    classify_news,
    format_tarkov_code,
    format_tarkov_news,
    format_tarkov_status,
    format_tarkov_telegram,
    parse_status_time,
    telegram_skip_reason,
)

logger = logging.getLogger(__name__)

_CATEGORY = "tarkov"
_BURST_MAX = 10
_NEWS_MAX_AGE = timedelta(hours=48)
_STATUS_BURST_MAX = 5
_STATUS_MAX_AGE = timedelta(hours=24)
_STATUS_SEED_KEY = "status:seeded"
_TELEGRAM_SEED_KEY = "tg:seeded"
_CODE_SEED_KEY = "code:seeded"
_CODE_MAX_AGE = timedelta(days=3)
_STEAM_TWIN_GAP = timedelta(hours=2)
_site_times: list[datetime] = []
_steam_sent: list[dict] = []

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(tarkov_news_loop, get_definition("tarkov_news_loop"))
    register(tarkov_status_loop, get_definition("tarkov_status_loop"))
    register(tarkov_promo_loop, get_definition("tarkov_promo_loop"))


def _news_keys(item: dict) -> tuple[str, ...]:
    return (item["key"], item["alt_key"])


def _mark_news(items: list[dict]) -> None:
    for item in items:
        for key in _news_keys(item):
            mark_notification_sent(_CATEGORY, key)


@tasks.loop(seconds=1800)
@loop_error_handler("tarkov_news_loop")
async def tarkov_news_loop():
    if _ctx is None:
        return
    await _check_site_news()


@tasks.loop(seconds=300)
@loop_error_handler("tarkov_promo_loop")
async def tarkov_promo_loop():
    if _ctx is None:
        return
    try:
        await _check_telegram()
    except Exception:
        await _check_promo_codes()
        raise
    await _check_promo_codes()


def _code_key(entry: dict) -> str:
    return f"code:{entry['code'].upper()}"


async def _check_promo_codes() -> None:
    entries = await fetch_tarkov_codes()
    if not entries:
        return
    working = [e for e in entries if e["status"] == "working"]

    seen = _load_category(_CATEGORY)
    if _CODE_SEED_KEY not in seen:
        for entry in working:
            mark_notification_sent(_CATEGORY, _code_key(entry))
        mark_notification_sent(_CATEGORY, _CODE_SEED_KEY)
        logger.info("tarkov codes seeded %d working codes (no alerts)", len(working))
        return

    uids = get_tarkov_subscribers()
    cutoff = datetime.now(timezone.utc).date() - _CODE_MAX_AGE
    fresh = []
    for entry in working:
        key = _code_key(entry)
        if key in seen:
            continue
        too_old = entry["added"] is not None and entry["added"] < cutoff
        if uids and not too_old:
            fresh.append(entry)
            continue
        mark_notification_sent(_CATEGORY, key)
        logger.info("tarkov %s skipped: %s", key, "too old" if too_old else "no subscribers")
    if len(fresh) > _BURST_MAX:
        for entry in fresh:
            mark_notification_sent(_CATEGORY, _code_key(entry))
        notify_reseed("Tarkov codes", f"{len(fresh)} new codes in one poll")
        return

    notes = await fetch_tarkov_code_notes() if any(e["note_key"] for e in fresh) else {}
    for entry in fresh:
        key = _code_key(entry)
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=key,
            uids=uids,
            builder=lambda e=entry: format_tarkov_code(e, notes),
            label=f"tarkov {key}",
            source="tarkov",
            give_up_after_s=60 * 60,
        )
        if result.status == "sent":
            logger.info("tarkov %s sent -> %d users", key, result.delivered)


async def _check_telegram() -> None:
    posts = await fetch_tarkov_telegram()
    if not posts:
        return

    seen = _load_category(_CATEGORY)
    if _TELEGRAM_SEED_KEY not in seen:
        for post in posts:
            mark_notification_sent(_CATEGORY, post["key"])
        mark_notification_sent(_CATEGORY, _TELEGRAM_SEED_KEY)
        logger.info("tarkov telegram seeded %d existing posts (no alerts)", len(posts))
        return

    uids = get_tarkov_subscribers()
    cutoff = datetime.now(timezone.utc) - _NEWS_MAX_AGE
    fresh = []
    for post in posts:
        if post["key"] in seen:
            continue
        reason = "too old" if post["ts"] < cutoff else telegram_skip_reason(post)
        if reason is None and uids:
            fresh.append(post)
            continue
        mark_notification_sent(_CATEGORY, post["key"])
        logger.info("tarkov telegram %s skipped: %s", post["key"], reason or "no subscribers")
    if len(fresh) > _BURST_MAX:
        for post in fresh:
            mark_notification_sent(_CATEGORY, post["key"])
        notify_reseed("Tarkov Telegram", f"{len(fresh)} new posts in one poll")
        return

    for post in sorted(fresh, key=lambda p: p["ts"]):
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=post["key"],
            uids=uids,
            builder=lambda p=post: format_tarkov_telegram(p),
            label=f"tarkov telegram {post['key']}",
            source="tarkov",
            give_up_after_s=60 * 60,
        )
        if result.status == "sent":
            logger.info("tarkov telegram sent: %s -> %d users", post["key"], result.delivered)


async def _check_site_news() -> None:
    items = await fetch_tarkov_news()
    if not items:
        return

    seen = _load_category(_CATEGORY)
    if not any(k.startswith("news:") for k in seen):
        _mark_news(items)
        logger.info("tarkov news loop seeded %d existing posts (no alerts)", len(items))
        return

    unseen = [it for it in items if not any(k in seen for k in _news_keys(it))]
    # Steam titles can differ from the site's for the same post. Skip without marking, so the
    # site still sends a post that was only close in time.
    if items[0]["key"] == items[0]["alt_key"]:
        unseen = [
            it for it in unseen if all(abs(it["ts"] - ts) > _STEAM_TWIN_GAP for ts in _site_times)
        ]
    else:
        _site_times[:] = [it["ts"] for it in items]
        titles = {it["alt_key"] for it in items}
        for ts in [s["ts"] for s in _steam_sent if s["alt_key"] not in titles]:
            near = [it for it in unseen if abs(it["ts"] - ts) <= _STEAM_TWIN_GAP]
            if near:
                twin = min(near, key=lambda it, ts=ts: abs(it["ts"] - ts))
                unseen.remove(twin)
                _mark_news([twin])
                logger.info("tarkov news %s skipped: already sent from Steam", twin["key"])
        _steam_sent.clear()
    cutoff = datetime.now(timezone.utc) - _NEWS_MAX_AGE
    _mark_news([it for it in unseen if it["ts"] < cutoff])
    fresh = [it for it in unseen if it["ts"] >= cutoff]
    if len(fresh) > _BURST_MAX:
        _mark_news(fresh)
        notify_reseed("Tarkov site", f"{len(fresh)} new items in one poll")
        return

    uids = get_tarkov_subscribers()
    for item in reversed(fresh):
        if not uids or classify_news(item["title"], item.get("type_id")) is None:
            _mark_news([item])
            continue
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=item["key"],
            uids=uids,
            builder=lambda it=item: format_tarkov_news(it),
            label=f"tarkov news {item['key']}",
            source="tarkov",
            give_up_after_s=60 * 60,
        )
        if result.status != "released":
            mark_notification_sent(_CATEGORY, item["alt_key"])
        if result.status == "sent":
            if item["key"] == item["alt_key"]:
                _steam_sent.append(item)
            logger.info("tarkov news sent: %s -> %d users", item["key"], result.delivered)


def _is_solved(msg: dict, start_sent: bool, now: datetime) -> bool:
    end = parse_status_time(msg.get("solveTime"))
    return (end is not None and end <= now) or (msg["type"] == 0 and start_sent)


def _solved_at(msg: dict, now: datetime) -> datetime:
    end = parse_status_time(msg.get("solveTime"))
    return end if end is not None and end <= now else now


@tasks.loop(seconds=300)
@loop_error_handler("tarkov_status_loop")
async def tarkov_status_loop():
    if _ctx is None:
        return

    messages = await fetch_tarkov_status_messages()
    if messages is None:
        return
    messages = [m for m in messages if m.get("_id") and isinstance(m.get("type"), int)]
    now = datetime.now(timezone.utc)
    bad_time = next(
        (m for m in messages if m["type"] >= 1 and parse_status_time(m.get("time")) is None), None
    )
    if bad_time is None:
        record_success("Tarkov status format")
    else:
        record_failure(
            "Tarkov status format",
            after_s=0,
            detail=f"unparseable time {bad_time.get('time')!r} on message {bad_time['_id']}",
        )

    seen = _load_category(_CATEGORY)
    if _STATUS_SEED_KEY not in seen:
        mark_notification_sent(_CATEGORY, _STATUS_SEED_KEY)
        seeded = [m for m in messages if m["type"] >= 1]
        for msg in seeded:
            mark_notification_sent(_CATEGORY, f"status:{msg['_id']}")
            if _is_solved(msg, True, now):
                mark_notification_sent(_CATEGORY, f"status:{msg['_id']}:solved")
        logger.info("tarkov status loop seeded %d existing messages (no alerts)", len(seeded))
        return

    todo: list[tuple[dict, str, datetime | None]] = []
    for msg in messages:
        key = f"status:{msg['_id']}"
        start_sent = key in seen
        solved = _is_solved(msg, start_sent, now)
        if start_sent:
            if solved and f"{key}:solved" not in seen:
                todo.append((msg, "solved", _solved_at(msg, now)))
            continue
        if msg["type"] < 1:
            continue
        start = parse_status_time(msg.get("time"))
        if start is not None and start < now - _STATUS_MAX_AGE:
            mark_notification_sent(_CATEGORY, key)
            if solved:
                mark_notification_sent(_CATEGORY, f"{key}:solved")
            continue
        if solved:
            todo.append((msg, "both", _solved_at(msg, now)))
        else:
            todo.append((msg, "start", None))

    starts = [t for t in todo if t[1] != "solved"]
    if len(starts) > _STATUS_BURST_MAX:
        for msg, mode, _ in starts:
            mark_notification_sent(_CATEGORY, f"status:{msg['_id']}")
            if mode == "both":
                mark_notification_sent(_CATEGORY, f"status:{msg['_id']}:solved")
        todo = [t for t in todo if t[1] == "solved"]
        notify_reseed("Tarkov status", f"{len(starts)} new messages in one poll")

    uids = get_tarkov_subscribers()
    for msg, mode, solved_at in todo:
        key = f"status:{msg['_id']}"
        send_key = f"{key}:solved" if mode == "solved" else key
        if not uids:
            mark_notification_sent(_CATEGORY, send_key)
            if mode == "both":
                mark_notification_sent(_CATEGORY, f"{key}:solved")
            continue
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=send_key,
            uids=uids,
            builder=lambda m=msg, md=mode, sa=solved_at: format_tarkov_status(m, md, sa),
            label=f"tarkov {send_key}",
            source="tarkov",
            give_up_after_s=30 * 60,
        )
        if mode == "both" and result.status != "released":
            mark_notification_sent(_CATEGORY, f"{key}:solved")
        if result.status == "sent":
            logger.info("tarkov status sent: %s -> %d users", send_key, result.delivered)
