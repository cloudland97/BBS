"""Shared context injected into each loop module on startup."""

import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal
from collections.abc import Awaitable, Callable

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)


def within_window(now: datetime, target: datetime, *, minutes: int = 2) -> bool:
    """Return True if *now* falls within [target, target + minutes]."""
    return target <= now <= target + timedelta(minutes=minutes)


def alert_window_ok(
    now: datetime,
    hour: int,
    minute: int,
    category: str,
    key: str,
    *,
    minutes: int = 2,
) -> bool:
    """Claim the day key for this alert: True when inside the window and not yet sent.

    Claimed before the fetch so overlapping ticks cannot both send; release via alert_window_release."""
    from utils.db_storage import mark_notification_sent

    alert_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return within_window(now, alert_dt, minutes=minutes) and mark_notification_sent(category, key)


def within_catchup_horizon(
    now: datetime, hour: int, minute: int, until_hm: str, *, minutes: int = 2
) -> bool:
    """True once the alert window has closed but *now* is still at or before *until_hm* the same day.

    *minutes* must match the width passed to ``alert_window_ok`` or a dead zone opens."""
    alert_dt = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    until_hour, until_minute = (int(part) for part in until_hm.split(":"))
    until_dt = now.replace(hour=until_hour, minute=until_minute, second=0, microsecond=0)
    return now > alert_dt + timedelta(minutes=minutes) and now <= until_dt


def alert_window_release(category: str, key: str) -> None:
    """Release a claim taken by ``alert_window_ok`` so the window can retry."""
    from utils.db_storage import clear_notification_sent

    clear_notification_sent(category, key)


# Caps release-and-retry after zero-recipient sends (e.g. everyone DM-blocked); uncapped, a fast
# loop retries forever.
ZERO_DELIVERY_GIVE_UP_S = 15 * 60
# In-memory: a restart resets the budget, but the DM-block cache survives restarts.
_zero_delivery_attempts: dict[tuple[str, str], tuple[float, float, int]] = {}
_monotonic = time.monotonic
# A streak idle this long belongs to an earlier send (dateless counter keys carry over days).
_ZERO_DELIVERY_STALE_S = 6 * 3600


def note_zero_delivery(
    category: str, key: str | None, give_up_after_s: float = ZERO_DELIVERY_GIVE_UP_S
) -> bool:
    """Record one zero-delivery attempt for (category, key); key=None shares one bucket per category.

    True while the caller should keep retrying; False once 2+ attempts span give_up_after_s."""
    dict_key = (category, key)
    now = _monotonic()
    first_at, last_at, attempts = _zero_delivery_attempts.get(dict_key, (now, now, 0))
    if now - last_at > _ZERO_DELIVERY_STALE_S:
        first_at, attempts = now, 0
    attempts += 1
    _zero_delivery_attempts[dict_key] = (first_at, now, attempts)
    from utils.failure_alert import window_reached

    return not (attempts >= 2 and window_reached(now - first_at, give_up_after_s))


def clear_zero_delivery(category: str, key: str | None) -> None:
    """Forget the zero-delivery streak for (category, key) after a real
    delivery succeeds."""
    _zero_delivery_attempts.pop((category, key), None)


@dataclass(frozen=True)
class Delivery:
    """Outcome of one deliver_or_release call. delivered is the actual count
    (0 for every status except "sent")."""

    status: Literal["sent", "released", "gave_up", "duplicate", "skipped"]
    delivered: int


async def deliver_or_release(
    ctx: "LoopContext",
    *,
    category: str,
    key: str | None,
    uids: list[int],
    builder: Callable[[], "str | Card"],
    label: str,
    claim: bool = True,
    counter_key: str | None = None,
    source: str | None = None,
    give_up_after_s: float = ZERO_DELIVERY_GIVE_UP_S,
) -> Delivery:
    """Shared claim -> send -> release -> zero-delivery policy (claim=False: caller holds the claim).
    An exception releases the key (send_dms only raises before any delivery); zero deliveries release
    until give_up_after_s (2+ attempts). key=None items in one tick need distinct counter_keys."""
    from utils.db_storage import mark_notification_sent

    zero_key = counter_key if counter_key is not None else key

    if claim and key is not None and not mark_notification_sent(category, key):
        return Delivery("duplicate", 0)

    if not uids:
        return Delivery("skipped", 0)

    try:
        total_delivered = await ctx.send_dms(uids, builder(), label, source=source)
        total_delivered = total_delivered or 0
    except Exception as e:
        logger.error("%s send failed (key=%s): %s %s", label, key, type(e).__name__, e)
        if claim and key is not None:
            alert_window_release(category, key)
        return Delivery("released", 0)

    if total_delivered == 0:
        if note_zero_delivery(category, zero_key, give_up_after_s):
            if claim and key is not None:
                alert_window_release(category, key)
            logger.warning(
                "%s delivered to 0 users (key=%s) - releasing the dedupe key", label, key
            )
            return Delivery("released", 0)
        logger.warning(
            "%s giving up after %ds of zero-delivery attempts (key=%s) - keeping the dedupe key",
            label,
            give_up_after_s,
            key,
        )
        if not claim and key is not None:
            mark_notification_sent(category, key)
        clear_zero_delivery(category, zero_key)
        return Delivery("gave_up", 0)

    clear_zero_delivery(category, zero_key)
    if not claim and key is not None:
        mark_notification_sent(category, key)
    return Delivery("sent", total_delivered)


@dataclass
class LoopContext:
    bot: Any
    send_dms: Callable[..., Awaitable[int]]  # (uids, msg, label, source=None)
    update_presence: Callable[[], Awaitable[None]] | None = None
