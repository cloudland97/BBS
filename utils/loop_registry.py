import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from datetime import time as dt_time
from typing import Any, Literal

from config import (
    KOSPI_CLOSE_CATCHUP_UNTIL_HM,
    KST,
    MORNING_ALERT_HOUR,
    MORNING_ALERT_MINUTE,
    MORNING_CATCHUP_UNTIL_HM,
    PUBG_ALERT_HOUR,
    PUBG_ALERT_MINUTE,
)

logger = logging.getLogger(__name__)

Criticality = Literal["low", "medium", "high"]

ALERT_WINDOW_MINUTES = 2

_MORNING_HM = f"{MORNING_ALERT_HOUR:02d}:{MORNING_ALERT_MINUTE:02d}"
_PUBG_HM = f"{PUBG_ALERT_HOUR:02d}:{PUBG_ALERT_MINUTE:02d}"


@dataclass(frozen=True)
class AlertWindow:
    hm: str  # "HH:MM", or a market marker that ops_health.market_windows_for resolves per day
    category: str
    key_template: str
    catchup_until: str | None = None


@dataclass(frozen=True)
class LoopDefinition:
    id: str
    interval_sec: int
    criticality: Criticality
    alert_windows: tuple[AlertWindow, ...] = ()
    daily_at: str | None = None


@dataclass
class LoopEntry:
    loop_obj: Any
    definition: LoopDefinition


_registered: list[LoopEntry] = []


def register(loop_obj: Any, definition: LoopDefinition) -> None:
    _registered.append(LoopEntry(loop_obj=loop_obj, definition=definition))


def get_all_loops() -> list[LoopEntry]:
    return list(_registered)


# BBS-SCV AST-parses these LoopDefinition( calls and reads only literal id= / interval_sec= keywords.
LOOP_REGISTRY: list[LoopDefinition] = [
    LoopDefinition(
        id="live_score_loop",
        interval_sec=60,
        criticality="medium",
    ),
    LoopDefinition(
        id="notify_loop",
        interval_sec=300,
        criticality="high",
    ),
    LoopDefinition(
        id="lineup_loop",
        interval_sec=300,
        criticality="high",
    ),
    LoopDefinition(
        id="result_loop",
        interval_sec=300,
        criticality="high",
    ),
    LoopDefinition(
        id="spurs_intl_loop",
        interval_sec=3600,
        criticality="low",
    ),
    LoopDefinition(
        id="market_loop",
        interval_sec=30,
        criticality="medium",
        alert_windows=(
            AlertWindow("kospi_open", "market", "{today}:{hm}"),
            AlertWindow(
                "kospi_close",
                "market",
                "{today}:{hm}",
                catchup_until=KOSPI_CLOSE_CATCHUP_UNTIL_HM,
            ),
            AlertWindow("nasdaq_open", "market", "{today}:{hm}"),
            AlertWindow("nasdaq_close", "market", "{today}:{hm}"),
        ),
    ),
    LoopDefinition(
        id="ark_loop",
        interval_sec=86400,
        criticality="medium",
        daily_at="20:00",
    ),
    LoopDefinition(
        id="morning_loop",
        interval_sec=30,
        criticality="medium",
        alert_windows=(
            AlertWindow(
                _MORNING_HM, "morning_daily", "{today}", catchup_until=MORNING_CATCHUP_UNTIL_HM
            ),
        ),
    ),
    LoopDefinition(
        id="feed_loop",
        interval_sec=600,
        criticality="medium",
    ),
    LoopDefinition(
        id="pubg_daily_loop",
        interval_sec=60,
        criticality="low",
        alert_windows=(AlertWindow(_PUBG_HM, "pubg_daily", "{today}"),),
    ),
    LoopDefinition(
        id="f1_standings_loop",
        interval_sec=1800,
        criticality="low",
    ),
    LoopDefinition(
        id="f1_result_loop",
        interval_sec=1800,
        criticality="medium",
    ),
    LoopDefinition(
        id="f1_session_result_loop",
        interval_sec=300,
        criticality="medium",
    ),
    LoopDefinition(
        id="rate_alert_loop",
        interval_sec=60,
        criticality="medium",
    ),
    LoopDefinition(
        id="treasury_loop",
        interval_sec=1800,
        criticality="low",
    ),
    LoopDefinition(
        id="bluearchive_loop",
        interval_sec=1800,
        criticality="low",
    ),
    LoopDefinition(
        id="tarkov_news_loop",
        interval_sec=1800,
        criticality="low",
    ),
    LoopDefinition(
        id="tarkov_status_loop",
        interval_sec=300,
        criticality="low",
    ),
    LoopDefinition(
        id="tarkov_promo_loop",
        interval_sec=300,
        criticality="low",
    ),
    LoopDefinition(
        id="telegram_channel_loop",
        interval_sec=300,
        criticality="low",
    ),
    LoopDefinition(
        id="epic_free_loop",
        interval_sec=600,
        criticality="low",
    ),
    LoopDefinition(
        id="disaster_loop",
        interval_sec=120,
        criticality="low",
    ),
    LoopDefinition(
        id="booth_loop",
        interval_sec=900,
        criticality="low",
    ),
    LoopDefinition(
        id="wal_checkpoint_loop",
        interval_sec=3600,
        criticality="low",
    ),
    LoopDefinition(
        id="keep_alive_loop",
        interval_sec=120,
        criticality="low",
    ),
]


