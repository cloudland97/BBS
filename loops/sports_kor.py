"""South Korea national team checks (ESPN): live events, lineup, result; driven by loops/sports.py."""

import logging
from datetime import datetime, timedelta

from config import KOR_NT_ESPN_ID, KOR_NT_ICS_URL, KST
from utils import (
    fetch_ics_bytes_cached,
    find_lineup_window_match,
    find_live_match,
    find_next_event,
    parse_events,
)
from utils.cards import ACCENT_KOR, Card, as_section
from utils.espn_kor import (
    fetch_espn_summary,
    fetch_kor_results,
    find_espn_event,
    parse_espn_events,
    parse_espn_lineup,
    parse_espn_result,
    score_line as espn_score_line,
)
from utils.fotmob import ko_team_name
from utils.matchcentre_format import format_fotmob_result_card
from utils.db_storage import get_kor_nt_subscribers, has_notification_key, mark_notification_sent
from utils.i18n import t as _t_i18n
from utils.spurs_live_format import (
    _LIVE_HOLD_TICKS,
    _RESULT_SETTLED_AFTER,
    _RESULT_SETTLED_AFTER_ET,
    _format_live_event,
    _format_sub_group,
    _sub_group_key,
)
from loops.context import LoopContext, deliver_or_release

logger = logging.getLogger(__name__)

# Only fixtures this close are DM'd: Asian Cup 2027 fixtures carry placeholder dates (FotMob matchDateTbd).
_KOR_NOTIFY_AHEAD = timedelta(days=8)

# A KOR result older than this is never sent, so a restart cannot replay an old match.
_KOR_RESULT_MAX_AGE = timedelta(days=3)

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    """Store shared context needed by the KOR checks."""
    global _ctx
    _ctx = ctx


class _KorLive:
    event_id: str | None = None
    alerted_ids: set[str] = set()
    alerted_sigs: set[tuple] = set()
    held_ticks: dict[str, int] = {}
    # (side, minute) -> [sub views, quiet ticks]; see _drain_kor_subs.
    sub_hold: dict[tuple, list] = {}


_kor_live = _KorLive()
# ESPN files one minute's substitutions over several minutes (2026-11-17 QAT-KOR 60': 00:19-00:26).
_SUB_QUIET_TICKS = 2


def _drain_kor_subs(flush: bool = False) -> list[tuple[Card, str]]:
    """Sub cards whose group got no new member for _SUB_QUIET_TICKS ticks (all when flushing)."""
    out = []
    for key, entry in list(_kor_live.sub_hold.items()):
        if flush or entry[1] >= _SUB_QUIET_TICKS:
            out.append(_format_sub_group(entry[0], _t_i18n("odds_kor"), ACCENT_KOR))
            del _kor_live.sub_hold[key]
        else:
            entry[1] += 1
    return out


# (kind in the Spurs formatter, detail) per normalized ESPN kind.
_KOR_LIVE_KINDS = {
    "goal": ("goal", ""),
    "own_goal": ("goal", "Own"),
    "penalty": ("goal", "Penalty"),
    "yellow": ("card", "Yellow"),
    "second_yellow": ("card", "SecondYellow"),
    "red": ("card", "StraightRed"),
    "sub": ("sub", ""),
}


def _kor_sig(e: dict) -> tuple:
    return (e["kind"], e["side"], e["minute"], e["player_raw"])


# ICS uid -> (ESPN event id, league slug), kept once found; uids already warned about.
_kor_espn_events: dict[str, tuple[str, str]] = {}
_kor_espn_warned: set[str] = set()
# Consecutive failed summary fetches per uid; a stored id is dropped after 3 (ESPN may re-key).
_kor_espn_misses: dict[str, int] = {}


async def _kor_espn_event(match: dict) -> tuple[str, str] | None:
    found = _kor_espn_events.get(match["uid"])
    if found is None:
        found = await find_espn_event(match["start_kst"])
        if found:
            _kor_espn_events[match["uid"]] = found
    return found


