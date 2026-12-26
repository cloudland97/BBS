import asyncio
import hashlib
import json
import logging
from datetime import date as _date, datetime, timedelta, timezone

from discord.ext import tasks

from utils import (
    fetch_f1_standings,
    fetch_ics_bytes_cached,
    f1_standings_card,
    get_subscribers_for_source,
    parse_events,
)
from config import F1_ICS_URL, KST
from utils.f1_fetch import fetch_f1_last_result
from utils.f1_format import (
    f1_gp_name,
    f1_points,
    f1_session_short,
    f1_skipped,
    format_f1_race_result,
)
from utils.f1db import refresh_f1db_cards
from utils.ics import find_next_event
from utils.openf1 import (
    classified_count,
    fetch_openf1_sessions,
    fetch_race_control,
    fetch_session_drivers,
    fetch_session_result,
    format_race_control,
    format_session_result,
)
from utils.http_session import get_session as _get_session
from utils.decorators import loop_error_handler
from loops.context import LoopContext, deliver_or_release

logger = logging.getLogger(__name__)


async def _f1_ics_events() -> list[dict]:
    ics = await fetch_ics_bytes_cached(F1_ICS_URL)
    return [e for e in parse_events(ics) if not f1_skipped(e)]


async def _next_race_start() -> datetime | None:
    from utils.f1_format import f1_is_race

    race = find_next_event([e for e in await _f1_ics_events() if f1_is_race(e["summary"])])
    return race["start_kst"] if race else None


_inactive_until: datetime | None = None


async def _f1_active_window() -> bool:
    global _inactive_until
    now = datetime.now(KST)
    if _inactive_until is not None and now < _inactive_until:
        return False
    try:
        events = await _f1_ics_events()
    except Exception:
        return True
    window = timedelta(days=3)
    if any(abs(now - e["start_kst"]) <= window for e in events):
        return True
    if not events:
        return False
    upcoming = [e["start_kst"] - window for e in events if e["start_kst"] > now]
    _inactive_until = min([now + timedelta(days=1), *upcoming])
    return False


_LATE_CHECK_WINDOW = timedelta(days=14)
_late_checked_on: dict[str, _date] = {}


async def _late_check_due(loop_id: str) -> bool:
    now = datetime.now(KST)
    if _late_checked_on.get(loop_id) == now.date():
        return False
    from utils.f1_format import f1_is_race

    try:
        events = await _f1_ics_events()
    except Exception as e:
        logger.warning("f1 late check: ICS unavailable: %s %s", type(e).__name__, e)
        return False
    _late_checked_on[loop_id] = now.date()
    return any(
        f1_is_race(e["summary"]) and timedelta(0) <= now - e["start_kst"] <= _LATE_CHECK_WINDOW
        for e in events
    )


_ics_checked_on: _date | None = None
_ICS_STALE_LEAD = timedelta(days=30)


async def _check_ics_stale() -> None:
    global _ics_checked_on
    now = datetime.now(KST)
    if _ics_checked_on == now.date():
        return
    _ics_checked_on = now.date()
    try:
        events = parse_events(await fetch_ics_bytes_cached(F1_ICS_URL))
        if not events or any(e["start_kst"] > now for e in events):
            return
        starts = []
        for year in (now.year, now.year + 1):
            for s in await fetch_openf1_sessions(year) or []:
                try:
                    t = datetime.fromisoformat(s["date_start"])
                except (KeyError, TypeError, ValueError):
                    continue
                if t.tzinfo is not None:
                    starts.append(t)
        upcoming = sorted(t for t in starts if now < t <= now + _ICS_STALE_LEAD)
        if not upcoming:
            return
        from utils.db_storage import has_notification_key, mark_notification_sent
        from utils.tg_notify import notify_f1_ics_stale

        key = f"f1_ics_stale:{upcoming[0].year}"
        if has_notification_key("ops", key):
            return
        first = upcoming[0].astimezone(KST).strftime("%Y-%m-%d %H:%M KST")
        if await notify_f1_ics_stale(first):
            mark_notification_sent("ops", key)
    except Exception as e:
        logger.warning("F1 ICS staleness check failed: %s %s", type(e).__name__, e)


