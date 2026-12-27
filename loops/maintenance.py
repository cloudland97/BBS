import asyncio
import ctypes
import html
import logging
import os
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from discord.ext import tasks

from config import KST
from loops.context import LoopContext
from utils import database, failure_alert, tg_notify
from utils.database import (
    DB_PATH,
    backup_db,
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

_BACKUP_DIR = DB_PATH.parent / "backups"
_BACKUP_KEEP = 7

_BRIDGE_PID_PATH = Path(__file__).resolve().parents[2] / "BBS-SCV" / "logs" / "bridge.pid"
_BRIDGE_HEARTBEAT_PATH = _BRIDGE_PID_PATH.with_name("bridge.heartbeat")
_BRIDGE_HEARTBEAT_STALE_S = 20 * 60
_BRIDGE_DOWN_AFTER_S = 60 * 60
_bridge_down_checks = 0
_bridge_down_since: float | None = None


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


def _pid_running(pid: int) -> bool:
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x00100000 | 0x1000, 0, pid)
    if not handle:
        # Only ERROR_INVALID_PARAMETER means "no such pid"; ACCESS_DENIED is a live process.
        return ctypes.get_last_error() != 87
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x102
    finally:
        kernel32.CloseHandle(handle)


def _bridge_liveness() -> tuple[int | None, bool]:
    try:
        raw = _BRIDGE_PID_PATH.read_text(encoding="utf-8").strip()
        pid = int(raw) if raw.isascii() and raw.isdigit() and _pid_running(int(raw)) else None
    except OSError:
        pid = None
    try:
        age = time.time() - _BRIDGE_HEARTBEAT_PATH.stat().st_mtime
        fresh = age < _BRIDGE_HEARTBEAT_STALE_S
    except OSError:
        fresh = False
    return pid, fresh


_BRIDGE_KILL_PS = (
    "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq [int]$env:BBS_BRIDGE_PID "
    "-and $_.Name -eq 'python.exe' -and $_.CommandLine -like '*telegram_bridge.py*' } | "
    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop; 'killed' }"
)


def _kill_bridge(pid: int) -> bool:
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _BRIDGE_KILL_PS],
            capture_output=True,
            text=True,
            timeout=20,
            env={**os.environ, "BBS_BRIDGE_PID": str(pid)},
        )
    except Exception as e:
        logger.warning("telegram bridge kill failed (pid %d): %s %s", pid, type(e).__name__, e)
        return False
    if "killed" in proc.stdout:
        logger.warning("telegram bridge hung: killed pid %d for start_bot.bat to restart", pid)
        return True
    logger.warning(
        "telegram bridge kill skipped: pid %d did not match (rc=%d) %s",
        pid,
        proc.returncode,
        proc.stderr.strip()[:200],
    )
    return False


def _bridge_page_due() -> tuple[bool, bool]:
    global _bridge_down_checks, _bridge_down_since
    pid, fresh = _bridge_liveness()
    if pid is not None and fresh:
        _bridge_down_checks = 0
        _bridge_down_since = None
        return False, False
    now = time.monotonic()
    if _bridge_down_since is None:
        _bridge_down_since = now
    _bridge_down_checks += 1
    logger.warning("telegram bridge not running (%d consecutive checks)", _bridge_down_checks)
    if not window_reached(now - _bridge_down_since, _BRIDGE_DOWN_AFTER_S):
        return False, False
    if pid is not None:
        _bridge_down_checks = 0
        _bridge_down_since = None
        if _kill_bridge(pid):
            return False, True

    return mark_notification_sent("ops", _bridge_key()), False


def _bridge_key() -> str:
    return f"bridge_down:{datetime.now(KST).strftime('%Y-%m-%d')}"


def _integrity_verdict(db: Path) -> str:
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            return str(conn.execute("PRAGMA integrity_check").fetchone()[0]).split("\n", 1)[0]
        finally:
            conn.close()
    except sqlite3.Error as e:
        return f"{type(e).__name__}: {e}"


def _daily_db_backup() -> str | None:
    dst = _BACKUP_DIR / f"bbs-{datetime.now(KST).strftime('%Y%m%d')}.db"
    if dst.exists():
        return None
    try:
        _BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        backup_db(dst)
        verdict = _integrity_verdict(dst)
        if verdict != "ok":
            dst.unlink(missing_ok=True)
            raise sqlite3.DatabaseError(f"backup integrity_check: {verdict}")
        for old in sorted(_BACKUP_DIR.glob("bbs-*.db"))[:-_BACKUP_KEEP]:
            old.unlink()
        for side in [*_BACKUP_DIR.glob("bbs-*.db-wal"), *_BACKUP_DIR.glob("bbs-*.db-shm")]:
            if not side.with_name(side.name.rsplit("-", 1)[0]).exists():
                side.unlink()
    except Exception as e:
        logger.warning("DB backup failed: %s %s", type(e).__name__, e)
        return f"{type(e).__name__}: {e}"
    logger.info("DB backup written: %s", dst.name)
    return None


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
    # record_* run here, not in the worker thread: their alert needs the running event loop.
    backup_error = await asyncio.to_thread(_daily_db_backup)
    if backup_error:
        failure_alert.record_failure("DB backup", after_s=0, detail=backup_error)
    else:
        failure_alert.record_success("DB backup")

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
    page_due, killed = await asyncio.to_thread(_bridge_page_due)
    if killed:
        await tg_notify._send(_t("tg_bridge_title") + _t("tg_bridge_killed"))
    if page_due:
        sent = await tg_notify._send(
            _t("tg_bridge_down").format(minutes=_BRIDGE_DOWN_AFTER_S // 60, time=now_txt)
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
