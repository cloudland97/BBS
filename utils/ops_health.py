import logging
from datetime import datetime, timedelta

from config import ET, KST
from utils import tg_notify
from utils.db_storage import (
    has_notification_key,
    mark_notification_sent,
)
from utils.i18n import t as _t
from utils.loop_registry import ALERT_WINDOW_MINUTES, LOOP_REGISTRY, AlertWindow
from utils.market_calendar import (
    _us_half_days,
    is_krx_trading_day,
    is_nasdaq_trading_day,
    krx_session,
    refresh_krx_holidays,
)

logger = logging.getLogger(__name__)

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


def _window_label(aw: AlertWindow) -> str:
    daily = f"{_DAILY_LABEL_PREFIX.get(aw.category, aw.category)} {aw.hm}"
    return _MARKET_LABELS.get(aw.hm, daily)


def scheduled_windows(
    now: datetime, *, market_hm: dict[str, str]
) -> list[tuple[str, str, str, str]]:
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
) -> list[str]:
    missed = []
    for label, category, state_key, hhmm in windows:
        hour, minute = (int(part) for part in hhmm.split(":"))
        closes_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0) + timedelta(
            minutes=ALERT_WINDOW_MINUTES
        )
        if now <= closes_at:
            continue
        if not is_sent(category, state_key):
            missed.append(label)
    return missed


async def _notify(text: str) -> None:
    await tg_notify._send(text)


def _is_sent(category: str, state_key: str) -> bool:
    return has_notification_key(category, state_key)


def market_windows_for(now_kst: datetime) -> dict[str, str]:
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


def _catchup_until_by_label() -> dict[str, str]:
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
    now = now or datetime.now(KST)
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
        _t("tg_missed_windows").format(
            labels=", ".join(fresh), time=now.strftime("%m-%d %H:%M KST")
        )
    )
    return missed