_f1_standings_hash: str | None = None


def _pts_delta(cur, prev) -> int | float:
    d = f1_points(cur) - f1_points(prev)
    return int(d) if d.is_integer() else d


_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(f1_standings_loop, get_definition("f1_standings_loop"))
    register(f1_result_loop, get_definition("f1_result_loop"))
    register(f1_session_result_loop, get_definition("f1_session_result_loop"))


def _record_standings(
    drivers: list, constructors: list, prev_snap: dict, points_hash: str
) -> tuple[dict[str, int | float], dict[str, int | float]]:
    from utils.context_store import save_snapshot

    driver_deltas: dict[str, int | float] = {}
    constructor_deltas: dict[str, int | float] = {}
    try:
        prev_d = prev_snap.get("drivers", {})
        prev_c = prev_snap.get("constructors", {})

        for e in drivers[:5]:
            code = e.get("Driver", {}).get("code", "")
            if code and code in prev_d:
                driver_deltas[code] = _pts_delta(e.get("points"), prev_d[code])
        for e in constructors[:5]:
            name = e.get("Constructor", {}).get("name", "")
            if name and name in prev_c:
                constructor_deltas[name] = _pts_delta(e.get("points"), prev_c[name])

        save_snapshot(
            "f1_alerted",
            "latest",
            {
                "drivers": {
                    e.get("Driver", {}).get("code", ""): f1_points(e.get("points"))
                    for e in drivers[:5]
                },
                "constructors": {
                    e.get("Constructor", {}).get("name", ""): f1_points(e.get("points"))
                    for e in constructors[:5]
                },
                "points_hash": points_hash,
            },
        )
    except Exception as _delta_err:
        logger.error(
            "f1 standings delta compute/save failed: %s %s",
            type(_delta_err).__name__,
            _delta_err,
        )
    return driver_deltas, constructor_deltas


@tasks.loop(minutes=30)
@loop_error_handler("f1_standings_loop")
async def f1_standings_loop():
    if _ctx is None:
        return
    await _check_ics_stale()
    if not await _f1_active_window() and not await _late_check_due("standings"):
        return
    try:
        next_race = await _next_race_start()
    except Exception:
        next_race = None
    try:
        await refresh_f1db_cards(next_race)
    except Exception as e:
        logger.warning("f1db refresh raised: %s %s", type(e).__name__, e)
    global _f1_standings_hash

    session = _get_session()
    drivers, constructors, round_no, _ = await fetch_f1_standings(session, fresh=True)
    from utils.failure_alert import record_failure, record_success
    from utils.f1_fetch import standings_fetch_error

    err = standings_fetch_error()
    if err:
        record_failure("Jolpica standings", after_s=60 * 60, detail=err)
    else:
        record_success("Jolpica standings")

    if not drivers:
        return

    # Points only: a 0-point entrant joining the table is not a standings change.
    current_hash = ",".join(
        sorted(
            f"{e.get('Driver', {}).get('driverId', '?')}:{f1_points(e.get('points'))}"
            for e in drivers
            if f1_points(e.get("points")) > 0
        )
    )

    from utils.context_store import get_snapshots, save_snapshot

    prev = get_snapshots("f1_alerted", 1)
    prev_snap = {k: v for k, v in prev[0].items() if k != "date"} if prev else {}

    if _f1_standings_hash is None:
        _f1_standings_hash = prev_snap.get("points_hash")
    if _f1_standings_hash is None:
        _f1_standings_hash = current_hash
        save_snapshot("f1_alerted", "latest", {**prev_snap, "points_hash": current_hash})
        return

    if current_hash == _f1_standings_hash:
        return

    uids = get_subscribers_for_source("f1")
    baseline_hash = _f1_standings_hash
    _f1_standings_hash = current_hash

    driver_deltas, constructor_deltas = _record_standings(
        drivers, constructors, prev_snap, current_hash
    )
    result = await deliver_or_release(
        _ctx,
        category="f1_standings",
        key=None,
        uids=uids,
        builder=lambda: f1_standings_card(
            drivers,
            constructors,
            round_no,
            driver_deltas=driver_deltas,
            constructor_deltas=constructor_deltas,
        ),
        label="f1_standings",
        source="f1",
        claim=False,
        give_up_after_s=60 * 60,
    )
    if result.status == "sent":
        logger.info(
            "f1_standings_loop: standings changed, notified %d subscribers", result.delivered
        )
    elif result.status == "released":
        _f1_standings_hash = baseline_hash
        save_snapshot("f1_alerted", "latest", {**prev_snap, "points_hash": baseline_hash})
        logger.warning("f1_standings_loop: notification not delivered; will retry")
    elif result.status != "skipped":
        logger.error(
            "f1_standings_loop: notification failed: status=%s delivered=%d",
            result.status,
            result.delivered,
        )


