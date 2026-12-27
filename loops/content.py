import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime

import aiohttp
import discord
from discord.ext import tasks

from config import (
    FEED_ALERT_TIME,
    KST,
    MORNING_ALERT_HOUR,
    MORNING_ALERT_MINUTE,
    MORNING_CATCHUP_UNTIL_HM,
)
from loops.context import (
    LoopContext,
    alert_window_ok,
    alert_window_release,
    clear_zero_delivery,
    deliver_or_release,
    discord_up,
    within_catchup_horizon,
)
from utils import failure_alert, today_schedule
from utils.ark_fetch import ark_averages_empty, warm_ark_panel_data
from utils.db_storage import (
    clear_notification_sent,
    get_guild_channel_id,
    get_guild_feed_message,
    load_guild_settings,
    mark_notification_sent,
    set_guild_feed_message,
)
from utils.decorators import loop_error_handler
from utils.feed import FeedView
from utils.feed_fetch import collect_feed_data
from utils.loop_registry import get_definition, register
from utils.market_fetch import fetch_market_data
from utils.market_views import warm_click_stores
from utils.morning_fetch import fetch_morning_briefing
from utils.morning_format import format_morning_message
from utils.morning_subscribers import get_all_morning_subscribers
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)


_ctx: "LoopContext | None" = None

_morning_catchup_armed = False

_morning_retry: dict = {}
_MORNING_RETRY_S = 600


def setup(ctx: "LoopContext") -> None:
    global _ctx, _morning_catchup_armed
    _ctx = ctx
    _morning_catchup_armed = True

    register(morning_loop, get_definition("morning_loop"))
    register(feed_loop, get_definition("feed_loop"))


@tasks.loop(seconds=30)
@loop_error_handler("morning_loop")
async def morning_loop():
    if _ctx is None:
        return

    global _morning_catchup_armed
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")

    if _morning_retry:
        if _morning_retry["day"] != today or now.strftime("%H:%M") > MORNING_CATCHUP_UNTIL_HM:
            logger.error(
                "morning briefing retries ended undelivered day=%s groups=%d",
                _morning_retry["day"],
                len(_morning_retry["groups"]),
            )
            _morning_retry.clear()
        elif not discord_up(_ctx):
            _morning_retry["was_down"] = True
            _morning_retry["next_at"] = 0
            return
        elif time.monotonic() >= _morning_retry["next_at"]:
            await _retry_morning_groups()
            return

    if not alert_window_ok(now, MORNING_ALERT_HOUR, MORNING_ALERT_MINUTE, "morning_daily", today):
        if not _morning_catchup_armed or not within_catchup_horizon(
            now, MORNING_ALERT_HOUR, MORNING_ALERT_MINUTE, MORNING_CATCHUP_UNTIL_HM
        ):
            return
        # Spend the permit here, not on the process's first tick: a tick before
        # the horizon opens must leave the one attempt for a tick that can use it.
        claimed = mark_notification_sent("morning_daily", today)
        _morning_catchup_armed = False
        if not claimed:
            return
        logger.info("morning_loop: catch-up sending morning_daily for %s", today)

    try:
        all_subs = get_all_morning_subscribers()
        city_groups = _morning_city_groups(all_subs)
    except Exception:
        _morning_catchup_armed = True
        alert_window_release("morning_daily", today)
        raise
    schedule = await today_schedule.load_schedule(now)

    failed_groups: dict[tuple, list[int]] = {}
    for group_key, uids in city_groups.items():
        failed = await _send_morning_group(group_key, uids, schedule)
        if failed:
            failed_groups[group_key] = failed

    try:
        await _send_today_schedule(today, schedule, {int(uid) for uid in all_subs})
    except Exception as e:
        logger.error("today schedule send failed: %s %s", type(e).__name__, e)

    if failed_groups:
        # Nothing delivered: retry on the next tick (a brief 08:30 outage must not
        # cost 10 min) with the day key released, so a restart's catch-up can still
        # send; the retry reclaims it first. Partial failure keeps the key claimed.
        total = len(failed_groups) == len(city_groups) and all(
            len(failed) == len(city_groups[key]) for key, failed in failed_groups.items()
        )
        if total:
            alert_window_release("morning_daily", today)
        _morning_retry.clear()
        _morning_retry.update(
            day=today,
            groups=failed_groups,
            released=total,
            total=total,
            was_down=not discord_up(_ctx),
            next_at=time.monotonic() + (0 if total else _MORNING_RETRY_S),
        )


