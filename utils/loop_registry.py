"""Central registry of all bot loops — single source of truth for interval, criticality, and description."""

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from datetime import time as dt_time
from typing import Any, Literal

from config import (
    KOSPI_CLOSE_CATCHUP_UNTIL_HM,
    KOSPI_CLOSE_HM,
    KOSPI_OPEN_HM,
    KST,
    MORNING_ALERT_HOUR,
    MORNING_ALERT_MINUTE,
    MORNING_CATCHUP_UNTIL_HM,
    PUBG_ALERT_HOUR,
    PUBG_ALERT_MINUTE,
)

logger = logging.getLogger(__name__)

Criticality = Literal["low", "medium", "high"]

_MORNING_HM = f"{MORNING_ALERT_HOUR:02d}:{MORNING_ALERT_MINUTE:02d}"
_PUBG_HM = f"{PUBG_ALERT_HOUR:02d}:{PUBG_ALERT_MINUTE:02d}"


@dataclass(frozen=True)
class AlertWindow:
    """One scheduled alert time, for ops_health to cross-check without re-declaring it.
    hm is "HH:MM" or "nasdaq_open"/"nasdaq_close" (resolved at runtime); key_template builds
    the mark_notification_sent dedupe key from {today} and {hm}."""

    hm: str
    category: str
    key_template: str
    trading_calendar: Literal["krx", "nasdaq"] | None = None
    # "HH:MM" in KST past which a missed window is no longer worth catching up
    # (see loops.context.within_catchup_horizon); None means it is never resent.
    catchup_until: str | None = None


@dataclass(frozen=True)
class LoopDefinition:
    id: str
    interval_sec: int
    criticality: Criticality
    description: str
    enabled: bool = True
    alert_windows: tuple[AlertWindow, ...] = ()
    # "HH:MM" in KST: this loop is scheduled once a day at this time and its
    # content is safe to run late (see missed_daily_loops below).
    daily_at: str | None = None
    # Python weekday numbers (Monday=0) this loop's own body skips as a no-op;
    # missed_daily_loops must not report a catch-up for one of these days.
    skip_weekdays: tuple[int, ...] = ()


@dataclass
class LoopEntry:
    """Runtime binding of a discord.ext.tasks loop object to its definition."""

    loop_obj: Any
    definition: LoopDefinition


_registered: list[LoopEntry] = []


def register(loop_obj: Any, definition: LoopDefinition) -> None:
    """Register a loop object with its definition for dynamic startup."""
    _registered.append(LoopEntry(loop_obj=loop_obj, definition=definition))


def get_all_loops() -> list[LoopEntry]:
    """Return all registered loop entries."""
    return list(_registered)


