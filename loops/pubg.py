import asyncio
import logging
from datetime import datetime, timedelta

from discord.ext import tasks

from config import KST, PUBG_ALERT_HOUR, PUBG_ALERT_MINUTE, PUBG_API_KEY
from loops.context import LoopContext, alert_window_ok, alert_window_release
from utils.decorators import loop_error_handler
from utils.loop_registry import get_definition, register
from utils.pubg_fetch import (
    _season_cache,
    fetch_pubg_season_stats,
    fetch_pubg_unreported_matches,
    get_pubg_subscribers,
    parse_created_at,
    pubg_wait_seconds,
    update_pubg_snapshot,
)
from utils.pubg_format import format_pubg_recent_summary, format_pubg_stats

logger = logging.getLogger(__name__)

_ctx: "LoopContext | None" = None
_GATE_MAX_WAIT_S = 180.0


def _reported_cutoff(snapshot: dict, now: datetime) -> "datetime | None":
    cutoff = parse_created_at(snapshot.get("last_match_at") or "")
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
    global _ctx
    _ctx = ctx

    register(pubg_daily_loop, get_definition("pubg_daily_loop"))


@tasks.loop(seconds=60)
@loop_error_handler("pubg_daily_loop")
async def pubg_daily_loop():
    if _ctx is None:
        return
    now = datetime.now(KST)
    today = now.strftime("%Y-%m-%d")
    if not alert_window_ok(now, PUBG_ALERT_HOUR, PUBG_ALERT_MINUTE, "pubg_daily", today):
        return

    if not PUBG_API_KEY:
        return

    try:
        _season_cache.expire()
    except Exception as e:
        logger.debug("pubg_daily_loop: season cache expire failed: %s", e)

    try:
        subs = get_pubg_subscribers()
    except Exception:
        alert_window_release("pubg_daily", today)
        raise
    if not subs:
        return

    async def _process_subscriber(info: dict) -> None:
        uid_str = info["user_id"]
        try:
            account_id = info["account_id"]
            nickname = info.get("nickname", "?")
            uid = int(uid_str)

            snapshot = info.get("season_snapshot", {})
            cutoff = _reported_cutoff(snapshot, now)
            recent_matches, last_day_str = await fetch_pubg_unreported_matches(
                account_id, PUBG_API_KEY, cutoff
            )

            dated = [(parse_created_at(m.get("createdAt", "")), m) for m in recent_matches]
            new_matches = [
                (dt, m) for dt, m in dated if dt is not None and (cutoff is None or dt > cutoff)
            ]
            today_str = now.strftime("%m/%d")
            yesterday_str = (now - timedelta(days=1)).strftime("%m/%d")
            if (
                not last_day_str
                or not new_matches
                or (cutoff is None and last_day_str not in (today_str, yesterday_str))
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

            # The day is already claimed, so one failed call would drop the DM until tomorrow.
            season_stats = await fetch_pubg_season_stats(
                account_id, PUBG_API_KEY
            ) or await fetch_pubg_season_stats(account_id, PUBG_API_KEY)
            if not season_stats:
                logger.error("PUBG daily DM skipped (uid=%s): season stats unavailable", uid)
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
                logger.error("PUBG daily DM failed (uid=%s): %s %s", uid, type(e).__name__, e)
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
            logger.error("PUBG daily loop error (uid=%s): %s %s", uid_str, type(e).__name__, e)

    for info in subs:
        await _wait_for_room()
        await _process_subscriber(info)


async def _wait_for_room() -> None:
    """A subscriber takes up to 3 of the shared 9/min slots; starting only when 6 are free leaves
    a panel lookup (3 calls) room to answer during the run. Not forever: one user looking up
    nicknames every 20s keeps fewer than 6 free, and the daily DM would never start."""
    waited = 0.0
    while (wait := pubg_wait_seconds(6)) > 0 and waited < _GATE_MAX_WAIT_S:
        step = min(wait, _GATE_MAX_WAIT_S - waited)
        await asyncio.sleep(step)
        waited += step