_RACE_RESULT_SOURCE = "F1 race result"
_RACE_RESULT_MIN_AGE = timedelta(hours=12)
_RACE_RESULT_MAX_AGE = timedelta(days=3)


async def _check_jolpica_behind_ics(race_data: dict | None) -> None:
    from utils.f1_format import f1_is_race
    from utils.failure_alert import record_failure, record_success

    try:
        now = datetime.now(KST)
        races = [
            e
            for e in await _f1_ics_events()
            if f1_is_race(e["summary"])
            and _RACE_RESULT_MIN_AGE <= now - e["start_kst"] <= _RACE_RESULT_MAX_AGE
        ]
        if not races:
            return
        ics_race = max(races, key=lambda e: e["start_kst"])
        # Jolpica dates are UTC; one day of slack absorbs a date-line race, and
        # consecutive Grands Prix are at least a week apart.
        ics_date = ics_race["start_kst"].astimezone(timezone.utc).date()
        if race_data is None:
            if _race_result_sent(ics_date):
                return
            # None also covers a transient network error, so require two ticks in a row.
            record_failure(
                _RACE_RESULT_SOURCE,
                after_s=30 * 60,
                detail=f"Jolpica empty: {ics_race['summary']}"[:120],
            )
            return
        try:
            jolpica_date = _date.fromisoformat(race_data.get("date", ""))
        except ValueError:
            jolpica_date = None
        if jolpica_date is None or jolpica_date < ics_date - timedelta(days=1):
            if _race_result_sent(ics_date):
                return
            record_failure(
                _RACE_RESULT_SOURCE,
                after_s=0,
                detail=f"Jolpica R{race_data.get('round', '?')} {jolpica_date} < ICS {ics_date}",
            )
        else:
            record_success(_RACE_RESULT_SOURCE)
    except Exception as e:
        logger.warning("f1 race result staleness check failed: %s %s", type(e).__name__, e)


_RESULT_SNAPSHOT_TYPE = "f1_result_sent"
_REVISION_WINDOW = timedelta(hours=72)
_MAX_REVISIONS = 2


def _result_snapshot(race_data: dict) -> dict:
    results = race_data.get("results") or []
    positions, points = {}, {}
    for e in results:
        code = (e.get("Driver") or {}).get("code", "???")
        points[code] = f1_points(e.get("points"))
        if str(e.get("positionText", "")).isdigit():
            try:
                positions[code] = int(e.get("position"))
            except (TypeError, ValueError):
                pass
    return {
        "n": len(results),
        "race_date": race_data.get("date", ""),
        "positions": positions,
        "points": points,
    }


def _top10(snap: dict) -> dict:
    return {c: p for c, p in (snap.get("positions") or {}).items() if p <= 10}


def _save_result_snapshot(season: str, round_no: str, snap: dict) -> None:
    from utils.context_store import save_snapshot

    save_snapshot(_RESULT_SNAPSHOT_TYPE, f"{season}-R{round_no}", snap)