def _morning_city_groups(all_subs: dict) -> dict[tuple, list[int]]:
    city_groups: dict[tuple, list[int]] = defaultdict(list)
    for uid_str, info in all_subs.items():
        city_names = info["cities"]
        key = (tuple(sorted(city_names)), tuple(sorted(set(info["intl"]))))
        city_groups[key].append(int(uid_str))
    return city_groups


async def _retry_morning_groups() -> None:
    _morning_retry["next_at"] = time.monotonic() + _MORNING_RETRY_S
    day = _morning_retry["day"]
    if _morning_retry.get("released"):
        if not mark_notification_sent("morning_daily", day):
            _morning_retry.clear()
            return
        _morning_retry["released"] = False
    pending: dict[tuple, list[int]] = _morning_retry["groups"]
    attempted = len(pending)
    partial = False
    groups = _morning_city_groups(get_all_morning_subscribers())
    schedule = await today_schedule.load_schedule(datetime.now(KST))
    for group_key, failed_uids in list(pending.items()):
        current = set(groups.get(group_key, ()))
        uids = [u for u in failed_uids if u in current]
        still = await _send_morning_group(group_key, uids, schedule) if uids else []
        if still:
            partial = partial or len(still) < len(uids)
            pending[group_key] = still
        else:
            pending.pop(group_key, None)
    if not pending:
        _morning_retry.clear()
    elif _morning_retry.get("total") and len(pending) == attempted and not partial:
        alert_window_release("morning_daily", day)
        _morning_retry["released"] = True
    else:
        _morning_retry["total"] = False


async def _send_morning_group(
    group_key: tuple, uids: list[int], schedule: dict[int, list[str]]
) -> list[int]:
    city_key, intl_key = group_key
    group_label = f"{','.join(city_key) or 'default'}|{','.join(intl_key) or '-'}"
    try:
        cities = list(city_key) if city_key else None
        briefing = await fetch_morning_briefing(cities, list(intl_key))
    except Exception as e:
        logger.warning(
            "morning briefing group failed cities=%s: %s %s",
            list(city_key),
            type(e).__name__,
            e,
        )
        return list(uids)
    _special, intl_results, city_rows, _holidays = briefing
    if not any(r.get("aq") or r.get("wx") for r in (*intl_results, *city_rows)):
        logger.warning(
            "morning briefing: no source returned data cities=%s; group failed",
            list(city_key),
        )
        failure_alert.record_failure(f"Morning briefing data ({group_label})", after_s=0)
        return list(uids)
    failure_alert.record_success(f"Morning briefing data ({group_label})")

    parts: dict[str, list[int]] = defaultdict(list)
    for uid in uids:
        parts[today_schedule.section_text(schedule.get(uid))].append(uid)
    failed: list[int] = []
    for section, part_uids in parts.items():
        if not await _send_morning_part(group_label, part_uids, briefing, section):
            failed.extend(part_uids)
    return failed


async def _send_morning_part(
    group_label: str, uids: list[int], briefing: tuple, section: str
) -> bool:
    special, intl_results, city_rows, foreign_holidays = briefing

    def _build():
        card = format_morning_message(
            special, intl_results, city_rows, foreign_holidays=foreign_holidays
        )
        if section:
            card.sections.append(section)
        return card

    counter_key = (
        f"{group_label}:{today_schedule.section_hash(section)}" if section else group_label
    )
    try:
        result = await deliver_or_release(
            _ctx,
            category="morning",
            key=None,
            counter_key=counter_key,
            uids=uids,
            builder=_build,
            label="morning",
            source="morning",
            claim=False,
            give_up_after_s=2 * _MORNING_RETRY_S,
        )
    except Exception as e:
        logger.warning(
            "morning briefing part failed group=%s: %s %s", group_label, type(e).__name__, e
        )
        return False
    if result.status in ("released", "gave_up") and (
        _morning_retry.get("was_down") or not discord_up(_ctx)
    ):
        # Zero deliveries after an outage say nothing about blocked DMs (REST can stay down longer
        # than the socket), so they never use up the group's tries; it retries until 11:30.
        clear_zero_delivery("morning", counter_key)
        return False
    if result.status == "sent":
        logger.info(
            "morning briefing sent uids=%s group=%s -> %d delivered",
            uids,
            group_label,
            result.delivered,
        )
    return result.status != "released"


