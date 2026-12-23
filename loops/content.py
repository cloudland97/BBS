"""Content background loops: morning_loop, feed_loop."""

import asyncio
import logging
import time
from collections import defaultdict
from datetime import datetime

import discord

from discord.ext import tasks

from config import (
    FEED_ALERT_TIME,
    KST,
    MORNING_ALERT_HOUR,
    MORNING_ALERT_MINUTE,
    MORNING_CATCHUP_UNTIL_HM,
)
from utils import (
    collect_feed_data,
    fetch_morning_briefing,
    format_morning_message,
    FeedView,
    get_all_morning_subscribers,
    get_guild_feed_message,
    set_guild_feed_message,
)
from utils import failure_alert
from utils.market_fetch import fetch_market_data
from utils.db_storage import clear_notification_sent, mark_notification_sent
from utils.ark_fetch import warm_ark_panel_data
from utils.market_views import warm_click_stores
from utils.decorators import loop_error_handler
from utils.tasks import fire_and_forget
from loops.context import (
    LoopContext,
    alert_window_ok,
    alert_window_release,
    deliver_or_release,
    within_catchup_horizon,
)
from utils.storage import load_guild_settings
from utils import today_schedule

logger = logging.getLogger(__name__)


_ctx: "LoopContext | None" = None

# One catch-up attempt per process per loop: spent by the first tick that
# reaches the catch-up decision, so a broken upstream cannot be retried every 30s.
_morning_catchup_armed = False

# {"day", "groups": {group key: uids it failed for}, "next_at": monotonic}; in memory, so a restart drops it.
_morning_retry: dict = {}
_MORNING_RETRY_S = 600


def setup(ctx: "LoopContext") -> None:
    """Store shared context needed by loops in this module."""
    global _ctx, _morning_catchup_armed
    _ctx = ctx
    _morning_catchup_armed = True

    from utils.loop_registry import register, get_definition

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
        # Expire only past the horizon: within_catchup_horizon is also False inside the 08:30 window.
        if _morning_retry["day"] != today or now.strftime("%H:%M") > MORNING_CATCHUP_UNTIL_HM:
            logger.error(
                "morning briefing retries ended undelivered day=%s groups=%d",
                _morning_retry["day"],
                len(_morning_retry["groups"]),
            )
            _morning_retry.clear()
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
        _morning_catchup_armed = False
        if not mark_notification_sent("morning_daily", today):
            return
        logger.info("morning_loop: catch-up sending morning_daily for %s", today)

    all_subs = get_all_morning_subscribers()
    schedule = await today_schedule.load_schedule(now)
    city_groups = _morning_city_groups(all_subs)

    failed_groups: dict[tuple, list[int]] = {}
    for group_key, uids in city_groups.items():
        failed = await _send_morning_group(group_key, uids, schedule)
        if failed:
            failed_groups[group_key] = failed

    try:
        await _send_today_schedule(today, schedule, {int(uid) for uid in all_subs})
    except Exception as e:
        # Must not skip the morning retry bookkeeping below.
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
            next_at=time.monotonic() + (0 if total else _MORNING_RETRY_S),
        )


def _morning_city_groups(all_subs: dict) -> dict[tuple, list[int]]:
    """Group subscribers by KR + world city combination: each distinct set gets its own card."""
    city_groups: dict[tuple, list[int]] = defaultdict(list)
    for uid_str, info in all_subs.items():
        city_names = info["cities"]
        key = (tuple(sorted(city_names)), tuple(sorted(set(info["intl"]))))
        city_groups[key].append(int(uid_str))
    return city_groups


async def _retry_morning_groups() -> None:
    """Re-send today's failed groups to their original uids only, minus anyone who left the group."""
    _morning_retry["next_at"] = time.monotonic() + _MORNING_RETRY_S
    day = _morning_retry["day"]
    if _morning_retry.get("released"):
        if not mark_notification_sent("morning_daily", day):
            # The window or a catch-up pass took the key and sent to everyone.
            _morning_retry.clear()
            return
        _morning_retry["released"] = False
    pending: dict[tuple, list[int]] = _morning_retry["groups"]
    attempted = len(pending)
    partial = False
    groups = _morning_city_groups(get_all_morning_subscribers())
    schedule = await today_schedule.load_schedule(datetime.now(KST))
    for group_key, failed_uids in list(pending.items()):
        # A uid that joined the group after the pass may already have today's briefing.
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
        # Nobody has had today's briefing yet: hand the key back again (restart-safe).
        alert_window_release("morning_daily", day)
        _morning_retry["released"] = True
    else:
        # Someone got it, so a full pass could double-send: the key stays claimed.
        _morning_retry["total"] = False