def _load_result_snapshot(season: str, round_no: str) -> dict | None:
    from utils.context_store import get_snapshots

    key = f"{season}-R{round_no}"
    return next((s for s in get_snapshots(_RESULT_SNAPSHOT_TYPE, 30) if s["date"] == key), None)


def _race_result_sent(race_date: _date) -> bool:
    from utils.context_store import get_snapshots

    floor = (race_date - timedelta(days=1)).isoformat()
    return any(
        (s.get("race_date") or "") >= floor for s in get_snapshots(_RESULT_SNAPSHOT_TYPE, 30)
    )


def _race_start_utc(race_data: dict) -> datetime | None:
    try:
        start = datetime.fromisoformat(race_data.get("date", ""))
    except ValueError:
        return None
    t = (race_data.get("time") or "").rstrip("Z")
    if t:
        try:
            hh, mm, *_ = t.split(":")
            start = start.replace(hour=int(hh), minute=int(mm))
        except ValueError:
            pass
    return start.replace(tzinfo=timezone.utc)


async def _check_result_revision(
    race_data: dict,
    season: str,
    round_no: str,
    uids: list[int],
    window: timedelta = _REVISION_WINDOW,
):
    start = _race_start_utc(race_data)
    if start is None or datetime.now(timezone.utc) - start > window:
        return
    sent = _load_result_snapshot(season, round_no)
    cur = _result_snapshot(race_data)
    if sent is None:
        _save_result_snapshot(season, round_no, {**cur, "revisions": 0})
        return
    # An empty or shorter classification is a partial Jolpica response, not a revision.
    if not cur["n"] or cur["n"] < sent.get("n", 0) or len(_top10(cur)) < len(_top10(sent)):
        return
    if _top10(cur) == _top10(sent) and cur["points"] == sent.get("points"):
        return
    revisions = sent.get("revisions", 0)
    if revisions >= _MAX_REVISIONS:
        return
    digest = hashlib.sha1(
        json.dumps([cur["positions"], cur["points"]], sort_keys=True).encode()
    ).hexdigest()[:12]
    sent_positions = sent.get("positions") or {}
    result = await deliver_or_release(
        _ctx,
        category="f1_result_rev",
        key=f"f1_result_rev:{season}:{round_no}:{digest}",
        uids=uids,
        builder=lambda: format_f1_race_result(
            race_data,
            sent_positions=sent_positions,
            points_only=cur["positions"] == sent_positions,
        ),
        label="f1_result_rev",
        source="f1",
        give_up_after_s=60 * 60,
    )
    if result.status in ("sent", "gave_up", "duplicate"):
        _save_result_snapshot(season, round_no, {**cur, "revisions": revisions + 1})
    if result.status == "sent":
        changed = {
            field: {
                c: [prev.get(c), now.get(c)]
                for c in sorted(set(prev) | set(now))
                if prev.get(c) != now.get(c)
            }
            for field, prev, now in (
                ("positions", sent_positions, cur["positions"]),
                ("points", sent.get("points") or {}, cur["points"]),
            )
        }
        logger.info(
            "f1_result_loop: race result revision %d sent for %s R%s -> %d users; changed %s",
            revisions + 1,
            season,
            round_no,
            result.delivered,
            changed,
        )
    elif result.status not in ("skipped", "duplicate"):
        logger.error(
            "f1_result_loop: race result revision failed for %s R%s: status=%s delivered=%d",
            season,
            round_no,
            result.status,
            result.delivered,
        )


