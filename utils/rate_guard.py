"""Per-user rate limit and temp-ban ladder for both slash (CommandTree) and component (View)
interaction_check paths. Window is in memory; bans and 48h strikes are in SQLite (survive restart)."""

import asyncio
import logging
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from config import RATE_LIMIT as _RATE_LIMIT
from config import RATE_WINDOW as _RATE_WINDOW
from utils.i18n import t as _t
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

# uid -> recent interaction timestamps (sliding window, resets on restart)
_user_cmd_times: dict[int, deque] = defaultdict(lambda: deque(maxlen=20))
# uid -> ban expiry (mirrored in the temp_bans table so restarts keep it)
_temp_banned: dict[int, datetime] = {}
# Monotonic time of the last failed ban load; None once a load succeeded.
_ban_load_failed_at: float | None = None
_BAN_RELOAD_S = 60.0


def init_temp_bans() -> None:
    """Load active temp bans from DB into memory; a failure is retried from check_user_rate."""
    global _ban_load_failed_at
    try:
        from utils.database import load_temp_bans

        for uid, expires_at in load_temp_bans().items():
            # A ban issued while the load was failing is newer than its stored row.
            _temp_banned.setdefault(uid, expires_at)
        _ban_load_failed_at = None
        if _temp_banned:
            logger.info("loaded %d active temp ban(s) from DB", len(_temp_banned))
    except Exception as e:
        _ban_load_failed_at = time.monotonic()
        logger.warning("failed to load temp bans from DB: %s", e)


def _retry_ban_load() -> None:
    """Re-run a failed ban load in the background, at most once per _BAN_RELOAD_S."""
    global _ban_load_failed_at
    now = time.monotonic()
    if _ban_load_failed_at is None or now - _ban_load_failed_at < _BAN_RELOAD_S:
        return
    _ban_load_failed_at = now
    fire_and_forget(asyncio.to_thread(init_temp_bans), "init_temp_bans")


async def _reply(interaction, msg: str) -> None:
    """Send a rejection notice, whichever response slot is still free."""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception as e:
        # The user sees Discord's "interaction failed" with no reason otherwise.
        logger.warning("rate-limit notice failed: %s %s", type(e).__name__, e)


async def check_user_rate(interaction, count: bool = True) -> bool:
    """Return True to let the interaction proceed, False if it is rate-limited.
    Both entry points share one window; ``count=False`` (local-only edit) checks the ban only."""
    uid = interaction.user.id
    now = datetime.now(timezone.utc)
    _retry_ban_load()

    if uid in _temp_banned:
        remaining = (_temp_banned[uid] - now).total_seconds()
        if remaining > 0:
            time_str = _t("cmd_time_fmt").format(
                mins=int(remaining // 60), secs=int(remaining % 60)
            )
            await _reply(interaction, _t("cmd_rate_limit").format(time_str=time_str))
            return False
        del _temp_banned[uid]
        try:
            from utils.database import delete_temp_ban

            fire_and_forget(asyncio.to_thread(delete_temp_ban, uid), "delete_temp_ban")
        except Exception as e:
            logger.warning("delete_temp_ban failed uid=%s: %s", uid, e)

    if not count:
        return True

    times = _user_cmd_times[uid]
    cutoff = now - timedelta(seconds=_RATE_WINDOW)
    while times and times[0] < cutoff:
        times.popleft()
    times.append(now)

    if len(times) < _RATE_LIMIT:
        return True

    # Repeat offenders escalate: strike count within 48h picks the duration
    # (5min -> 1h -> 24h). The strike write is awaited because the duration
    # depends on its result; it is one small local write.
    from utils.guardian import ban_duration_for_strikes

    strikes = 1
    try:
        from utils.database import record_ban_strike

        strikes = await asyncio.to_thread(record_ban_strike, uid)
    except Exception as e:
        logger.warning("record_ban_strike failed uid=%s: %s", uid, e)

    duration = ban_duration_for_strikes(strikes)
    expires_at = now + timedelta(seconds=duration)
    _temp_banned[uid] = expires_at
    logger.warning("temp ban applied: user=%s strike=%d duration=%ds", uid, strikes, duration)

    try:
        from utils.database import save_temp_ban

        fire_and_forget(asyncio.to_thread(save_temp_ban, uid, expires_at), "save_temp_ban")
    except Exception as e:
        logger.warning("save_temp_ban failed uid=%s: %s", uid, e)
    try:
        from utils.tg_notify import notify_temp_ban

        fire_and_forget(notify_temp_ban(uid, duration, strikes), "notify_temp_ban")
    except Exception as e:
        logger.warning("notify_temp_ban failed for user %s: %s", uid, e)

    if duration >= 3600:
        msg = _t("cmd_ban_escalated").format(hours=duration // 3600)
    else:
        msg = _t("cmd_rate_limit_5m")
    await _reply(interaction, msg)
    return False