async def _send_morning_group(
    group_key: tuple, uids: list[int], schedule: dict[int, list[str]]
) -> list[int]:
    """Send one group's briefing, split by schedule section; returns the uids it failed for."""
    city_key, intl_key = group_key
    # Per group: a sibling group's success must not announce this one as recovered.
    group_label = f"{','.join(city_key) or 'default'}|{','.join(intl_key) or '-'}"
    # Per-group try, so one city group with a broken upstream cannot cancel
    # the loop body and cost every remaining group that day's briefing.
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
    # A failed source leaves its row with aq/wx None, so test values, not rows.
    if not any(r.get("aq") or r.get("wx") for r in (*intl_results, *city_rows)):
        logger.warning(
            "morning briefing: no source returned data cities=%s; group failed",
            list(city_key),
        )
        # The retry window is short, so the operator must hear about a skipped group.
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
    """Send one briefing variant; False when it must be retried (gave_up counts as done)."""
    special, intl_results, city_rows, foreign_holidays = briefing

    def _build():
        card = format_morning_message(
            special, intl_results, city_rows, foreign_holidays=foreign_holidays
        )
        if section:
            card.sections.append(section)
        return card

    # counter_key isolates each group's and schedule variant's zero-delivery streak (H-01).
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
            # Partial-failure retries are _MORNING_RETRY_S apart; this allows at least three attempts.
            give_up_after_s=2 * _MORNING_RETRY_S,
        )
    except Exception as e:
        logger.warning(
            "morning briefing part failed group=%s: %s %s", group_label, type(e).__name__, e
        )
        return False
    if result.status == "sent":
        logger.info(
            "morning briefing sent uids=%s group=%s -> %d delivered",
            uids,
            group_label,
            result.delivered,
        )
    # gave_up is deliberately excluded (M-01): it already
    # keeps the key claimed, so it must not also fail the pass.
    return result.status != "released"


async def _send_today_schedule(
    today: str, schedule: dict[int, list[str]], morning_uids: set[int]
) -> None:
    """Standalone schedule DM for subscribers without a morning briefing, one send per distinct text."""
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


# channel_id → date already logged as missing, so one broken channel cannot
# write 144 warning lines a day.
_missing_feed_channels: dict[int, str] = {}
_ark_panel_warmed = False


async def _drop_legacy_feed(channel, msg_id: int, guild_id_str: str, day_key: str) -> bool:
    """True when *msg_id* is a classic (non-V2) feed message, now deleted and unclaimed for today."""
    try:
        message = await channel.fetch_message(msg_id)
    except discord.HTTPException as e:
        logger.warning("feed_loop: fetch of feed message %s failed: %s", msg_id, type(e).__name__)
        return False
    if message.flags.components_v2:
        return False
    try:
        await message.delete()
    except discord.NotFound:
        pass
    except discord.HTTPException as e:
        # Still there: re-posting now would leave two feed messages in the channel.
        logger.warning("feed_loop: legacy feed %s delete failed: %s", msg_id, type(e).__name__)
        return False
    set_guild_feed_message(int(guild_id_str), 0)
    clear_notification_sent("feed_daily", day_key)
    logger.info("feed_loop: dropped legacy feed message %s in guild %s", msg_id, guild_id_str)
    return True


