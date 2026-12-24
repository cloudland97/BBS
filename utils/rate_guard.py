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

_user_cmd_times: dict[int, deque] = defaultdict(lambda: deque(maxlen=20))
_temp_banned: dict[int, datetime] = {}
_ban_load_failed_at: float | None = None
_BAN_RELOAD_S = 60.0


def init_temp_bans() -> None:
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
    global _ban_load_failed_at
    now = time.monotonic()
    if _ban_load_failed_at is None or now - _ban_load_failed_at < _BAN_RELOAD_S:
        return
    _ban_load_failed_at = now
    fire_and_forget(asyncio.to_thread(init_temp_bans), "init_temp_bans")


async def _reply(interaction, msg: str) -> None:
    try:
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
    except Exception as e:
        logger.warning("rate-limit notice failed: %s %s", type(e).__name__, e)


async def check_user_rate(interaction, count: bool = True) -> bool:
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

    from utils.guardian import ban_duration_for_strikes

    # Ban before the await: a click arriving during it would record a second strike.
    _temp_banned[uid] = now + timedelta(seconds=ban_duration_for_strikes(1))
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
