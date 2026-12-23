"""Treasury alert loop: polls SEC EDGAR for new Strategy BTC purchase/sale 8-Ks."""

import logging
from datetime import datetime, timedelta

from discord.ext import tasks

from config import ET
from loops.context import LoopContext, deliver_or_release
from utils.db_storage import clear_notification_sent, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.tasks import fire_and_forget
from utils.treasury_sec import (
    check_new_purchases,
    get_treasury_subscribers,
    last_check_ok,
    purchase_card,
    filings_store_due,
    warm_filings_store,
    invalidate_filings_store,
)
from utils.treasury_fetch import fetch_treasury_data

logger = logging.getLogger(__name__)

_ctx: "LoopContext | None" = None
# Start of the last poll that read EDGAR cleanly and left no send to retry.
_clean_poll_at: datetime | None = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(treasury_loop, get_definition("treasury_loop"))


def _nothing_new_possible(now_et: datetime) -> bool:
    """True off EDGAR hours (weekdays 06:00-22:00 ET, 23:00 for late listings) once a clean poll ran after them."""
    if now_et.weekday() < 5 and 6 <= now_et.hour < 23:
        return False
    closed = now_et.replace(hour=23, minute=0, second=0, microsecond=0)
    if closed > now_et:
        closed -= timedelta(days=1)
    while closed.weekday() >= 5:
        closed -= timedelta(days=1)
    return _clean_poll_at is not None and _clean_poll_at >= closed


@tasks.loop(minutes=30)
@loop_error_handler("treasury_loop")
async def treasury_loop():
    global _clean_poll_at
    if _ctx is None:
        return
    now = datetime.now(ET)
    if _nothing_new_possible(now):
        fire_and_forget(_warm_stores(False), "treasury_warm")  # panel clicks read the stores
        return

    purchases = await check_new_purchases()
    try:
        retry = await _send_purchases(purchases)
        if last_check_ok() and not retry:
            _clean_poll_at = now
    finally:
        # Scheduled even if a send raised: its claims are already marked, so no later tick reports it.
        fire_and_forget(_warm_stores(bool(purchases)), "treasury_warm")


async def _warm_stores(new_filing: bool) -> None:
    # Filed 8-Ks never change: refetch the stored list only when empty, aged, or a new one landed.
    if new_filing or filings_store_due():
        if not await warm_filings_store() and new_filing:
            invalidate_filings_store()
    try:
        await fetch_treasury_data()
    except Exception as e:
        logger.warning("treasury holdings warm failed: %s %s", type(e).__name__, e)


async def _send_purchases(purchases: list[dict]) -> bool:
    """True when a released send needs another poll to retry it."""
    if not purchases:
        return False

    uids = get_treasury_subscribers()
    if not uids:
        # No audience: drop on fetch instead of re-fetching every poll.
        for purchase in purchases:
            for key in purchase["_claim_keys"]:
                mark_notification_sent("treasury", key)
        return False

    retry = False
    for purchase in purchases:
        _p = purchase
        dedup_key, alerted_key = purchase["_claim_keys"]
        # The fetch layer leaves both keys unmarked. Both are set before the send (a crash
        # mid-send then neither duplicates nor breaks the 8-K/A restatement check) and both
        # are cleared when the send is released so the next poll retries.
        mark_notification_sent("treasury", alerted_key)
        result = await deliver_or_release(
            _ctx,
            category="treasury",
            key=dedup_key,
            uids=uids,
            builder=lambda p=_p: purchase_card(p),
            label="treasury",
            source="treasury",
            give_up_after_s=60 * 60,
        )
        if result.status == "released":
            clear_notification_sent("treasury", alerted_key)
            retry = True
        if result.status == "sent":
            logger.info(
                "treasury alert sent: %s %s (%s) -> %d users",
                purchase["company_key"],
                purchase["date"],
                purchase["accession"],
                result.delivered,
            )
        elif result.status == "gave_up":
            # Zero-delivery budget exhausted: the filing is dropped for good, so ERROR.
            logger.error(
                "treasury alert send failed (%s/%s): status=%s delivered=%d",
                purchase.get("company_key"),
                purchase.get("accession"),
                result.status,
                result.delivered,
            )
    return retry
