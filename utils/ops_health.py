import logging
import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from config import KST

if TYPE_CHECKING:
    from utils.loop_registry import AlertWindow

logger = logging.getLogger(__name__)

# cmd's %time% left-pads a single-digit hour with a space (e.g. "[2026-04-23  0:58:46.12]"),
# so the hour group must tolerate one or two digits.
_RESTART_LINE_RE = re.compile(
    r"^\[(?P<stamp>\d{4}-\d{2}-\d{2}\s+\d{1,2}:\d{2}:\d{2})(?:\.\d+)?\]\s+"
    r"(?P<kind>bot start|bot exited after)",
    re.MULTILINE,
)

RESTART_STORM_THRESHOLD = 4
RESTART_STORM_WINDOW_MIN = 60

DEPLOY_GRACE_MIN = 10

_LOG_TAIL_BYTES = 64 * 1024


def count_recent_restarts(
    text: str,
    now: datetime,
    window_minutes: int,
    deploy_at: datetime | None = None,
    deploy_times: Sequence[datetime] = (),
) -> int:
    cutoff = now - timedelta(minutes=window_minutes)
    naive_now = now.replace(tzinfo=None)
    naive_cutoff = cutoff.replace(tzinfo=None)
    naive_deploys = [d.replace(tzinfo=None) for d in (deploy_at, *deploy_times) if d is not None]
    counts = {"bot start": 0, "bot exited after": 0}
    saw_start = False
    for match in _RESTART_LINE_RE.finditer(text):
        try:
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
    try:
        return datetime.fromtimestamp((Path(log_path).parent / "deploy.flag").stat().st_mtime, KST)
    except OSError:
        return None


_DAILY_LABEL_PREFIX = {
    "morning_daily": "morning",
    "pubg_daily": "pubg",
}
_MARKET_LABELS = {
    "kospi_open": "KOSPI open",
    "kospi_close": "KOSPI close",
    "nasdaq_open": "NASDAQ open",
    "nasdaq_close": "NASDAQ close",
}


def _window_label(aw: "AlertWindow") -> str:
    daily = f"{_DAILY_LABEL_PREFIX.get(aw.category, aw.category)} {aw.hm}"
    return _MARKET_LABELS.get(aw.hm, daily)


def scheduled_windows(
    now: datetime, *, market_hm: dict[str, str]
) -> list[tuple[str, str, str, str]]:
    from utils.loop_registry import LOOP_REGISTRY

    today = now.strftime("%Y-%m-%d")
    windows: list[tuple[str, str, str, str]] = []
    for defn in LOOP_REGISTRY:
        for aw in defn.alert_windows:
            hm = market_hm.get(aw.hm) if aw.hm in _MARKET_LABELS else aw.hm
            if hm is None:
                continue
            key = aw.key_template.format(today=today, hm=hm)
            windows.append((_window_label(aw), aw.category, key, hm))
    windows.sort(key=lambda w: w[3])
    return windows


def missed_windows(
    now: datetime,
    windows: list[tuple[str, str, str, str]],
    is_sent,
    *,
    window_minutes: int = 2,
) -> list[str]:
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


def market_windows_for(now_kst: datetime) -> dict[str, str]:
    from config import ET
    from utils.market_calendar import (
        _us_half_days,
        is_krx_trading_day,
        is_nasdaq_trading_day,
        krx_session,
    )

    today = now_kst.date()
    windows: dict[str, str] = {}

    if is_krx_trading_day(today):
        session = krx_session(today)
        windows["kospi_open"] = session.open_hm
        windows["kospi_close"] = session.close_alert_hm

    open_et = datetime(today.year, today.month, today.day, 9, 30, tzinfo=ET)
    open_kst = open_et.astimezone(KST)
    if is_nasdaq_trading_day(open_et) and open_kst.date() == today:
        windows["nasdaq_open"] = open_kst.strftime("%H:%M")

    prev = today - timedelta(days=1)
    close_hour = 13 if prev in _us_half_days(prev.year) else 16
    close_et = datetime(prev.year, prev.month, prev.day, close_hour, 0, tzinfo=ET)
    close_kst = close_et.astimezone(KST)
    if is_nasdaq_trading_day(close_et) and close_kst.date() == today:
        windows["nasdaq_close"] = close_kst.strftime("%H:%M")

    return windows


async def check_restart_storm(log_path, now: datetime | None = None) -> int:
    from utils.db_storage import mark_notification_sent, notification_keys_with_prefix

    now = now or datetime.now(KST)
    flag_at = _deploy_flag_time(log_path)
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


def _catchup_until_by_label() -> dict[str, str]:
    from utils.loop_registry import LOOP_REGISTRY

    return {
        _window_label(aw): aw.catchup_until
        for defn in LOOP_REGISTRY
        for aw in defn.alert_windows
        if aw.catchup_until is not None
    }


def _still_within_catchup_horizon(now: datetime, until_hm: str) -> bool:
    hour, minute = (int(part) for part in until_hm.split(":"))
    return now <= now.replace(hour=hour, minute=minute, second=0, microsecond=0)


async def check_missed_windows(now: datetime | None = None) -> list[str]:
    from datetime import datetime as _dt

    from utils.db_storage import mark_notification_sent
    from utils.market_calendar import refresh_krx_holidays

    now = now or _dt.now(KST)
    moments = [now]
    # The 23:30 NASDAQ open closes so late that only a boot after midnight can report it.
    if now.hour < 6:
        moments.insert(0, (now - timedelta(days=1)).replace(hour=23, minute=59, second=59))
    # Same fail-open refresh the market loop does: without it a cold start
    # reads every Korean holiday as a trading day.
    for year in {moment.year for moment in moments}:
        try:
            await refresh_krx_holidays(year)
        except Exception as e:
            logger.debug("ops_health: KRX holiday refresh failed: %s %s", type(e).__name__, e)

    catchup_until = _catchup_until_by_label()
    missed: list[str] = []
    fresh: list[str] = []
    for moment in moments:
        windows = scheduled_windows(moment, market_hm=market_windows_for(moment))
        for label in missed_windows(moment, windows, _is_sent):
            missed.append(label)
            until_hm = catchup_until.get(label)
            if until_hm is not None and _still_within_catchup_horizon(moment, until_hm):
                logger.info("missed window still inside its catch-up horizon: %s", label)
                continue
            # Per-window keys, not one key for the day: a single day key claimed by an
            # earlier boot would swallow a window held back for catch-up at the time.
            if mark_notification_sent("ops", f"missed_notice:{moment:%Y-%m-%d}:{label}"):
                fresh.append(label if moment is now else f"{label} ({moment:%m-%d})")
    logger.info("missed before boot: %s", missed)
    if not fresh:
        return missed
    await _notify(
        "\U0001f4ed <b>Alert windows missed while offline</b>\n"
        f"Missed: <code>{', '.join(fresh)}</code>\n"
        f"Time: {now.strftime('%m-%d %H:%M KST')}\n"
        "These are not resent."
    )
    return missed
