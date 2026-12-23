"""Booth free-asset loop: polls the booth-signal feed for new free items."""

import logging

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.booth_fetch import (
    classify_events,
    fetch_booth_events,
    get_booth_subscribers,
    get_booth_subscribers_by_kind,
    group_events_by_source,
)
from utils.booth_format import format_booth_alert
from utils.db_storage import _load_category, has_notification_key, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.failure_alert import record_failure, record_success

logger = logging.getLogger(__name__)

_BURST_MAX = 10

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(booth_loop, get_definition("booth_loop"))


_ZERO_DELIVERY_GIVE_UP_S = 4 * 15 * 60


@tasks.loop(seconds=900)  # the upstream Android client's minimum refresh interval
@loop_error_handler("booth_loop")
async def booth_loop():
    if _ctx is None:
        return

    events = await fetch_booth_events()
    if not events:
        return

    # First run (no booth keys yet): mark the backlog sent without DMs; new subscribers get a
    # catch-up DM at subscribe time. Age-pruning the sha256 keys later re-seeds silently.
    already_sent = _load_category("booth")
    if not already_sent:
        for event in events:
            mark_notification_sent("booth", event["eventId"])
        logger.info("booth loop seeded %d existing events (no alerts)", len(events))
        return

    fresh = [e for e in events if e["eventId"] not in already_sent]
    groups = group_events_by_source(fresh)
    # One post carries 13-19 items, so a burst is 10+ source posts (keys churned), not items: reseed, no DMs.
    if len(groups) > _BURST_MAX:
        for event in fresh:
            mark_notification_sent("booth", event["eventId"])
        logger.warning(
            "booth loop reseeded %d fresh events in %d posts (no alerts)", len(fresh), len(groups)
        )
        record_failure(
            "Booth feed",
            after_s=0,
            detail=f"{len(groups)} new posts in one poll; reseeded without DMs",
        )
        return
    record_success("Booth feed")
    if not fresh:
        return

    # No subscribers: still mark fresh events seen, since a later subscriber's
    # welcome DM already lists the current feed.
    uids = get_booth_subscribers()
    if not uids:
        for event in fresh:
            mark_notification_sent("booth", event["eventId"])
        return

    by_kind = _audiences(uids)
    kinds = await classify_events(fresh) if (by_kind["char"] or by_kind["world"]) else {}

    # One community post announces several items at once: one DM per audience per
    # group. Items are marked per (event, audience) after the send, so a retry
    # re-sends only what that audience has not received.
    for group in groups:
        group_key = group[0].get("sourcePageId") or group[0]["eventId"]
        settled = True
        for aud, aud_uids in by_kind.items():
            if aud == "all":
                evs = group
            else:
                evs = [e for e in group if kinds.get(e["eventId"]) in (aud, None)]
            evs = [e for e in evs if not has_notification_key("booth_aud", f"{e['eventId']}:{aud}")]
            if not aud_uids or not evs:
                continue
            result = await deliver_or_release(
                _ctx,
                category="booth_aud",
                key=None,
                claim=False,
                counter_key=f"{group_key}:{aud}",
                uids=aud_uids,
                builder=lambda evs=evs: format_booth_alert(evs),
                label=f"booth source={group_key} aud={aud}",
                source="booth",
                give_up_after_s=_ZERO_DELIVERY_GIVE_UP_S,
            )
            if result.status in ("sent", "gave_up"):
                for event in evs:
                    mark_notification_sent("booth_aud", f"{event['eventId']}:{aud}")
            if result.status == "released":
                settled = False
            elif result.status == "sent":
                logger.info(
                    "booth alert sent: source=%s aud=%s items=%d -> %d users",
                    group_key,
                    aud,
                    len(evs),
                    result.delivered,
                )
        if settled:
            for event in group:
                mark_notification_sent("booth", event["eventId"])


def _audiences(uids: list[int]) -> dict[str, list[int]]:
    """Split subscribers by kind; a uid missing from the kind table counts as "all"."""
    by_kind = get_booth_subscribers_by_kind()
    known = {u for lst in by_kind.values() for u in lst}
    by_kind["all"] = by_kind["all"] + [u for u in uids if u not in known]
    return by_kind
