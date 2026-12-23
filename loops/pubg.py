"""PUBG daily stats loop -- runs at 10:00 KST."""

import asyncio
import logging
from datetime import datetime, timedelta

from discord.ext import tasks

from config import KST, PUBG_ALERT_HOUR, PUBG_ALERT_MINUTE, PUBG_API_KEY
from utils.decorators import loop_error_handler
from utils.pubg import (
    get_pubg_subscribers,
    fetch_pubg_season_stats,
    fetch_pubg_recent_matches_last_day,
    format_pubg_stats,
    format_pubg_recent_summary,
    pubg_wait_seconds,
    update_pubg_snapshot,
)
from loops.context import LoopContext, alert_window_ok

logger = logging.getLogger(__name__)

# Module-level context — set via setup()
_ctx: "LoopContext | None" = None


def _parse_created_at(created_at: str) -> "datetime | None":
    try:
        return datetime.fromisoformat(created_at.replace("Z", "+00:00")).astimezone(KST)
    except Exception:
        return None


def _reported_cutoff(snapshot: dict, now: datetime) -> "datetime | None":
    """Return the createdAt of the newest match already reported, or None if none.

    A legacy snapshot holding only "last_match_date" (MM/DD) counts as reported up to that day's end.
    """
    cutoff = _parse_created_at(snapshot.get("last_match_at") or "")
    if cutoff is not None:
        return cutoff
    legacy = snapshot.get("last_match_date")
    if not legacy:
        return None
    try:
        month, day = (int(x) for x in legacy.split("/"))
        end = datetime(now.year, month, day, 23, 59, 59, 999999, tzinfo=KST)
        if end.date() > now.date():
            end = end.replace(year=now.year - 1)
        return end
    except ValueError:
        return None


def setup(ctx: "LoopContext") -> None:
    """Store shared context needed by the loop."""
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(pubg_daily_loop, get_definition("pubg_daily_loop"))


@tasks.loop(seconds=60)
@loop_error_handler("pubg_daily_loop")
async def pubg_daily_loop():
    """At 10:00 KST, DM season stats plus matches newer than the last reported one."""
    if _ctx is None:
        return
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    if not alert_window_ok(now, PUBG_ALERT_HOUR, PUBG_ALERT_MINUTE, "pubg_daily", today, minutes=2):
        return

    if not PUBG_API_KEY:
        return

    try:
        from utils.pubg_fetch import _season_cache

        _season_cache.clear()
    except Exception as e:
        logger.debug("pubg_daily_loop: season cache clear failed: %s", e)

    subs = get_pubg_subscribers()
    if not subs:
        return

    async def _process_subscriber(info: dict) -> None:
        uid_str = info["user_id"]
        try:
            account_id = info["account_id"]
            nickname = info.get("nickname", "?")
            uid = int(uid_str)

            # Matches first: an idle subscriber then costs one rate-limited call instead of three.
            recent_matches, last_day_str, _prev_day_str = await fetch_pubg_recent_matches_last_day(
                account_id, PUBG_API_KEY
            )

            # Skip if the most recent match is older than yesterday (no activity today/yesterday),
            # then keep only matches strictly newer than the newest one already reported.
            snapshot = info.get("season_snapshot", {})
            cutoff = _reported_cutoff(snapshot, now)
            dated = [(_parse_created_at(m.get("createdAt", "")), m) for m in recent_matches]
            new_matches = [
                (dt, m) for dt, m in dated if dt is not None and (cutoff is None or dt > cutoff)
            ]
            today_str = now.strftime("%m/%d")
            yesterday_str = (now - timedelta(days=1)).strftime("%m/%d")
            if (
                not last_day_str
                or not new_matches
                or last_day_str not in (today_str, yesterday_str)
            ):
                logger.info(
                    "PUBG daily skip uid=%s account=%s: last_match=%s cutoff=%s new=%d today=%s",
                    uid_str,
                    account_id,
                    last_day_str,
                    cutoff.isoformat() if cutoff else None,
                    len(new_matches),
                    today_str,
                )
                return

            season_stats = await fetch_pubg_season_stats(account_id, PUBG_API_KEY)
            if not season_stats:
                return

            first_day = min(dt for dt, _ in new_matches).strftime("%m/%d")
            newest_dt, newest = max(new_matches, key=lambda pair: pair[0])
            newest_day = newest_dt.strftime("%m/%d")
            date_range = newest_day if first_day == newest_day else f"{first_day}~{newest_day}"
            recent_section = format_pubg_recent_summary(
                [m for _, m in new_matches],
                season_stats["normal"],
                season_stats["ranked"],
                date_range=date_range,
            )
            card = format_pubg_stats(
                season_stats["normal"], season_stats["ranked"], nickname, recent_section
            )

            try:
                delivered = await _ctx.send_dms([uid], card, "pubg_daily", source="pubg")
            except Exception as e:
                logger.warning("PUBG daily DM failed (uid=%s): %s %s", uid, type(e).__name__, e)
                return
            if not delivered:
                logger.warning(
                    "PUBG daily DM not delivered (uid=%s account=%s); snapshot kept",
                    uid,
                    account_id,
                )
                return
            logger.info("PUBG daily DM sent to uid=%s account=%s", uid, account_id)
            new_snapshot = {
                **snapshot,
                "last_match_date": newest_day,
                "last_match_at": newest["createdAt"],
            }
            update_pubg_snapshot(uid, account_id, new_snapshot)

        except Exception as e:
            logger.warning("PUBG daily loop error (uid=%s): %s %s", uid_str, type(e).__name__, e)

    # A subscriber takes up to 3 of the shared 9/min slots; starting only when 6 are free
    # leaves a panel lookup (3 calls) room to answer during the run.
    for info in subs:
        while (wait := pubg_wait_seconds(6)) > 0:
            await asyncio.sleep(wait)
        await _process_subscriber(info)