async def _kor_live_tick() -> list[tuple[Card, str]]:
    """South Korea live event cards to send, from ESPN key events; the first tick only seeds."""
    live = find_live_match(parse_events(await fetch_ics_bytes_cached(KOR_NT_ICS_URL)))
    if not live:
        _kor_live.event_id = None
        return _drain_kor_subs(flush=True)
    from utils.failure_alert import record_failure, record_success

    found = await _kor_espn_event(live)
    if not found:
        if live["uid"] not in _kor_espn_warned:
            _kor_espn_warned.add(live["uid"])
            logger.warning("kor live: no ESPN event for %s", live["summary"])
        record_failure(
            "KOR live events", after_s=10 * 60, detail=f"no ESPN event: {live['summary']}"
        )
        return []
    event_id, league = found
    summary = await fetch_espn_summary(event_id, league)
    if summary is None:
        record_failure("KOR live events", after_s=2 * 60, detail=f"ESPN summary {event_id}")
        misses = _kor_espn_misses.get(live["uid"], 0) + 1
        _kor_espn_misses[live["uid"]] = misses
        if misses >= 3:
            _kor_espn_events.pop(live["uid"], None)
            _kor_espn_misses.pop(live["uid"], None)
        return []
    _kor_espn_misses.pop(live["uid"], None)
    record_success("KOR live events")
    events = parse_espn_events(summary)
    if _kor_live.event_id != event_id:
        try:
            pre = summary["header"]["competitions"][0]["status"]["type"]["state"] == "pre"
        except (KeyError, TypeError, IndexError):
            pre = False
        # A started match always lists at least its kickoff; an empty seed would replay history.
        if not pre and not summary.get("keyEvents"):
            return []
        _kor_live.event_id = event_id
        _kor_live.alerted_ids = {e["id"] for e in events}
        _kor_live.alerted_sigs = {_kor_sig(e) for e in events if e["player_raw"]}
        _kor_live.held_ticks = {}
        return _drain_kor_subs(flush=True)

    try:
        opp = next(
            ko_team_name(c["team"]["displayName"])
            for c in summary["header"]["competitions"][0]["competitors"]
            if str(c["team"]["id"]) != str(KOR_NT_ESPN_ID)
        )
    except (KeyError, TypeError, IndexError, StopIteration):
        opp = ""
    out: list[tuple[Card, str]] = []
    for e in events:
        if e["id"] in _kor_live.alerted_ids:
            continue
        if e["player_raw"] and _kor_sig(e) in _kor_live.alerted_sigs:
            continue
        if not e["player_raw"]:
            held = _kor_live.held_ticks.get(e["id"], 0)
            if held < _LIVE_HOLD_TICKS:
                _kor_live.held_ticks[e["id"]] = held + 1
                continue
        # Marked before the send: an attempted DM cannot be recalled, so it is never retried.
        _kor_live.alerted_ids.add(e["id"])
        if e["player_raw"]:
            _kor_live.alerted_sigs.add(_kor_sig(e))
        kind, detail = _KOR_LIVE_KINDS[e["kind"]]
        view = {
            "kind": kind,
            "side": "tot" if e["side"] == "kor" else "opp",
            "detail": e["off"] if kind == "sub" else detail,
            "player": e["player"],
            "minute": e["minute"],
            "assist": e["assist"],
            "team": opp,
        }
        if kind == "sub":
            entry = _kor_live.sub_hold.setdefault(_sub_group_key(view), [[], 0])
            entry[0].append(view)
            entry[1] = 0
            continue
        score = espn_score_line(summary, events) if kind == "goal" else ""
        out.append(_format_live_event(view, score, _t_i18n("odds_kor"), ACCENT_KOR))
    # Held subs happened before anything first seen this tick (a sub's goal must not precede it).
    return _drain_kor_subs() + out


def _kor_lineup_card(lineup: dict) -> Card:
    title = _t_i18n("lineup").replace("**", "")
    sections = []
    for side in sorted(lineup["sides"], key=lambda s: not s["is_kor"]):
        team = _t_i18n("odds_kor") if side["is_kor"] else ko_team_name(side["team"])
        formation = f" ({side['formation']})" if side["formation"] else ""
        lines = [f"\U0001f455 **{team}**{formation}"]
        lines += [f"{p['jersey']} {p['name']}" for p in side["starters"]]
        if side["bench"]:
            bench = ", ".join(f"{p['jersey']} {p['name']}" for p in side["bench"])
            lines.append(f"-# {_t_i18n('bench')}: {bench}")
        sections.append(as_section("\n".join(lines)))
    home, away = (ko_team_name(s["team"]) for s in lineup["sides"])
    return Card(
        ACCENT_KOR,
        title,
        subtitle=lineup["league"],
        sections=sections,
        summary=f"{title} · {home} vs {away}",
    )


# ESPN may show a predicted XI earlier; team sheets are published about 60 min before kickoff.
_KOR_LINEUP_AHEAD = timedelta(minutes=75)


