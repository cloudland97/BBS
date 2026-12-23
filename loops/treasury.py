"""Treasury alert loop: polls SEC EDGAR for new Strategy BTC purchase/sale 8-Ks."""

import logging

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.db_storage import clear_notification_sent, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.tasks import fire_and_forget
from utils.treasury_sec import (
    check_new_purchases,
    get_treasury_subscribers,
    purchase_card,
    filings_store_due,
    warm_filings_store,
    invalidate_filings_store,
)
from utils.treasury_fetch import fetch_treasury_data

logger = logging.getLogger(__name__)

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(treasury_loop, get_definition("treasury_loop"))


@tasks.loop(minutes=30)
@loop_error_handler("treasury_loop")
async def treasury_loop():
    if _ctx is None:
        return

    purchases = await check_new_purchases()
    try:
        await _send_purchases(purchases)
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


async def _send_purchases(purchases: list[dict]) -> None:
    if not purchases:
        return

    uids = get_treasury_subscribers()
    if not uids:
        # No audience: drop on fetch instead of re-fetching every poll.
        for purchase in purchases:
            for key in purchase["_claim_keys"]:
                mark_notification_sent("treasury", key)
        return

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
