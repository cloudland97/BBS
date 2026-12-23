"""epic_free_loop: DM Epic Games Store free-game subscribers when the weekly free games switch."""

import logging
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.db_storage import _load_category, clear_notification_sent, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.epic_fetch import fetch_epic_free_games, get_epic_subscribers
from utils.epic_format import format_epic_free, format_epic_reminder
from utils.failure_alert import record_failure

logger = logging.getLogger(__name__)

_CATEGORY = "epic"
_SEED_KEY = "seeded"
_BURST_MAX = 5
_SWITCH_GRACE = timedelta(minutes=30)
_REMIND_WINDOW = timedelta(hours=24)
_REMIND_MIN_LEFT = timedelta(minutes=30)
_REMIND_MIN_SPAN = timedelta(hours=48)
# Free games switch on the hour, so only the first two 10-min ticks of each hour poll.
_POLL_MINUTES = 20

_ctx: "LoopContext | None" = None
# Poll on any tick: the first after boot, and while a fetch, switch or send is unfinished.
_recheck = True


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(epic_free_loop, get_definition("epic_free_loop"))


def _game_key(game: dict) -> str:
    return f"{game['id']}:{game['start'].isoformat()}"


async def _remind_ending(games: list[dict]) -> bool:
    """One DM for weekly free games ending within 24 h, each claimed once; True when it needs a retry."""
    if _ctx is None:
        return False
    now = datetime.now(timezone.utc)
    due = [
        g
        for g in games
        if now + _REMIND_MIN_LEFT < g["end"] <= now + _REMIND_WINDOW
        and g["end"] - g["start"] > _REMIND_MIN_SPAN
    ]
    claimed_games = [g for g in due if mark_notification_sent(_CATEGORY, "remind:" + _game_key(g))]
    if not claimed_games:
        return False
    keys = ["remind:" + _game_key(g) for g in claimed_games]
    uids = get_epic_subscribers()
    if not uids:
        return False
    result = await deliver_or_release(
        _ctx,
        category=_CATEGORY,
        key=None,
        uids=uids,
        builder=lambda: format_epic_reminder(claimed_games),
        label="epic reminder",
        source="epic",
        claim=False,
        counter_key="remind:" + ",".join(keys),
        give_up_after_s=20 * 60,
    )
    if result.status == "released":
        for key in keys:
            clear_notification_sent(_CATEGORY, key)
        return True
    if result.status == "sent":
        logger.info(
            "epic reminder sent: %d games -> %d users", len(claimed_games), result.delivered
        )
    return False


@tasks.loop(seconds=600)
@loop_error_handler("epic_free_loop")
async def epic_free_loop():
    global _recheck
    if _ctx is None:
        return
    if not _recheck and datetime.now(timezone.utc).minute >= _POLL_MINUTES:
        return
    _recheck = True
    _recheck = await _check_free_games()


async def _check_free_games() -> bool:
    """One poll; True when the next tick must poll again instead of waiting for the next hour."""
    fetched = await fetch_epic_free_games()
    if fetched is None:
        return True
    games, upcoming = fetched

    seen = _load_category(_CATEGORY)
    if _SEED_KEY not in seen:
        mark_notification_sent(_CATEGORY, _SEED_KEY)
        for game in games:
            mark_notification_sent(_CATEGORY, _game_key(game))
        logger.info("epic free loop seeded %d free games (no alerts)", len(games))
        return False

    retry = await _remind_ending(games)

    # Epic flips the weekly games one by one; wait for every due game so the switch is one DM.
    now = datetime.now(timezone.utc)
    if any(u["start"] <= now < u["start"] + _SWITCH_GRACE for u in upcoming):
        return True
    fresh = [g for g in games if _game_key(g) not in seen]
    if not fresh:
        return retry
    if len(fresh) > _BURST_MAX:
        for game in fresh:
            mark_notification_sent(_CATEGORY, _game_key(game))
        logger.warning("epic free loop reseeded %d new games in one tick (no alerts)", len(fresh))
        # Own source name: the fetch's record_success("Epic") would send a false recovery notice.
        record_failure(
            "Epic burst",
            after_s=0,
            detail=f"{len(fresh)} new free games in one tick; reseeded without DMs",
        )
        return retry

    claimed_games = [g for g in fresh if mark_notification_sent(_CATEGORY, _game_key(g))]
    if not claimed_games:
        return retry
    claimed = [_game_key(g) for g in claimed_games]
    later = [u for u in upcoming if u["start"] > now]
    uids = get_epic_subscribers()
    if not uids:
        return retry
    result = await deliver_or_release(
        _ctx,
        category=_CATEGORY,
        key=None,
        uids=uids,
        builder=lambda: format_epic_free(claimed_games, later),
        label="epic free",
        source="epic",
        claim=False,
        counter_key="batch:" + ",".join(claimed),
        give_up_after_s=20 * 60,
    )
    if result.status == "released":
        for key in claimed:
            clear_notification_sent(_CATEGORY, key)
        return True
    if result.status == "sent":
        logger.info("epic free sent: %d games -> %d users", len(claimed), result.delivered)
    return retry
