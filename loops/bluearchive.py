"""Blue Archive event loop: polls the Nexon forum for new event threads."""

import logging

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.bluearchive_fetch import (
    fetch_bluearchive_threads,
    get_bluearchive_subscribers,
)
from utils.bluearchive_format import format_bluearchive_alert
from utils.db_storage import _load_category, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.failure_alert import record_failure, record_success

logger = logging.getLogger(__name__)

_BURST_MAX = 10

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(bluearchive_loop, get_definition("bluearchive_loop"))


@tasks.loop(seconds=1800)
@loop_error_handler("bluearchive_loop")
async def bluearchive_loop():
    if _ctx is None:
        return

    threads = await fetch_bluearchive_threads()
    if not threads:
        return

    # First run: mark the backlog sent without DMs. bluearchive is exempt from the age
    # prune, so this check stays reliable across restarts.
    seen = _load_category("bluearchive")
    if not seen:
        for thread in threads:
            mark_notification_sent("bluearchive", str(thread["threadId"]))
        logger.info("bluearchive loop seeded %d existing threads (no alerts)", len(threads))
        return

    # A burst means the forum's ids churned (format change, reset), not 10+ real events: reseed, no DMs.
    fresh = [t for t in threads if str(t["threadId"]) not in seen]
    if len(fresh) > _BURST_MAX:
        for thread in fresh:
            mark_notification_sent("bluearchive", str(thread["threadId"]))
        logger.warning(
            "bluearchive loop reseeded %d fresh threads in one poll (no alerts)", len(fresh)
        )
        record_failure(
            "Blue Archive forum",
            after_s=0,
            detail=f"{len(fresh)} new items in one poll; reseeded without DMs",
        )
        return
    record_success("Blue Archive forum")

    uids = get_bluearchive_subscribers()
    if not uids:
        for thread in fresh:
            mark_notification_sent("bluearchive", str(thread["threadId"]))
        return

    for thread in threads:
        thread_id = thread["threadId"]
        _t = thread
        result = await deliver_or_release(
            _ctx,
            category="bluearchive",
            key=str(thread_id),
            uids=uids,
            builder=lambda th=_t: format_bluearchive_alert(th),
            label=f"bluearchive thread={thread_id}",
            source="bluearchive",
            give_up_after_s=60 * 60,
        )
        if result.status == "sent":
            logger.info(
                "bluearchive alert sent: thread=%s -> %d users",
                thread_id,
                result.delivered,
            )
