import logging
from datetime import datetime, timedelta

from discord.ext import tasks

from config import KST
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
from utils.failure_alert import notify_reseed
from utils.loop_registry import get_definition, register

logger = logging.getLogger(__name__)

_BURST_MAX = 10

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    register(booth_loop, get_definition("booth_loop"))


_ZERO_DELIVERY_GIVE_UP_S = 4 * 15 * 60

# Each source post gives the same item a new eventId. Three calendar days cover the feed's 36h window;
# an item given away again later must still be announced.
_ITEM_DEDUPE_DAYS = 3


@tasks.loop(seconds=900)
@loop_error_handler("booth_loop")
async def booth_loop():
    if _ctx is None:
        return

    events = await fetch_booth_events()
    if not events:
        return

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
        notify_reseed("Booth feed", f"{len(fresh)} new items in {len(groups)} posts in one poll")
        return
    if not fresh:
        return

    uids = get_booth_subscribers()
    if not uids:
        for event in fresh:
            mark_notification_sent("booth", event["eventId"])
        return

    by_kind = _audiences(uids)
    kinds = await classify_events(fresh) if (by_kind["char"] or by_kind["world"]) else {}

    for group in groups:
        group_key = group[0].get("sourcePageId") or group[0]["eventId"]
        settled = True
        for aud, aud_uids in by_kind.items():
            if aud == "all":
                evs = group
            else:
                evs = [e for e in group if kinds.get(e["eventId"]) in (aud, None)]
            evs = [e for e in evs if not _event_sent(f"{e['eventId']}:{aud}")]
            evs = [e for e in evs if not _item_sent_recently(e, aud)]
            if not aud_uids or not evs:
                continue
            result = await deliver_or_release(
                _ctx,
                category="booth_aud",
                key=None,
                counter_key=f"{group_key}:{aud}",
                uids=aud_uids,
                builder=lambda evs=evs: format_booth_alert(evs),
                label=f"booth source={group_key} aud={aud}",
                source="booth",
                give_up_after_s=_ZERO_DELIVERY_GIVE_UP_S,
            )
            if result.status in ("sent", "gave_up"):
                keys = [f"{e['eventId']}:{aud}" for e in evs]
                if result.status == "sent":
                    keys += [_item_key(e, aud, 0) for e in evs if e.get("boothId")]
                _sent_keys.update(keys)
                for key in keys:
                    mark_notification_sent("booth_aud", key)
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


# Marked after the send, so a kill in the middle resends; with the DB marks alone a failing
# database would resend on every poll.
_sent_keys: set[str] = set()


def _event_sent(key: str) -> bool:
    return key in _sent_keys or has_notification_key("booth_aud", key)


def _item_key(event: dict, aud: str, days_ago: int) -> str:
    day = datetime.now(KST).date() - timedelta(days=days_ago)
    return f"item:{event['boothId']}:{aud}:{day.isoformat()}"


def _item_sent_recently(event: dict, aud: str) -> bool:
    if not event.get("boothId"):
        return False
    return any(_event_sent(_item_key(event, aud, n)) for n in range(_ITEM_DEDUPE_DAYS))


def _audiences(uids: list[int]) -> dict[str, list[int]]:
    by_kind = get_booth_subscribers_by_kind()
    known = {u for lst in by_kind.values() for u in lst}
    by_kind["all"] = by_kind["all"] + [u for u in uids if u not in known]
    return by_kind