async def _race_control_section(race_data: dict) -> str:
    start = _race_start_utc(race_data)
    if start is None:
        return ""
    try:
        sessions = await fetch_openf1_sessions(start.year)
        for s in sessions or []:
            if s.get("session_name") != "Race":
                continue
            s_start, s_end = _parse_iso(s.get("date_start")), _parse_iso(s.get("date_end"))
            if s_start is None or s_end is None or abs(s_start - start) > timedelta(days=1):
                continue
            # OpenF1 free tier answers 401 until 30 min after the session ends.
            if datetime.now(timezone.utc) - s_end <= timedelta(minutes=35):
                return ""
            return format_race_control(await fetch_race_control(s.get("session_key")))
    except Exception as e:
        logger.warning("f1_result_loop: race_control section failed: %s %s", type(e).__name__, e)
    return ""


@tasks.loop(minutes=30)
@loop_error_handler("f1_result_loop")
async def f1_result_loop():
    if _ctx is None:
        return
    if not await _f1_active_window() and not await _late_check_due("result"):
        return
    session = _get_session()
    race_data = await fetch_f1_last_result(session)
    await _check_jolpica_behind_ics(race_data)
    if not race_data:
        return

    season = race_data.get("season", "")
    round_no = race_data.get("round", "")
    if not season or not round_no:
        return

    state_key = f"f1_result_{season}_{round_no}"
    from utils.db_storage import has_notification_key

    race_date_str = race_data.get("date", "")
    if race_date_str:
        try:
            if (_date.today() - _date.fromisoformat(race_date_str)).days > 3:
                uids = get_subscribers_for_source("f1")
                if uids and has_notification_key("f1_result", state_key):
                    await _check_result_revision(
                        race_data, season, round_no, uids, window=_LATE_CHECK_WINDOW
                    )
                else:
                    logger.info(
                        "f1_result_loop: stale race %s R%s (%s), skip DM",
                        season,
                        round_no,
                        race_date_str,
                    )
                return
        except ValueError:
            pass

    uids = get_subscribers_for_source("f1")
    if not uids:
        return

    _race_data = race_data

    sent = has_notification_key("f1_result", state_key)
    rc_section = "" if sent else await _race_control_section(race_data)
    result = await deliver_or_release(
        _ctx,
        category="f1_result",
        key=state_key,
        uids=uids,
        builder=lambda: format_f1_race_result(_race_data, extra_section=rc_section),
        label="f1_result",
        source="f1",
        give_up_after_s=60 * 60,
    )
    if result.status == "sent":
        _save_result_snapshot(season, round_no, {**_result_snapshot(race_data), "revisions": 0})
        logger.info(
            "f1_result_loop: race result sent for %s R%s -> %d users",
            season,
            round_no,
            result.delivered,
        )
    elif result.status == "duplicate":
        await _check_result_revision(race_data, season, round_no, uids, window=_LATE_CHECK_WINDOW)
    elif result.status != "skipped":
        logger.error(
            "f1_result_loop: race result send failed for %s R%s: status=%s delivered=%d",
            season,
            round_no,
            result.status,
            result.delivered,
        )


_SESSION_SOURCE = "OpenF1 session result"
# OpenF1 free tier answers 401 until 30 min after the session ends.
_SESSION_MIN_AGE = timedelta(minutes=30)
_SESSION_MAX_AGE = timedelta(hours=3)
_SESSION_ALERT_AGE = timedelta(hours=2, minutes=30)
_ICS_MATCH_TOLERANCE = timedelta(minutes=30)
_MIN_CLASSIFIED = 10

_session_done: set = set()
_session_alerted: set = set()


def _parse_iso(v) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(v))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def f1_session_candidates(
    sessions: list[dict], events: list[dict], now: datetime
) -> list[tuple[dict, dict]]:
    out = []
    for s in sessions:
        if s.get("session_name") == "Race" or s.get("is_cancelled"):
            continue
        start, end = _parse_iso(s.get("date_start")), _parse_iso(s.get("date_end"))
        if start is None or end is None:
            continue
        if not (now - _SESSION_MAX_AGE <= end <= now - _SESSION_MIN_AGE):
            continue
        ev = min(events, key=lambda e: abs(e["start_kst"] - start), default=None)
        if ev is None or abs(ev["start_kst"] - start) > _ICS_MATCH_TOLERANCE:
            continue
        out.append((s, ev))
    return out