LOOP_REGISTRY: list[LoopDefinition] = [
    LoopDefinition(
        id="live_score_loop",
        interval_sec=60,
        criticality="medium",
        description="Live match score polling (active matches only)",
    ),
    LoopDefinition(
        id="notify_loop",
        interval_sec=300,
        criticality="high",
        description="Pre-match DM notifications (D-1, M-30, M-10) for Spurs/F1 subscribers",
    ),
    LoopDefinition(
        id="lineup_loop",
        interval_sec=300,
        criticality="high",
        description="Lineup confirmation detection and DM delivery (-90~150 min from kickoff)",
    ),
    LoopDefinition(
        id="result_loop",
        interval_sec=300,
        criticality="high",
        description="Match result detection (FINISHED) and DM delivery",
    ),
    LoopDefinition(
        id="market_loop",
        interval_sec=30,
        criticality="medium",
        description="Daily market summary DM at configured KST times",
        alert_windows=(
            AlertWindow(KOSPI_OPEN_HM, "market", "{today}:{hm}", trading_calendar="krx"),
            AlertWindow(
                KOSPI_CLOSE_HM,
                "market",
                "{today}:{hm}",
                trading_calendar="krx",
                catchup_until=KOSPI_CLOSE_CATCHUP_UNTIL_HM,
            ),
            AlertWindow("nasdaq_open", "market", "{today}:{hm}", trading_calendar="nasdaq"),
            AlertWindow("nasdaq_close", "market", "{today}:{hm}", trading_calendar="nasdaq"),
        ),
    ),
    LoopDefinition(
        id="ark_loop",
        interval_sec=86400,
        criticality="medium",
        description="ARK ETF DM at 20:00 KST — Mon-Sat new trading day, Sunday weekly summary only",
        enabled=True,
        daily_at="20:00",
        skip_weekdays=(),
    ),
    LoopDefinition(
        id="morning_loop",
        interval_sec=30,
        criticality="medium",
        description="Daily morning briefing DM (08:30 KST)",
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
        description="Daily feed embed: first post at 09:10 KST, then edited in place every 10 min",
    ),
    LoopDefinition(
        id="pubg_daily_loop",
        interval_sec=60,
        criticality="low",
        description="PUBG daily stats delta DM at 10:00 KST",
        alert_windows=(AlertWindow(_PUBG_HM, "pubg_daily", "{today}"),),
    ),
    LoopDefinition(
        id="f1_standings_loop",
        interval_sec=1800,
        criticality="low",
        description="F1 standings change detection and DM delivery to F1 subscribers (30 min interval)",
    ),
    LoopDefinition(
        id="f1_result_loop",
        interval_sec=1800,
        criticality="medium",
        description="F1 race result detection and DM delivery to F1 subscribers (30 min interval)",
    ),
    LoopDefinition(
        id="f1_session_result_loop",
        interval_sec=300,
        criticality="medium",
        description="OpenF1 non-race session result (FP/quali/sprint) DM to F1 subscribers (5 min interval)",
    ),
    LoopDefinition(
        id="rate_alert_loop",
        interval_sec=60,
        criticality="medium",
        description="Continuous BOK/FED rate change detection with immediate DM (fast poll near meeting days) + daily 09:00 KST REER cache clear",
    ),
    LoopDefinition(
        id="treasury_loop",
        interval_sec=1800,
        criticality="low",
        description="SEC EDGAR 8-K polling for Strategy BTC purchase/sale alerts (30 min interval)",
    ),
    LoopDefinition(
        id="bluearchive_loop",
        interval_sec=1800,
        criticality="low",
        description="Nexon forum polling for new Blue Archive event threads (30 min interval)",
    ),
    LoopDefinition(
        id="tarkov_news_loop",
        interval_sec=1800,
        criticality="low",
        description="Escape from Tarkov official news polling (Steam fallback) for subscriber DMs (30 min interval)",
    ),
    LoopDefinition(
        id="tarkov_status_loop",
        interval_sec=300,
        criticality="low",
        description="Escape from Tarkov status-page maintenance/outage message polling for subscriber DMs (5 min interval)",
    ),
    LoopDefinition(
        id="epic_free_loop",
        interval_sec=600,
        criticality="low",
        description="Epic Games Store weekly free-game polling for subscriber DMs (10 min interval)",
    ),
    LoopDefinition(
        id="disaster_loop",
        interval_sec=600,
        criticality="low",
        description="GDACS / USGS PAGER / JMA casualty-level disaster polling for bongnews subscriber DMs (10 min interval)",
    ),
    LoopDefinition(
        id="booth_loop",
        interval_sec=900,
        criticality="low",
        description="Booth-signal feed polling for new free Booth assets (15 min interval)",
    ),
    LoopDefinition(
        id="wal_checkpoint_loop",
        interval_sec=3600,
        criticality="low",
        description="SQLite WAL checkpoint (hourly) to reclaim disk space",
    ),
    LoopDefinition(
        id="keep_alive_loop",
        interval_sec=120,
        criticality="low",
        description="Discord REST HTTP keep-alive — prevents cold connection on first slash command",
    ),
]