_LOOP_BY_ID: dict[str, LoopDefinition] = {d.id: d for d in LOOP_REGISTRY}


def get_definition(loop_id: str) -> LoopDefinition:
    return _LOOP_BY_ID[loop_id]


# A daily loop gets a full day plus slack before it counts stale; shorter loops
# get twice their interval, floored at 15 min since heartbeats are throttled to one write/5min.
_DAILY_STALE_SEC = 26 * 3600
_MIN_STALE_SEC = 900
_DAILY_INTERVAL_SEC = 86400


def stale_threshold_sec(definition: LoopDefinition) -> int:
    if definition.interval_sec >= _DAILY_INTERVAL_SEC:
        return _DAILY_STALE_SEC
    return max(2 * definition.interval_sec, _MIN_STALE_SEC)


def check_loop_health(
    running_loop_ids: set[str],
    last_runs: dict[str, datetime] | None = None,
    started_at: datetime | None = None,
) -> list[dict]:
    issues = []
    now = datetime.now(timezone.utc)
    for defn in LOOP_REGISTRY:
        if defn.id not in running_loop_ids:
            issues.append(
                {
                    "id": defn.id,
                    "criticality": defn.criticality,
                    "issue": "not running",
                }
            )
            continue
        if last_runs is None:
            continue
        last = last_runs.get(defn.id)
        if last is None:
            continue
        # After an outage every row predates this process: time spent down is not a stalled loop,
        # and paging for it uses up the loop's one page of the day.
        since = last if started_at is None else max(last, started_at)
        threshold = stale_threshold_sec(defn)
        age = int((now - last).total_seconds())
        if (now - since).total_seconds() > threshold:
            issues.append(
                {
                    "id": defn.id,
                    "criticality": defn.criticality,
                    "issue": f"stale: last run {age}s ago (threshold {threshold}s)",
                    "age_s": age,
                    "threshold_s": threshold,
                }
            )
    return issues


# A loop within this long of its own next scheduled fire is left alone: record_loop_run's
# 5-minute heartbeat throttle (utils/database.py) would otherwise swallow that fire's write.
_CATCHUP_LEAD = timedelta(minutes=10)


def previous_scheduled_run(now: datetime, hm: str) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_kst = now.astimezone(KST)
    hour, minute = (int(part) for part in hm.split(":"))
    candidate = now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > now_kst:
        candidate -= timedelta(days=1)
    return candidate


def next_scheduled_run(now: datetime, hm: str) -> datetime:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_kst = now.astimezone(KST)
    hour, minute = (int(part) for part in hm.split(":"))
    candidate = now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < now_kst:
        candidate += timedelta(days=1)
    return candidate


def missed_daily_loops(now: datetime, last_runs: dict[str, datetime]) -> list[str]:
    missed = []
    for defn in LOOP_REGISTRY:
        if defn.daily_at is None:
            continue
        last = last_runs.get(defn.id)
        if last is None:
            continue
        if next_scheduled_run(now, defn.daily_at) - now.astimezone(KST) < _CATCHUP_LEAD:
            continue
        if last < previous_scheduled_run(now, defn.daily_at):
            missed.append(defn.id)
    return missed


def daily_schedule_drift(entries: list[LoopEntry]) -> list[str]:
    by_id = {entry.definition.id: entry for entry in entries}
    drift = []
    for defn in LOOP_REGISTRY:
        if defn.daily_at is None:
            continue
        entry = by_id.get(defn.id)
        if entry is None:
            drift.append(f"{defn.id}: no registered loop object")
            continue
        hour, minute = (int(part) for part in defn.daily_at.split(":"))
        expected = [dt_time(hour, minute, tzinfo=KST)]
        actual = getattr(entry.loop_obj, "time", None)
        if defn.interval_sec != 86400 or actual != expected:
            drift.append(
                f"{defn.id}: registry daily_at={defn.daily_at} interval_sec={defn.interval_sec}, loop time={actual}"
            )
    for entry in entries:
        if entry.definition.daily_at is None:
            fixed = getattr(entry.loop_obj, "time", None)
            if fixed:
                drift.append(
                    f"{entry.definition.id}: loop runs at {fixed} but registry has no daily_at"
                )
                continue
            loop_obj = entry.loop_obj
            try:
                actual_sec = loop_obj.seconds + loop_obj.minutes * 60 + loop_obj.hours * 3600
            except (AttributeError, TypeError):
                continue
            if actual_sec != entry.definition.interval_sec:
                drift.append(
                    f"{entry.definition.id}: registry interval_sec={entry.definition.interval_sec}, loop interval={actual_sec}s"
                )
    return drift


def running_loop_ids() -> set[str]:
    ids = set()
    for entry in _registered:
        is_running = getattr(entry.loop_obj, "is_running", None)
        try:
            if is_running is not None and is_running():
                ids.add(entry.definition.id)
        except Exception as e:
            logger.warning(
                "is_running failed for %s: %s %s", entry.definition.id, type(e).__name__, e
            )
    return ids