async def _deliver_session_result(s: dict, ev: dict, uids: list[int], now: datetime) -> None:
    from utils.failure_alert import record_failure, record_success

    key = s.get("session_key")
    from utils.db_storage import has_notification_key

    if has_notification_key("f1_session", f"f1_session_{key}"):
        _session_done.add(key)
        return
    gp = f1_gp_name(ev["summary"]).removeprefix("F1 ")
    session_label = f1_session_short(ev["summary"])
    results = await fetch_session_result(key)
    if classified_count(results) < _MIN_CLASSIFIED:
        if (
            now - _parse_iso(s.get("date_end")) >= _SESSION_ALERT_AGE
            and key not in _session_alerted
        ):
            _session_alerted.add(key)
            logger.warning(
                "f1_session_result_loop: no result yet for session %s (%s)", key, ev["summary"]
            )
            record_failure(_SESSION_SOURCE, after_s=0, detail=f"{gp} {session_label}")
        return
    drivers = await fetch_session_drivers(key)
    if not drivers:
        logger.warning("f1_session_result_loop: drivers unavailable for session %s", key)
        if (
            now - _parse_iso(s.get("date_end")) >= _SESSION_ALERT_AGE
            and key not in _session_alerted
        ):
            _session_alerted.add(key)
            record_failure(_SESSION_SOURCE, after_s=0, detail=f"{gp} {session_label} drivers")
        return
    text = format_session_result(gp, session_label, results, drivers, s.get("session_name", ""))
    try:
        practice = str(s.get("session_name", "")).startswith("Practice")
        rc_section = format_race_control(
            await asyncio.wait_for(fetch_race_control(key), 5), keep_sc=not practice
        )
    except Exception as e:
        logger.warning(
            "f1_session_result_loop: race_control section failed: %s %s", type(e).__name__, e
        )
        rc_section = ""
    if rc_section:
        text.sections.append(rc_section)
    result = await deliver_or_release(
        _ctx,
        category="f1_session",
        key=f"f1_session_{key}",
        uids=uids,
        builder=lambda: text,
        label="f1_session",
        source="f1",
        give_up_after_s=10 * 60,
    )
    if result.status == "sent":
        _session_done.add(key)
        record_success(_SESSION_SOURCE)
        logger.info(
            "f1_session_result_loop: session %s result sent -> %d users", key, result.delivered
        )
    elif result.status == "duplicate":
        _session_done.add(key)
    elif result.status != "skipped":
        logger.error(
            "f1_session_result_loop: session %s send failed: status=%s delivered=%d",
            key,
            result.status,
            result.delivered,
        )


@tasks.loop(minutes=5)
@loop_error_handler("f1_session_result_loop")
async def f1_session_result_loop():
    if _ctx is None:
        return
    if not await _f1_active_window():
        return
    from utils.failure_alert import record_failure, record_success

    uids = get_subscribers_for_source("f1")
    if not uids:
        return
    now = datetime.now(timezone.utc)
    sessions = await fetch_openf1_sessions(now.year)
    if sessions is None:
        record_failure("OpenF1 sessions", after_s=145 * 60, detail="sessions fetch failed")
        return
    record_success("OpenF1 sessions")
    try:
        events = await _f1_ics_events()
    except Exception as e:
        logger.warning("f1_session_result_loop: ICS unavailable: %s %s", type(e).__name__, e)
        return
    for s, ev in f1_session_candidates(sessions, events, now):
        if s.get("session_key") in _session_done:
            continue
        try:
            await _deliver_session_result(s, ev, uids, now)
        except Exception as e:
            logger.warning(
                "f1_session_result_loop: session %s failed: %s %s",
                s.get("session_key"),
                type(e).__name__,
                e,
            )
            record_failure(
                "F1 session delivery",
                after_s=60 * 60,
                detail=f"{s.get('session_key')}: {type(e).__name__}",
            )
        else:
            record_success("F1 session delivery")