_LOOP_BY_ID: dict[str, LoopDefinition] = {d.id: d for d in LOOP_REGISTRY}


def get_definition(loop_id: str) -> LoopDefinition:
    """Return the LoopDefinition for the given id. Raises KeyError if not found."""
    return _LOOP_BY_ID[loop_id]


# A daily loop gets a full day plus slack before it counts stale; shorter loops
# get twice their interval, floored at 15 min since heartbeats are throttled to one write/5min.
_DAILY_STALE_SEC = 26 * 3600
_MIN_STALE_SEC = 900
_DAILY_INTERVAL_SEC = 86400


def stale_threshold_sec(definition: LoopDefinition) -> int:
    """Return how old *definition*'s last_run may get before it counts as stale."""
    if definition.interval_sec >= _DAILY_INTERVAL_SEC:
        return _DAILY_STALE_SEC
    return max(2 * definition.interval_sec, _MIN_STALE_SEC)


def check_loop_health(
    running_loop_ids: set[str],
    last_runs: dict[str, Any] | None = None,
    now: Any | None = None,
) -> list[dict]:
    """Return issues for enabled loops that are not running or, given *last_runs*, have gone
    stale. A loop with no recorded run yet is not reported (normal after a restart)."""
    from datetime import datetime, timezone

    issues = []
    if last_runs is not None and now is None:
        now = datetime.now(timezone.utc)
    for defn in LOOP_REGISTRY:
        if not defn.enabled:
            continue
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
        threshold = stale_threshold_sec(defn)
        age = int((now - last).total_seconds())
        if age > threshold:
            issues.append(
                {
                    "id": defn.id,
                    "criticality": defn.criticality,
                    "issue": f"stale: last run {age}s ago (threshold {threshold}s)",
                }
            )
    return issues


# A loop within this long of its own next scheduled fire is left alone: record_loop_run's
# 5-minute heartbeat throttle (utils/database.py) would otherwise swallow that fire's write.
_CATCHUP_LEAD = timedelta(minutes=10)


def previous_scheduled_run(now: datetime, hm: str) -> datetime:
    """Return the most recent occurrence of "HH:MM" *hm* at or before *now*, in KST.
    *now* must be an aware datetime; it is converted to KST before comparing."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_kst = now.astimezone(KST)
    hour, minute = (int(part) for part in hm.split(":"))
    candidate = now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate > now_kst:
        candidate -= timedelta(days=1)
    return candidate


def next_scheduled_run(now: datetime, hm: str) -> datetime:
    """Return the next occurrence of "HH:MM" *hm* at or after *now*, in KST.
    *now* must be an aware datetime; it is converted to KST before comparing."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    now_kst = now.astimezone(KST)
    hour, minute = (int(part) for part in hm.split(":"))
    candidate = now_kst.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate < now_kst:
        candidate += timedelta(days=1)
    return candidate


def missed_daily_loops(now: datetime, last_runs: dict[str, datetime]) -> list[str]:
    """Return ids of enabled `daily_at` loops whose last run predates their most recent scheduled time.
    Skipped: ids absent from *last_runs* (as in check_loop_health), a loop whose next fire is due
    within `_CATCHUP_LEAD`, and a missed slot on one of its `skip_weekdays`."""
    missed = []
    for defn in LOOP_REGISTRY:
        if not defn.enabled or defn.daily_at is None:
            continue
        if previous_scheduled_run(now, defn.daily_at).weekday() in defn.skip_weekdays:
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
    """Return one line per enabled `daily_at` loop whose own `tasks.loop` schedule disagrees with the registry."""
    by_id = {entry.definition.id: entry for entry in entries}
    drift = []
    for defn in LOOP_REGISTRY:
        if not defn.enabled or defn.daily_at is None:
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
        if entry.definition.enabled and entry.definition.daily_at is None:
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
    """Return the ids of registered loops whose task object reports it is running."""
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
