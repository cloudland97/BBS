import asyncio
import html
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from discord.ext import tasks

from config import KST
from loops.context import LoopContext
from utils import database, failure_alert, tg_notify
from utils.database import (
    cleanup_daily_notification_state,
    cleanup_event_notification_state,
    cleanup_investor_daily,
    cleanup_loop_health_daily,
    cleanup_usage_logs,
    wal_checkpoint,
)
from utils.db_storage import clear_notification_sent, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.failure_alert import window_reached
from utils.i18n import t as _t
from utils.loop_registry import check_loop_health, get_definition, register, running_loop_ids

logger = logging.getLogger(__name__)
_STARTED_AT = datetime.now(timezone.utc)

_KEEP_ALIVE_WARN_AFTER_S = 2 * 2 * 60

# REST answering while the gateway stays down this long means discord.py's
# reconnect is stuck (2026-10-13: 8+ minutes); a fresh login clears it.
_GATEWAY_STUCK_SEC = 180

# The admin bot touches this every 5 minutes and cannot report its own death.
_BRIDGE_HEARTBEAT_PATH = (
    Path(__file__).resolve().parents[2] / "BBS-SCV" / "logs" / "bridge.heartbeat"
)
_BRIDGE_SILENT_S = 60 * 60


def _log_loop_health() -> list[tuple[str, str]] | None:
    try:
        issues = check_loop_health(
            running_loop_ids(), database.load_loop_last_runs(), started_at=_STARTED_AT
        )
    except Exception as e:
        logger.warning("loop health check failed: %s %s", type(e).__name__, e)
        return None
    today = datetime.now(KST).strftime("%Y-%m-%d")
    paged = []
    for issue in issues:
        logger.warning(
            "loop health issue [%s]: %s (criticality=%s)",
            issue["id"],
            issue["issue"],
            issue["criticality"],
        )
        key = f"loop_down:{today}:{issue['id']}"
        if issue["criticality"] == "high" and mark_notification_sent("ops", key):
            if "age_s" in issue:
                line = _t("tg_loop_stale").format(
                    id=issue["id"],
                    minutes=-(-issue["age_s"] // 60),
                    limit=issue["threshold_s"] // 60,
                )
            else:
                line = _t("tg_loop_not_running").format(id=issue["id"])
            paged.append((key, line))
    return paged


def _bridge_page_due() -> bool:
    try:
        silent_s = time.time() - _BRIDGE_HEARTBEAT_PATH.stat().st_mtime
    except OSError:
        silent_s = float("inf")
    if silent_s < _BRIDGE_SILENT_S:
        return False
    logger.warning("admin bot heartbeat is %.0f min old", silent_s / 60)
    return mark_notification_sent("ops", _bridge_key())


def _bridge_key() -> str:
    return f"bridge_down:{datetime.now(KST).strftime('%Y-%m-%d')}"


def _prune_usage_logs() -> None:
    for label, prune in (
        ("usage logs", cleanup_usage_logs),
        ("investor_daily", cleanup_investor_daily),
        ("daily notification state", cleanup_daily_notification_state),
        ("event notification state", cleanup_event_notification_state),
        ("loop health daily", cleanup_loop_health_daily),
    ):
        try:
            prune()
        except Exception as e:
            logger.warning("%s cleanup failed: %s %s", label, type(e).__name__, e)


@tasks.loop(hours=1)
@loop_error_handler("wal_checkpoint_loop")
async def wal_checkpoint_loop():
    await asyncio.to_thread(wal_checkpoint)
    await asyncio.to_thread(_prune_usage_logs)

    now_txt = datetime.now(KST).strftime("%m-%d %H:%M KST")
    paged = await asyncio.to_thread(_log_loop_health)
    if paged is None:
        failure_alert.record_failure("Loop health check", after_s=2 * 3600, detail="check raised")
    else:
        failure_alert.record_success("Loop health check")
    if paged:
        lines = "\n".join(html.escape(text) for _, text in paged)
        if not await tg_notify._send(_t("tg_loops_down").format(lines=lines, time=now_txt)):
            for key, _ in paged:
                clear_notification_sent("ops", key)
    # Not on the first run: after a boot the file is as old as the time the PC was off.
    if wal_checkpoint_loop.current_loop and await asyncio.to_thread(_bridge_page_due):
        sent = await tg_notify._send(
            _t("tg_bridge_down").format(minutes=_BRIDGE_SILENT_S // 60, time=now_txt)
        )
        if not sent:
            clear_notification_sent("ops", _bridge_key())


def setup(ctx: "LoopContext") -> None:
    # Here, not at import: a slow login would otherwise count as time the loops stood still.
    global _STARTED_AT
    _STARTED_AT = datetime.now(timezone.utc)
    register(wal_checkpoint_loop, get_definition("wal_checkpoint_loop"))

    bot = ctx.bot
    keep_alive_failures = 0
    keep_alive_first_failure_at: float | None = None
    gateway_down_since: float | None = None

    @tasks.loop(minutes=2)
    @loop_error_handler("keep_alive_loop")
    async def keep_alive_loop():
        nonlocal keep_alive_failures, keep_alive_first_failure_at, gateway_down_since
        try:
            await bot.http.get_bot_gateway()
            keep_alive_failures = 0
            keep_alive_first_failure_at = None
            # is_ready() stays True across discord.py reconnects, so the socket state is the real signal.
            ws = bot.ws
            if bot.is_ready() and ws is not None and ws.open:
                gateway_down_since = None
            elif gateway_down_since is None:
                gateway_down_since = time.monotonic()
            elif time.monotonic() - gateway_down_since > _GATEWAY_STUCK_SEC and not bot.is_closed():
                logger.error(
                    "gateway down for %ds while REST works - closing for a fresh login",
                    int(time.monotonic() - gateway_down_since),
                )
                await asyncio.sleep(2)
                try:
                    await asyncio.wait_for(bot.close(), 10)
                finally:
                    # connect() can still be asleep in its backoff (up to 1024s), and run.bat
                    # only restarts a process that has exited.
                    os._exit(1)
        except Exception as e:
            keep_alive_failures += 1
            now = time.monotonic()
            if keep_alive_first_failure_at is None:
                keep_alive_first_failure_at = now
            if window_reached(now - keep_alive_first_failure_at, _KEEP_ALIVE_WARN_AFTER_S):
                logger.warning(
                    "keep_alive ping failed %d times in a row: %s %s",
                    keep_alive_failures,
                    type(e).__name__,
                    e,
                )
            else:
                logger.debug("keep_alive ping failed: %s", e)

    register(keep_alive_loop, get_definition("keep_alive_loop"))