@tasks.loop(minutes=10)
@loop_error_handler("feed_loop")
async def feed_loop():
    global _ark_panel_warmed
    if _ctx is None:
        return
    if not _ark_panel_warmed:
        # Once after boot, so the first panel clicks already have stored data.
        _ark_panel_warmed = True
        fire_and_forget(warm_ark_panel_data(), "ark_panel_boot_warm")
        fire_and_forget(warm_click_stores(), "click_stores_boot_warm")
    now = datetime.now(KST)
    h, m = map(int, FEED_ALERT_TIME.split(":"))
    alert_dt = now.replace(hour=h, minute=m, second=0, microsecond=0)

    today = now.strftime("%Y-%m-%d")

    settings = load_guild_settings()
    guilds_with_feed = [
        (gid, entry["channel_id"]) for gid, entry in settings.items() if entry.get("channel_id")
    ]
    if not guilds_with_feed:
        # No feed to post, but the market store still has to stay warm for panel clicks.
        try:
            await fetch_market_data(fresh=True)
        except Exception as e:
            logger.warning("feed_loop market warm failed: %s %s", type(e).__name__, e)
        return

    data = await collect_feed_data()
    view = FeedView(data, now)

    past_alert = now >= alert_dt
    sem = asyncio.Semaphore(20)

    async def _update_guild(guild_id_str: str, feed_channel_id: int) -> None:
        source = f"Feed edit ({guild_id_str})"
        async with sem:
            try:
                channel = _ctx.bot.get_channel(feed_channel_id)
                if not channel:
                    failure_alert.record_failure(
                        source, after_s=50 * 60, detail=f"channel {feed_channel_id} not found"
                    )
                    # Deleted channel needs an operator reset; a cold cache
                    # recovers on the next tick because the day key is untouched.
                    # Once a day per channel: the loop runs every 10 minutes.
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
                    # Edit in place: Discord updates the card where it stands,
                    # avoiding a delete+send for content the edit already shows.
                    try:
                        # Partial message: one edit call; a deleted message still raises NotFound.
                        # V2 message: view only, Discord rejects content/embed alongside it.
                        await channel.get_partial_message(msg_id).edit(view=view)
                        failure_alert.record_success(source)
                        logger.debug(
                            "feed_loop: edited message %s in guild %s", msg_id, guild_id_str
                        )
                    except discord.NotFound:
                        # The message is gone (deleted by hand or channel purge):
                        # forget it and fall through to post a new one.
                        set_guild_feed_message(int(guild_id_str), 0)
                        msg_id = None
                    except discord.Forbidden:
                        raise
                    except discord.HTTPException:
                        # A pre-V2 embed message: discord.py converts it in place when content
                        # and embed are cleared explicitly (Message.edit docs). Only if that
                        # also fails is the old message dropped and re-posted.
                        try:
                            await channel.get_partial_message(msg_id).edit(
                                content=None, embed=None, view=view
                            )
                            failure_alert.record_success(source)
                            logger.info("feed_loop: converted feed %s to a V2 card", msg_id)
                        except (discord.NotFound, discord.Forbidden):
                            raise
                        except discord.HTTPException:
                            if not await _drop_legacy_feed(channel, msg_id, guild_id_str, day_key):
                                raise
                            msg_id = None

                if not msg_id:
                    # Initial post: only after alert_dt and not yet sent today.
                    # Key is per guild so one guild posting does not consume the
                    # day key for the rest.
                    if not past_alert:
                        return
                    if not mark_notification_sent("feed_daily", day_key):
                        return
                    try:
                        msg = await channel.send(view=view, silent=True)
                    except (discord.Forbidden, discord.NotFound):
                        # Definitely not posted: release the claim so the next tick retries.
                        # A 5xx may have posted anyway, so it keeps the claim (no duplicate post).
                        clear_notification_sent("feed_daily", day_key)
                        raise
                    failure_alert.record_success(source)
                    set_guild_feed_message(int(guild_id_str), msg.id)
                    logger.info("feed_loop: sent new message %s in guild %s", msg.id, guild_id_str)

            except discord.HTTPException as e:
                # Forbidden is an HTTPException subclass.
                failure_alert.record_failure(
                    source, after_s=50 * 60, detail=f"{type(e).__name__}: {e}"
                )
                logger.warning("feed_loop guild %s error: %s %s", guild_id_str, type(e).__name__, e)
            except Exception as e:
                failure_alert.record_failure(
                    source, after_s=50 * 60, detail=f"{type(e).__name__}: {e}"
                )
                logger.warning("feed_loop guild %s error: %s %s", guild_id_str, type(e).__name__, e)

    await asyncio.gather(
        *[_update_guild(gid, ch) for gid, ch in guilds_with_feed], return_exceptions=True
    )