async def _kor_lineup_check() -> tuple[Card, str] | None:
    """South Korea lineup (card, dedupe key) to send from ESPN, once per fixture; None otherwise."""
    from utils.failure_alert import record_failure, record_success

    match = find_lineup_window_match(parse_events(await fetch_ics_bytes_cached(KOR_NT_ICS_URL)))
    if not match:
        return None
    kickoff = match["start_kst"]
    key = f"kor_nt_lineup:{match['uid']}"
    if has_notification_key("lineup", key):
        return None
    now = datetime.now(KST)
    if kickoff - now > _KOR_LINEUP_AHEAD:
        return None
    lineup = None
    found = await _kor_espn_event(match)
    if found:
        summary = await fetch_espn_summary(*found)
        if summary:
            lineup = parse_espn_lineup(summary)
    if lineup:
        record_success("KOR lineup")
        return _kor_lineup_card(lineup), key
    if now >= kickoff + timedelta(minutes=5):
        minutes_since = int((now - kickoff).total_seconds() // 60)
        detail = f"no ESPN XI {minutes_since}min after kickoff: {match['summary']}"
        record_failure("KOR lineup", after_s=0, detail=detail[:120])
    return None


async def _report_missing_ko_names() -> None:
    """Tell the operator once per player id about Korea players rendered without a Korean name."""
    try:
        from utils.espn_kor import pop_missing_espn_names
        from utils.tg_notify import notify_missing_ko_names

        new = [
            (pid, name)
            for pid, name in sorted(pop_missing_espn_names())
            if not has_notification_key("ops", f"kor_name_missing:{pid}")
        ]
        # Mark only after Telegram accepted it, so an outage re-reports on the next render.
        if new and await notify_missing_ko_names(new):
            for pid, _ in new:
                mark_notification_sent("ops", f"kor_name_missing:{pid}")
    except Exception as e:
        logger.warning("missing Korean name report failed: %s %s", type(e).__name__, e)


async def _kor_result_check() -> None:
    """South Korea result DM from ESPN alone, once per match; any gap retries next tick."""
    from utils.failure_alert import record_failure, record_success

    events = await fetch_kor_results()
    if events is None:
        record_failure("KOR result", after_s=60 * 60, detail="ESPN results")
        return
    record_success("KOR result")
    now = datetime.now(KST)
    started = []
    malformed = 0
    for ev in events:
        try:
            # A postponed or abandoned past fixture must not shadow the last finished match.
            if not ev["competitions"][0]["status"]["type"]["completed"]:
                continue
            ko = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
            started.append((ko, str(ev["id"]), str(ev["league"]["slug"])))
        except (AttributeError, TypeError, KeyError, IndexError, ValueError):
            malformed += 1
    if malformed:
        record_failure(
            "KOR result schedule",
            after_s=60 * 60,
            detail=f"{malformed}/{len(events)} ESPN events unreadable",
        )
    else:
        record_success("KOR result schedule")
    started = [s for s in started if s[0] <= now]
    if not started:
        return
    kickoff, event_id, league = max(started)
    key = f"kor_nt_result:espn:{event_id}"
    if now - kickoff > _KOR_RESULT_MAX_AGE or now < kickoff + _RESULT_SETTLED_AFTER:
        return
    if has_notification_key("result", key):
        return

    summary = await fetch_espn_summary(event_id, league)
    if summary is None:
        record_failure("KOR result summary", after_s=60 * 60, detail=f"ESPN summary {event_id}")
        return
    record_success("KOR result summary")
    result = parse_espn_result(summary)
    if result is None:
        # The schedule already lists the match as completed, so this is not "still playing".
        record_failure("KOR result parse", after_s=60 * 60, detail=f"ESPN summary {event_id}")
        return
    record_success("KOR result parse")
    extra_time = result["short"] in ("AET", "Pen")
    if now < kickoff + (_RESULT_SETTLED_AFTER_ET if extra_time else _RESULT_SETTLED_AFTER):
        return

    # Per side, so a goal filed under the wrong team (own-goal side is unverified) is caught too.
    home_goals = sum(1 for g in result["goals"] if g["home"])
    counted = (home_goals, len(result["goals"]) - home_goals)
    scored = (result["hs"], result["as"])
    if counted != scored:
        record_failure(
            "KOR result goals", after_s=0, detail=f"goal events {counted} vs score {scored}"
        )
    else:
        record_success("KOR result goals")

    try:
        next_fx = find_next_event(parse_events(await fetch_ics_bytes_cached(KOR_NT_ICS_URL)))
    except Exception as e:
        logger.warning("kor result next fixture failed: %s", type(e).__name__)
        next_fx = None
    card = format_fotmob_result_card(result, KOR_NT_ESPN_ID, ACCENT_KOR, next_fx)
    delivery = await deliver_or_release(
        _ctx,
        category="result",
        key=key,
        uids=get_kor_nt_subscribers(),
        builder=lambda: card,
        label="kor_result",
        source="kor_nt",
        give_up_after_s=10 * 60,
    )
    logger.info("kor result notification %s: %s", delivery.status, key)