async def _send_today_schedule(
    today: str, schedule: dict[int, list[str]], morning_uids: set[int]
) -> None:
    parts: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for uid, lines in schedule.items():
        if lines and uid not in morning_uids:
            parts[tuple(lines)].append(uid)
    # Claimed before sending, so a restart's catch-up pass can never resend it.
    if not parts or not mark_notification_sent("today_sched", today):
        return
    # No retry path exists for this DM, so a zero-delivery part is reported, not released.
    missed: list[int] = []
    for lines, uids in parts.items():
        card = today_schedule.standalone_card(list(lines))
        text_id = today_schedule.section_hash("\n".join(lines))
        result = await deliver_or_release(
            _ctx,
            category="today_sched",
            key=None,
            counter_key=f"today_sched:{text_id}",
            uids=uids,
            builder=lambda card=card: card,
            label="today_sched",
            claim=False,
        )
        if result.status == "released":
            missed.extend(uids)
    if missed:
        logger.error("today schedule DM not delivered to %d subscriber(s)", len(missed))


_missing_feed_channels: dict[int, str] = {}
_click_stores_warmed = False


@tasks.loop(minutes=10)
@loop_error_handler("feed_loop")
async def feed_loop():
    global _click_stores_warmed
    if _ctx is None:
        return
    if ark_averages_empty():
        fire_and_forget(warm_ark_panel_data(), "ark_panel_boot_warm")
    if not _click_stores_warmed:
        _click_stores_warmed = True
        fire_and_forget(warm_click_stores(), "click_stores_boot_warm")
    now = datetime.now(KST)
    h, m = map(int, FEED_ALERT_TIME.split(":"))
    alert_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)

    today = now.strftime("%Y-%m-%d")

    settings = load_guild_settings()
    guilds_with_feed = [gid for gid, entry in settings.items() if entry.get("channel_id")]
    if not guilds_with_feed:
        try:
            await fetch_market_data(fresh=True)
        except Exception as e:
            logger.warning("feed_loop market warm failed: %s %s", type(e).__name__, e)
        return

    data = await collect_feed_data()
    view = FeedView(data, now)

    past_alert = now >= alert_dt
    sem = asyncio.Semaphore(20)

    async def _update_guild(guild_id_str: str) -> None:
        source = f"Feed edit ({guild_id_str})"
        async with sem:
            try:
                # /bbset may have moved the feed while collect_feed_data ran.
                feed_channel_id = get_guild_channel_id(int(guild_id_str))
                if not feed_channel_id:
                    return
                channel = _ctx.bot.get_channel(feed_channel_id)
                if not channel and _ctx.bot.get_guild(int(guild_id_str)) is None:
                    # The bot is no longer in that server. Not paged: anyone able to add the bot
                    # could otherwise leave the operator a daily alert by adding and removing
                    # it. The row stays, so the feed resumes if the bot is invited back.
                    return
                if not channel:
                    failure_alert.record_failure(
                        source, after_s=50 * 60, detail=f"channel {feed_channel_id} not found"
                    )
                    if _missing_feed_channels.get(feed_channel_id) != today:
                        _missing_feed_channels[feed_channel_id] = today
                        logger.warning(
                            "feed_loop: channel %s not found for guild %s",
                            feed_channel_id,
                            guild_id_str,
                        )
                    return

                msg_id = get_guild_feed_message(int(guild_id_str))
                day_key = f"{today}:{guild_id_str}"
                if msg_id:
                    try:
                        await channel.get_partial_message(msg_id).edit(view=view)
                        failure_alert.record_success(source)
                        logger.debug(
                            "feed_loop: edited message %s in guild %s", msg_id, guild_id_str
                        )
                    except discord.NotFound:
                        set_guild_feed_message(int(guild_id_str), 0)
                        msg_id = None

                if not msg_id:
                    if not past_alert:
                        return
                    if not mark_notification_sent("feed_daily", day_key):
                        return
                    post_source = f"Feed post ({guild_id_str})"
                    try:
                        msg = await channel.send(view=view, silent=True)
                    except (discord.Forbidden, discord.NotFound, aiohttp.ClientConnectorError):
                        clear_notification_sent("feed_daily", day_key)
                        raise
                    except Exception as e:
                        # May have posted anyway (5xx, timeout): the claim stays, so no duplicate
                        # and no retry today.
                        failure_alert.record_failure(
                            post_source, after_s=0, detail=f"{type(e).__name__}: {e}"
                        )
                        raise
                    failure_alert.record_success(source)
                    failure_alert.record_success(post_source)
                    set_guild_feed_message(int(guild_id_str), msg.id)
                    logger.info("feed_loop: sent new message %s in guild %s", msg.id, guild_id_str)

            except Exception as e:
                failure_alert.record_failure(
                    source, after_s=50 * 60, detail=f"{type(e).__name__}: {e}"
                )
                logger.warning("feed_loop guild %s error: %s %s", guild_id_str, type(e).__name__, e)

    await asyncio.gather(*[_update_guild(gid) for gid in guilds_with_feed], return_exceptions=True)
