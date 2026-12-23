"""Boot-time checks: restart storm and missed alert windows. Pure functions on top, async wrappers with I/O at the bottom."""

import logging
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from config import KOSPI_OPEN_HM, KST

logger = logging.getLogger(__name__)

# cmd's %time% left-pads a single-digit hour with a space (e.g. "[2026-04-23  0:58:46.12]"),
# so the hour group must tolerate one or two digits.
_RESTART_LINE_RE = re.compile(
    r"^\[(?P<stamp>\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}:\d{2})(?:\.\d+)?\]\s+"
    r"(?P<kind>bot start|bot exited after)",
    re.MULTILINE,
)

# Starts within the window before an operator hears about it. The current boot
# counts as one start, so four means three restarts in an hour: a loop.
RESTART_STORM_THRESHOLD = 4
RESTART_STORM_WINDOW_MIN = 60

# Starts within this many minutes after logs/deploy.flag's mtime are deploy restarts, not a storm.
DEPLOY_GRACE_MIN = 10

# How far back a startup scan looks for restart lines. The file is append-only
# and has held 1,600+ lines, so only the tail is worth reading.
_LOG_TAIL_BYTES = 64 * 1024


def count_recent_restarts(
    text: str,
    now: datetime,
    window_minutes: int,
    deploy_at: datetime | None = None,
    deploy_times: Sequence[datetime] = (),
) -> int:
    """Count "bot start" lines in *window_minutes* before *now*, minus deploy grace after each deploy.
    A window with no start lines (pre-run.bat log) counts "bot exited after" lines instead."""
    # run.bat stamps local wall-clock time with no offset, so *now* must also be a local-clock value (KST here).
    cutoff = now - timedelta(minutes=window_minutes)
    naive_now = now.replace(tzinfo=None)
    naive_cutoff = cutoff.replace(tzinfo=None)
    naive_deploys = [d.replace(tzinfo=None) for d in (deploy_at, *deploy_times) if d is not None]
    counts = {"bot start": 0, "bot exited after": 0}
    saw_start = False
    for match in _RESTART_LINE_RE.finditer(text):
        try:
            # Collapse the padding so one format string covers both widths.
            stamp = datetime.strptime(" ".join(match.group("stamp").split()), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if not naive_cutoff <= stamp <= naive_now:
            continue
        kind = match.group("kind")
        saw_start = saw_start or kind == "bot start"
        if any(d <= stamp <= d + timedelta(minutes=DEPLOY_GRACE_MIN) for d in naive_deploys):
            continue
        counts[kind] += 1
    return counts["bot start"] if saw_start else counts["bot exited after"]


def _deploy_flag_time(log_path) -> datetime | None:
    """KST mtime of logs/deploy.flag next to *log_path*, or None when absent."""
    try:
        return datetime.fromtimestamp((Path(log_path).parent / "deploy.flag").stat().st_mtime, KST)
    except OSError:
        return None


# Display prefix for a daily-loop alert_window; an unknown category falls back
# to its own name so a new registry entry never breaks the boot check.
_DAILY_LABEL_PREFIX = {
    "morning_daily": "morning",
    "pubg_daily": "pubg",
}
_NASDAQ_MARKERS = {"nasdaq_open": "NASDAQ open", "nasdaq_close": "NASDAQ close"}


def scheduled_windows(
    now: datetime,
    *,
    krx_trading: bool,
    nasdaq_windows: list[tuple[str, str]],
) -> list[tuple[str, str, str, str]]:
    """Today's alert windows as (label, category, state_key, "HH:MM") from LOOP_REGISTRY.

    Only windows scheduled today (a Korean holiday drops KOSPI); NASDAQ uses its own ET dates."""
    from utils.loop_registry import LOOP_REGISTRY

    today = now.strftime("%Y-%m-%d")
    nasdaq_hm = dict(nasdaq_windows)
    windows: list[tuple[str, str, str, str]] = []
    for defn in LOOP_REGISTRY:
        for aw in defn.alert_windows:
            if aw.trading_calendar == "krx":
                if not krx_trading:
                    continue
                hm = aw.hm
                label = "KOSPI open" if hm == KOSPI_OPEN_HM else "KOSPI close"
            elif aw.trading_calendar == "nasdaq":
                label = _NASDAQ_MARKERS.get(aw.hm)
                if label is None or label not in nasdaq_hm:
                    continue
                hm = nasdaq_hm[label]
            else:
                hm = aw.hm
                label = f"{_DAILY_LABEL_PREFIX.get(aw.category, aw.category)} {hm}"
            windows.append((label, aw.category, aw.key_template.format(today=today, hm=hm), hm))
    # Chronological, so the operator notice reads in the order the day unfolds.
    windows.sort(key=lambda w: w[3])
    return windows


def missed_windows(
    now: datetime,
    windows: list[tuple[str, str, str, str]],
    is_sent,
    *,
    window_minutes: int = 2,
) -> list[str]:
    """Labels of windows that closed before *now* unsent, using the loops' [H:M, H:M+window] span."""
    missed = []
    for label, category, state_key, hhmm in windows:
        hour, minute = (int(part) for part in hhmm.split(":"))
        closes_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(
            minutes=window_minutes
        )
        if now <= closes_at:
            continue
        if not is_sent(category, state_key):
            missed.append(label)
    return missed


def _read_log_tail(path, limit: int = _LOG_TAIL_BYTES) -> str:
    """Return the last *limit* bytes of a text file, or "" if unreadable."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - limit))
            raw = handle.read()
    except OSError as e:
        logger.debug("ops_health: cannot read %s: %s", path, e)
        return ""
    return raw.decode("utf-8", errors="replace")


async def _notify(text: str) -> None:
    from utils.tg_notify import _send

    await _send(text)


def _is_sent(category: str, state_key: str) -> bool:
    from utils.db_storage import has_notification_key

    return has_notification_key(category, state_key)


def nasdaq_windows_for(now_kst: datetime) -> list[tuple[str, str]]:
    """Today's NASDAQ (label, "HH:MM") windows in KST.
    09:30 and 16:00 ET land on different KST dates, so each uses its own session date."""
    from config import ET
    from utils.market_calendar import _us_half_days, is_nasdaq_trading_day

    today = now_kst.date()
    windows: list[tuple[str, str]] = []

    # Open: 09:30 on today's ET date, which lands this evening in KST.
    open_et = datetime(today.year, today.month, today.day, 9, 30, tzinfo=ET)
    open_kst = open_et.astimezone(KST)
    if is_nasdaq_trading_day(open_et) and open_kst.date() == today:
        windows.append(("NASDAQ open", open_kst.strftime("%H:%M")))

    # Close: yesterday's ET session, which landed this morning in KST.
    prev = today - timedelta(days=1)
    close_hour = 13 if prev in _us_half_days(prev.year) else 16
    close_et = datetime(prev.year, prev.month, prev.day, close_hour, 0, tzinfo=ET)
    close_kst = close_et.astimezone(KST)
    if is_nasdaq_trading_day(close_et) and close_kst.date() == today:
        windows.append(("NASDAQ close", close_kst.strftime("%H:%M")))

    return windows


async def check_restart_storm(log_path, now: datetime | None = None) -> int:
    """Alert the operator once an hour while restarts keep piling up; returns the count seen."""
    from utils.db_storage import mark_notification_sent, notification_keys_with_prefix

    now = now or datetime.now(KST)
    flag_at = _deploy_flag_time(log_path)
    # deploy.flag holds only the LAST deploy; persist each so earlier deploy bursts stay excluded.
    if flag_at is not None and now - flag_at <= timedelta(minutes=RESTART_STORM_WINDOW_MIN):
        mark_notification_sent("ops", f"deploy_at:{flag_at.replace(tzinfo=None).isoformat()}")
    deploy_times = []
    for key in notification_keys_with_prefix("ops", "deploy_at:"):
        try:
            deploy_times.append(datetime.fromisoformat(key.removeprefix("deploy_at:")))
        except ValueError:
            continue
    count = count_recent_restarts(
        _read_log_tail(log_path),
        now,
        RESTART_STORM_WINDOW_MIN,
        deploy_at=flag_at,
        deploy_times=deploy_times,
    )
    if count < RESTART_STORM_THRESHOLD:
        return count

    logger.warning(
        "restart storm: %d restarts in the last %d minutes",
        count,
        RESTART_STORM_WINDOW_MIN,
    )
    if not mark_notification_sent("ops", f"restart_storm:{now.strftime('%Y-%m-%d-%H')}"):
        return count
    await _notify(
        "⚠️ <b>Bot restart storm</b>\n"
        f"Restarted <b>{count}</b> times in the last {RESTART_STORM_WINDOW_MIN} minutes.\n"
        f"Time: {now.strftime('%m-%d %H:%M KST')}"
    )
    return count


def _catchup_until_by_window() -> dict[tuple[str, str], str]:
    """Map (category, hm) -> catchup_until for every registered alert window that declares one."""
    from utils.loop_registry import LOOP_REGISTRY

    return {
        (aw.category, aw.hm): aw.catchup_until
        for defn in LOOP_REGISTRY
        for aw in defn.alert_windows
        if aw.catchup_until is not None
    }


def _still_within_catchup_horizon(now: datetime, until_hm: str) -> bool:
    """True while *now* has not yet passed *until_hm* ("HH:MM") the same day."""
    hour, minute = (int(part) for part in until_hm.split(":"))
    return now <= now.replace(hour=hour, minute=minute, second=0, microsecond=0)


async def check_missed_windows(now: datetime | None = None) -> list[str]:
    """Report which of today's alert windows closed unserved before this boot.

    Windows inside their catch-up horizon are held back; each reported window claims its own key."""
    from datetime import datetime as _dt

    from utils.db_storage import mark_notification_sent
    from utils.market_calendar import is_krx_trading_day, refresh_krx_holidays

    now = now or _dt.now(KST)
    # Same fail-open refresh the market loop does: without it a cold start
    # reads every Korean holiday as a trading day.
    try:
        await refresh_krx_holidays(now.year)
    except Exception as e:
        logger.debug("ops_health: KRX holiday refresh failed: %s %s", type(e).__name__, e)

    windows = scheduled_windows(
        now,
        krx_trading=is_krx_trading_day(now.date()),
        nasdaq_windows=nasdaq_windows_for(now),
    )
    missed = missed_windows(now, windows, _is_sent)
    logger.info("missed today before boot: %s", missed)
    if not missed:
        return missed

    catchup_until = _catchup_until_by_window()
    window_hm = {label: (category, hm) for label, category, _key, hm in windows}

    notice_missed = []
    pending_catchup = []
    for label in missed:
        until_hm = catchup_until.get(window_hm.get(label, (None, None)))
        if until_hm is not None and _still_within_catchup_horizon(now, until_hm):
            pending_catchup.append(label)
        else:
            notice_missed.append(label)

    if pending_catchup:
        logger.info("missed windows still inside their catch-up horizon: %s", pending_catchup)
    if not notice_missed:
        return missed

    # Per-window keys, not one key for the day: a single day key claimed by an
    # earlier boot would swallow a window held back for catch-up at the time.
    today_str = now.strftime("%Y-%m-%d")
    fresh = [
        label
        for label in notice_missed
        if mark_notification_sent("ops", f"missed_notice:{today_str}:{label}")
    ]
    if not fresh:
        return missed
    await _notify(
        "\U0001f4ed <b>Alert windows missed while offline</b>\n"
        f"Missed: <code>{', '.join(fresh)}</code>\n"
        f"Time: {now.strftime('%m-%d %H:%M KST')}\n"
        "These are not resent."
    )
    return missed
