"""Sports background loops: live_score_loop, notify_loop, lineup_loop, result_loop.
F1 loops live in sports_f1.py."""

import asyncio
import logging
from datetime import datetime, timedelta
from typing import NamedTuple

from discord.ext import tasks

from config import (
    FOOTBALL_DATA_TEAM_ID,
    KOR_NT_ICS_URL,
    SPURS_ICS_URL,
    F1_ICS_URL,
    F1_SKIP_GPS,
    KST,
)
from utils import (
    fetch_fd_h2h,
    fetch_fd_match,
    fetch_ics_bytes_cached,
    fetch_pulselive_envelope,
    fetch_pulselive_events,
    fetch_pulselive_result,
    fetch_opponent_standing,
    fetch_standings_mini,
    find_fd_match_cached,
    find_lineup_window_match,
    find_live_match,
    find_next_event,
    find_next_n_events,
    find_recent_spurs_match,
    notify_card,
    f1_session_label,
    format_h2h_message,
    format_matchcentre_result_message,
    format_opponent_brief,
    format_result_message,
    format_standings_mini,
    get_subscribers_for_source,
    make_key,
    parse_events,
)
from utils.cards import ACCENT_F1, ACCENT_KOR, ACCENT_SPURS, Card, as_section, heading
from utils.f1db import format_circuit_card, load_circuit_card
from utils.fotmob import implied_pct, ko_player_name, ko_team_name
from utils.football_data import fetch_espn_pickcenter
from utils.fpl_fetch import fetch_fpl_availability
from utils.fpl_format import absentees_section
from utils.ics import f1_is_race, ko_match_title
from utils.lineup_chain import fetch_lineup_any
from utils.matchcentre_format import matchcentre_lineup_card
from utils.db_storage import (
    get_kor_nt_subscribers,
    get_spurs_key_only_uids,
    has_notification_key,
    mark_notification_sent,
)
from utils.decorators import loop_error_handler
from utils.i18n import t as _t_i18n, weekday_ko
from loops.context import LoopContext, alert_window_release, within_window, deliver_or_release
from loops import sports_kor
from loops.sports_kor import (
    _KOR_NOTIFY_AHEAD,
    _kor_live_tick,
    _kor_lineup_check,
    _kor_result_check,
    _report_missing_ko_names,
)
from utils.spurs_live_format import (
    _LIVE_HOLD_TICKS,
    _RESULT_SETTLED_AFTER,
    _RESULT_SETTLED_AFTER_ET,
    _format_goal_cancelled,
    _format_live_event,
    _format_sub_group,
    _group_tick_events,
    _missing_goals,
    _new_live_events,
    _score_line,
    _unique_by_key,
)

logger = logging.getLogger(__name__)


class _LiveState:
    match_uid: str | None = None
    # Pulselive event keys already alerted this match. None means no match is live.
    alerted_keys: set[str] | None = None
    # Pids alerted per slot ("" for an unnamed send); the feed re-keys one event as it revises it.
    alerted_slots: dict[str, list[str]] | None = None
    # Ticks each unnamed event (by key) has been held waiting for its player name.
    held_ticks: dict[str, int] = {}
    # Consecutive ticks each alerted goal (slot, pid) has been absent from the feed.
    goal_missing: dict[tuple[str, str], int] = {}
    # Live-match tick count, the tick each goal (slot, pid) was alerted, and the due set last fetched for.
    tick: int = 0
    goal_alert_tick: dict[tuple[str, str], int] = {}
    due_fetched: frozenset[tuple[str, str]] = frozenset()
    due_fetch_tick: int = 0


_live = _LiveState()

# Spurs in-play DM labels skipped for subscribers whose live_level is 'key'.
_MINOR_LIVE_LABELS = frozenset({"yellow_card", "sub_alert"})

# An alerted goal absent this many ticks, with the score below the goals alerted, was cancelled.
_GOAL_CANCEL_TICKS = 2
# While a missing goal is still counted in the score, re-read the score this often (ticks).
_DUE_REFETCH_TICKS = 3


def _live_targets(uids: list, label: str) -> list:
    """Drop 'key'-level subscribers from minor in-play DMs; a DB error sends to everyone."""
    if label not in _MINOR_LIVE_LABELS:
        return uids
    try:
        key_only = get_spurs_key_only_uids()
    except Exception as e:
        logger.warning("spurs live level lookup failed, sending unfiltered: %s", type(e).__name__)
        return uids
    return [u for u in uids if u not in key_only]


# Spurs ICS snapshot: UID -> (kickoff KST, summary); None until the first fetch, which never alerts.
_ics_snapshot: dict[str, tuple[datetime, str]] | None = None

# A truncated ICS response looks like every remaining fixture being cancelled
# at once. Below this fraction of the previous count, the tick is treated as a bad fetch.
_ICS_SHRINK_RATIO = 0.5

# A UID must be absent from this many consecutive ticks before it counts as a
# cancellation, so one flaky response cannot DM every subscriber.
_CANCEL_CONFIRM_TICKS = 2

# uid -> consecutive ticks it has been missing from the feed
_missing_uid_ticks: dict[str, int] = {}

# uid -> (candidate new start, consecutive ticks seen); a kickoff change DMs on the 2nd tick.
_postpone_seen: dict[str, tuple[datetime, int]] = {}

# Released cancel/postpone notices retry next tick; a send that keeps raising never reaches the
# zero-delivery give-up, so retries per dedupe key are capped here.
_NOTICE_MAX_RETRIES = 3
_notice_retries: dict[str, int] = {}


def _rearm_notice(key: str) -> bool:
    """Count one retry for a released notice; False once the cap is spent."""
    n = _notice_retries.get(key, 0) + 1
    if n > _NOTICE_MAX_RETRIES:
        _notice_retries.pop(key, None)
        logger.warning("notify_loop: %s still unsent after %d retries - dropping it", key, n - 1)
        return False
    _notice_retries[key] = n
    return True


# Strong refs so fire-and-forget tasks are not garbage-collected mid-run.
_bg_tasks: set[asyncio.Task] = set()

# A feed that stays shrunken (season end, calendar rebuild) is adopted as the
# new baseline after this many ticks, without cancellation DMs. The exact UID
# set is tracked, not just its size, so a feed alternating between two
# different reduced sets is not misread as steady.
_SHRINK_ACCEPT_TICKS = 3
_shrink_ticks = 0
_shrink_uids: frozenset[str] | None = None

# Wide enough that a shootout, which settles around kickoff+3h, is still inside
# the window. Only result_loop needs this; the /bbs command keeps the default.
_RESULT_WINDOW_HOURS = 4

# Past this, a match with no football-data status has had its extra time, its
# shootout and a margin on top; still nothing means the feed failed us.
_RESULT_GIVE_UP_AFTER = timedelta(hours=3, minutes=30)

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    """Store shared context needed by all loops in this module."""
    global _ctx
    _ctx = ctx
    sports_kor.setup(ctx)

    from utils.loop_registry import register, get_definition

    register(live_score_loop, get_definition("live_score_loop"))
    register(notify_loop, get_definition("notify_loop"))
    register(lineup_loop, get_definition("lineup_loop"))
    register(result_loop, get_definition("result_loop"))


async def _optional_section(coro, timeout: float = 5) -> str:
    """One optional DM section; "" when it is slow or fails, so the send never waits on it."""
    try:
        return await asyncio.wait_for(coro, timeout)
    except Exception as e:
        logger.warning("optional section skipped: %s %s", type(e).__name__, e)
        return ""


async def _h2h_suffix(kickoff: datetime, source: str) -> str:
    """M-30 DM head-to-head section. Returns empty string on failure."""
    if source != "spurs":
        return ""
    try:
        fd_match = await find_fd_match_cached(kickoff)
        if not fd_match:
            return ""
        h2h_data = await fetch_fd_h2h(fd_match["id"])
        h2h = format_h2h_message(h2h_data)
        return as_section(h2h) if h2h else ""
    except Exception as e:
        logger.warning("h2h_suffix failed: %s %s", type(e).__name__, e)
        return ""


async def _odds_suffix(kickoff: datetime, source: str) -> str:
    """M-30 DM expected win probability section (margin-removed 1X2). "" on any failure."""
    if source != "spurs":
        return ""
    try:
        return await _odds_section(kickoff, source)
    except Exception as e:
        logger.warning("odds_suffix failed: %s %s", type(e).__name__, e)
        return ""


async def _odds_section(kickoff: datetime, source: str) -> str:
    """ESPN pickcenter line for Spurs only; "" when ESPN has no allowlisted book for the match."""
    if source != "spurs":
        return ""
    try:
        espn = await asyncio.wait_for(fetch_espn_pickcenter(kickoff), 12)
    except Exception as e:
        logger.warning("espn odds failed: %s %s", type(e).__name__, e)
        return ""
    if not isinstance(espn, dict) or not espn.get("provider"):
        return ""
    pct = implied_pct(espn["odds"])
    if not pct:
        return ""
    ours = _t_i18n("src_spurs")
    theirs = ko_team_name(espn["opponent"])
    home, away = (ours, theirs) if espn["spurs_home"] else (theirs, ours)
    line = (
        f"{espn['provider']}  {home} {pct[0]}% · {_t_i18n('odds_draw')} {pct[1]}% · "
        f"{away} {pct[2]}%"
    )
    return heading(_t_i18n("odds_hdr")) + "\n" + line


def _circuit_card_suffix(start: datetime, summary: str) -> str:
    """F1 race D-1 DM circuit card section. Empty string for other sessions or on failure."""
    if not f1_is_race(summary):
        return ""
    try:
        card = load_circuit_card(start)
        return as_section(format_circuit_card(card)) if card else ""
    except Exception as e:
        logger.warning("circuit_card_suffix failed: %s %s", type(e).__name__, e)
        return ""


async def _opponent_brief_suffix(kickoff: datetime, source: str) -> str:
    """M-30 DM opponent league standing section (Spurs only). "" on failure."""
    if source != "spurs":
        return ""
    try:
        fd_match = await find_fd_match_cached(kickoff)
        if not fd_match:
            return ""
        row = await fetch_opponent_standing(fd_match)
        if not row:
            return ""
        return heading(format_opponent_brief(row))
    except Exception as e:
        logger.warning("opponent_brief_suffix failed: %s %s", type(e).__name__, e)
        return ""


@tasks.loop(seconds=60)
@loop_error_handler("live_score_loop")
async def live_score_loop():
    if _ctx is None:
        return
    from utils.failure_alert import record_failure, record_success

    try:
        pending = await asyncio.wait_for(_kor_live_tick(), 20)
    except Exception as e:
        pending = []
        logger.warning("kor live tick failed: %s %s", type(e).__name__, e)
        record_failure("KOR live tick", after_s=10 * 60, detail=type(e).__name__)
    else:
        record_success("KOR live tick")
    # Sent outside wait_for: a timeout must not cancel a fan-out midway.
    for card, label in pending:
        try:
            await _ctx.send_dms(get_kor_nt_subscribers(), card, label, source="kor_nt")
        except Exception as e:
            logger.error("kor live send failed: %s %s", type(e).__name__, e)
    spurs_ics = await fetch_ics_bytes_cached(SPURS_ICS_URL)
    live_event = find_live_match(parse_events(spurs_ics))

    if not live_event:
        _live.match_uid = None
        _live.alerted_keys = None
        _live.alerted_slots = None
        _live.held_ticks = {}
        _live.goal_missing = {}
        _live.goal_alert_tick = {}
        _live.due_fetched = frozenset()
        _live.due_fetch_tick = 0
        return

    kickoff = live_event["start_kst"]
    events = await fetch_pulselive_events(kickoff)
    if events is None:
        record_failure(
            "Spurs live events",
            after_s=2 * 60,
            detail=f"no event feed during live match: {live_event['summary']}"[:120],
        )
        return

    record_success("Spurs live events")

    # First detection: record every key already in the feed without sending, so a
    # bot restart mid-match never re-DMs events from before the restart.
    rows = _unique_by_key(events)
    if _live.match_uid != live_event["uid"]:
        _live.match_uid = live_event["uid"]
        _live.alerted_keys = {e["key"] for e in rows}
        _live.alerted_slots = {}
        for e in rows:
            _live.alerted_slots.setdefault(e["slot"], []).append(e["pid"])
        _live.held_ticks = {}
        _live.goal_missing = {}
        _live.tick = 0
        _live.goal_alert_tick = {}
        _live.due_fetched = frozenset()
        _live.due_fetch_tick = 0
        return

    _live.tick += 1
    alerted = _live.alerted_keys or set()
    slots = _live.alerted_slots if _live.alerted_slots is not None else {}
    _live.alerted_slots = slots
    new_events = []
    for e in _new_live_events(rows, alerted, slots):
        if not e["player"]:
            held = _live.held_ticks.get(e["key"], 0)
            if held < _LIVE_HOLD_TICKS:
                _live.held_ticks[e["key"]] = held + 1
                continue
        new_events.append(e)

    # An empty feed is not evidence that a goal was cancelled, so it neither counts nor resets.
    if rows:
        _live.goal_missing = {
            g: _live.goal_missing.get(g, 0) + 1 for g in _missing_goals(rows, slots)
        }
    due = [g for g, n in _live.goal_missing.items() if n >= _GOAL_CANCEL_TICKS]
    if not new_events and not due:
        return

    # Only goal DMs and corrections print the score line, so the envelope is fetched only then.
    # For corrections: when the due set changed, else every few ticks (the score can lag the events feed).
    score_line, scores = "", None
    due_set = frozenset(due)
    recheck = due and (
        due_set != _live.due_fetched or _live.tick - _live.due_fetch_tick >= _DUE_REFETCH_TICKS
    )
    if any(e["kind"] == "goal" for e in new_events) or recheck:
        _live.due_fetched = due_set
        _live.due_fetch_tick = _live.tick
        # Own goals already sit under the benefiting side in the feed (pulselive_events._side_for).
        feed_goals = {
            side: sum(1 for e in rows if e["kind"] == "goal" and e["side"] == side)
            for side in ("tot", "opp")
        }
        try:
            envelope = await asyncio.wait_for(fetch_pulselive_envelope(kickoff), 4)
        except Exception as e:
            logger.warning("score line skipped: %s %s", type(e).__name__, e)
            envelope = None
        score_line, scores = _score_line(envelope, live_event, feed_goals)

    uids = get_subscribers_for_source("spurs")
    attempted: set[str] = set()
    try:
        for group in _group_tick_events(new_events):
            # Marked before the send: an attempted DM cannot be recalled, so it
            # must never be retried. Events never reached stay unalerted.
            for event in group:
                attempted.add(event["key"])
                slots.setdefault(event["slot"], []).append(event["pid"])
                if event["kind"] == "goal":
                    _live.goal_alert_tick[(event["slot"], event["pid"])] = _live.tick
            msg, label = (
                _format_sub_group(group)
                if group[0]["kind"] == "sub"
                else _format_live_event(group[0], score_line)
            )
            targets = _live_targets(uids, label)
            if targets:
                await _ctx.send_dms(targets, msg, label, source="spurs")
    finally:
        _live.alerted_keys = alerted | attempted

    if scores is None:
        return
    for side in ("tot", "opp"):
        prefix = f"goal:{side}:"
        side_due = [g for g in due if g[0].startswith(prefix)]
        recent = {
            g
            for g, t in _live.goal_alert_tick.items()
            if g[0].startswith(prefix) and _live.tick - t <= _GOAL_CANCEL_TICKS
        }
        for g in side_due:
            if recent - {g}:
                # Another fresh goal DM on this side was this goal's revision: forget it silently.
                slots[g[0]].remove(g[1])
                del _live.goal_missing[g]
        due = [g for g in due if g in _live.goal_missing]
        alerted_n = sum(len(p) for s, p in slots.items() if s.startswith(prefix))
        cancelled = [g for g in due if g[0].startswith(prefix)][: max(0, alerted_n - scores[side])]
        for slot, pid in cancelled:
            # Forgotten before the send, like an alert: a correction is never repeated.
            slots[slot].remove(pid)
            del _live.goal_missing[(slot, pid)]
            msg, label = _format_goal_cancelled(score_line)
            await _ctx.send_dms(uids, msg, label, source="spurs")


async def _notify_cancelled(
    uid: str, old_start: datetime, old_summary: str, now: datetime, spurs_uids: list
) -> None:
    """Confirm a vanished future fixture over two ticks, then DM the cancellation."""
    _postpone_seen.pop(uid, None)
    if old_start <= now:
        # Already past — feed simply pruned it, not a real cancellation
        _missing_uid_ticks.pop(uid, None)
        return
    misses = _missing_uid_ticks.get(uid, 0) + 1
    _missing_uid_ticks[uid] = misses
    if misses < _CANCEL_CONFIRM_TICKS:
        logger.info(
            "notify_loop: uid=%s missing from feed (%d/%d) — "
            "waiting for confirmation before alerting",
            uid,
            misses,
            _CANCEL_CONFIRM_TICKS,
        )
        return
    _missing_uid_ticks.pop(uid, None)
    header = _t_i18n("match_cancelled")
    body = _t_i18n("match_cancelled_body").format(match=ko_match_title(old_summary))
    card = Card(ACCENT_SPURS, header, sections=[body], summary=f"{header} · {body}")
    notice_key = f"cancel:{uid}:{old_start.isoformat()}"
    result = await deliver_or_release(
        _ctx,
        category="notify",
        key=notice_key,
        uids=spurs_uids,
        builder=lambda card=card: card,
        label="match_cancelled",
        source="spurs",
        give_up_after_s=10 * 60,
    )
    if result.status == "released":
        if _rearm_notice(notice_key):
            _missing_uid_ticks[uid] = _CANCEL_CONFIRM_TICKS - 1
        return
    _notice_retries.pop(notice_key, None)
    if result.status == "sent":
        logger.info("match cancellation detected: uid=%s summary=%s", uid, old_summary)


class _Postponed(NamedTuple):
    uid: str
    key: str
    old_start: datetime
    new_start: datetime
    summary: str


def _confirm_postponed(
    uid: str, old_start: datetime, new_start: datetime, new_summary: str, now: datetime
) -> _Postponed | None:
    """Confirm a kickoff change over two ticks; return it once confirmed and still upcoming."""
    if new_start == old_start or (old_start <= now and uid not in _postpone_seen):
        _postpone_seen.pop(uid, None)
        return None
    seen_start, seen_n = _postpone_seen.get(uid, (None, 0))
    seen_n = seen_n + 1 if seen_start == new_start else 1
    _postpone_seen[uid] = (new_start, seen_n)
    if seen_n < _CANCEL_CONFIRM_TICKS:
        return None
    _postpone_seen.pop(uid, None)
    notice_key = f"postpone:{uid}:{old_start.isoformat()}:{new_start.isoformat()}"
    if new_start <= now:
        _notice_retries.pop(notice_key, None)
        return None
    return _Postponed(uid, notice_key, old_start, new_start, new_summary)


def _postponed_time(start: datetime) -> str:
    return start.strftime(f"%Y-%m-%d ({weekday_ko(start)}) %H:%M KST")


async def _send_postponed(items: list[_Postponed], spurs_uids: list) -> None:
    """DM every postponement confirmed in one tick as a single card."""
    claimed: list[_Postponed] = []
    try:
        for it in items:
            if mark_notification_sent("notify", it.key):
                claimed.append(it)
            else:
                _notice_retries.pop(it.key, None)
        claimed.sort(key=lambda it: it.new_start)
        if not claimed:
            return
        result = await _deliver_postponed(claimed, spurs_uids)
    except Exception:
        # Confirmed items already left _postpone_seen: without a rearm they would be lost.
        _rearm_postponed(items, claimed)
        raise
    if result.status == "released":
        _rearm_postponed(claimed, claimed)
        return
    for it in claimed:
        _notice_retries.pop(it.key, None)
        if result.status == "sent":
            logger.info(
                "match postponement detected: uid=%s old=%s new=%s",
                it.uid,
                it.old_start.isoformat(),
                it.new_start.isoformat(),
            )


def _rearm_postponed(items: list[_Postponed], claimed: list[_Postponed]) -> None:
    for it in claimed:
        alert_window_release("notify", it.key)
    for it in items:
        if _rearm_notice(it.key):
            _postpone_seen[it.uid] = (it.new_start, _CANCEL_CONFIRM_TICKS - 1)


async def _deliver_postponed(items: list[_Postponed], spurs_uids: list):
    header = _t_i18n("match_postponed")
    if len(items) == 1:
        it = items[0]
        body = _t_i18n("match_postponed_body").format(
            match=ko_match_title(it.summary), new_time=_postponed_time(it.new_start)
        )
        card = Card(ACCENT_SPURS, header, sections=[body], summary=f"{header} · {body}")
    else:
        lines = [
            _t_i18n("match_postponed_line").format(
                match=ko_match_title(it.summary), new_time=_postponed_time(it.new_start)
            )
            for it in items
        ]
        count = _t_i18n("match_postponed_count").format(n=len(lines))
        card = Card(
            ACCENT_SPURS, header, sections=["\n".join(lines)], summary=f"{header} · {count}"
        )
    return await deliver_or_release(
        _ctx,
        category="notify",
        key=None,
        claim=False,
        counter_key="postpone_batch:" + "|".join(sorted(it.key for it in items)),
        uids=spurs_uids,
        builder=lambda card=card: card,
        label="match_postponed",
        source="spurs",
        give_up_after_s=10 * 60,
    )


async def _detect_spurs_changes(
    now: datetime, spurs_ok: bool, current_map: dict[str, tuple[datetime, str]]
) -> None:
    """Diff the Spurs ICS against the last snapshot; DM confirmed cancellations/postponements."""
    global _ics_snapshot, _shrink_ticks, _shrink_uids
    if not spurs_ok:
        # No feed this tick: an empty map would read as every fixture cancelled.
        pass
    elif _ics_snapshot is None:
        _ics_snapshot = current_map
    elif _ics_snapshot and len(current_map) < _ICS_SHRINK_RATIO * len(_ics_snapshot):
        # Suspect fetch: keep the old snapshot so the next healthy response is
        # diffed against real history rather than against a truncated feed.
        if _shrink_uids != frozenset(current_map):
            _shrink_uids = frozenset(current_map)
            _shrink_ticks = 1
            # Logged once per new shrunken set, not once per tick.
            logger.warning(
                "notify_loop: ICS feed shrank from %d to %d events — skipping "
                "cancellation detection and snapshot update",
                len(_ics_snapshot),
                len(current_map),
            )
        else:
            _shrink_ticks += 1
        if _shrink_ticks >= _SHRINK_ACCEPT_TICKS:
            logger.warning(
                "notify_loop: ICS feed has held %d events for %d ticks — adopting "
                "it as the new baseline without cancellation alerts",
                len(current_map),
                _shrink_ticks,
            )
            _ics_snapshot = current_map
            _missing_uid_ticks.clear()
            _postpone_seen.clear()
            _notice_retries.clear()
            _shrink_ticks = 0
            _shrink_uids = None
    else:
        _shrink_ticks = 0
        _shrink_uids = None
        spurs_uids = get_subscribers_for_source("spurs")
        postponed: list[_Postponed] = []
        try:
            try:
                for uid, (old_start, old_summary) in _ics_snapshot.items():
                    if uid not in current_map:
                        await _notify_cancelled(uid, old_start, old_summary, now, spurs_uids)
                    else:
                        _missing_uid_ticks.pop(uid, None)
                        new_start, new_summary = current_map[uid]
                        item = _confirm_postponed(uid, old_start, new_start, new_summary, now)
                        if item is not None:
                            postponed.append(item)
            finally:
                # Confirmed items already left _postpone_seen: send them even if a cancellation raised.
                if postponed:
                    await _send_postponed(postponed, spurs_uids)
        finally:
            # Advance the snapshot even when a send raised, or the next tick
            # re-detects the same change and DMs it again. UIDs still awaiting
            # cancellation confirmation are carried over so there is still something to compare against.
            pending = {
                uid: entry
                for uid, entry in _ics_snapshot.items()
                if uid in _missing_uid_ticks or uid in _postpone_seen
            }
            _ics_snapshot = {**current_map, **pending}


@tasks.loop(seconds=300)
@loop_error_handler("notify_loop")
async def notify_loop():
    if _ctx is None:
        return
    now = datetime.now(KST)

    def within(target_time: datetime) -> bool:
        return within_window(now, target_time, minutes=10)

    # Each calendar is handled on its own, so one failing feed cannot skip the other.
    spurs_ics, f1_ics, kor_ics = await asyncio.gather(
        fetch_ics_bytes_cached(SPURS_ICS_URL),
        fetch_ics_bytes_cached(F1_ICS_URL),
        fetch_ics_bytes_cached(KOR_NT_ICS_URL),
        return_exceptions=True,
    )
    for name, res in (("Spurs", spurs_ics), ("F1", f1_ics), ("KOR", kor_ics)):
        if isinstance(res, BaseException):
            if not isinstance(res, Exception):
                raise res
            # Type name only: str(e) can carry the private subscription URL.
            logger.warning("notify_loop: %s ICS fetch failed: %s", name, type(res).__name__)
    if _ctx.update_presence and not any(not t.done() for t in _bg_tasks):
        _presence_task = asyncio.create_task(_ctx.update_presence())
        _bg_tasks.add(_presence_task)
        _presence_task.add_done_callback(_bg_tasks.discard)

    spurs_ok = not isinstance(spurs_ics, BaseException)
    spurs_events = parse_events(spurs_ics) if spurs_ok else []
    current_map: dict[str, tuple[datetime, str]] = {
        e["uid"]: (e["start_kst"], e["summary"]) for e in spurs_events
    }
    await _detect_spurs_changes(now, spurs_ok, current_map)

    spurs_next = find_next_event(spurs_events)
    f1_events = [
        e
        for e in (parse_events(f1_ics) if not isinstance(f1_ics, BaseException) else [])
        if not any(skip.lower() in e["summary"].lower() for skip in F1_SKIP_GPS)
    ]
    f1_next = find_next_event(f1_events)

    targets = []
    if spurs_next:
        targets.append(("spurs", "", spurs_next))
    if f1_next:
        targets.append(("f1", f1_next["summary"], f1_next))
    # Qualifying sits ~23 h before the race, so the race is rarely "next" at its own D-1 slot.
    f1_race_next = find_next_event([e for e in f1_events if f1_is_race(e["summary"])])
    if f1_race_next and (not f1_next or f1_race_next["uid"] != f1_next["uid"]):
        targets.append(("f1", f1_race_next["summary"], f1_race_next))
    # No postponement DMs for this calendar: TBD tournament dates would read as a kickoff change.
    kor_next = (
        find_next_event(parse_events(kor_ics)) if not isinstance(kor_ics, BaseException) else None
    )
    if kor_next and kor_next["start_kst"] - now <= _KOR_NOTIFY_AHEAD:
        targets.append(("kor_nt", "", kor_next))

    _NOTIFY_KEYS = {"d-1": "notify_d1", "m-30": "notify_m30", "m-10": "notify_m10"}

    for source, title_src, ev in targets:
        start = ev["start_kst"]
        start_iso = start.isoformat()
        uids = (
            get_kor_nt_subscribers() if source == "kor_nt" else get_subscribers_for_source(source)
        )

        async def _d1_suffix(start=start, source=source, summary=title_src):
            if source == "f1":
                return [_circuit_card_suffix(start, summary)]
            return []

        async def _m30_suffix(start=start, source=source):
            if source == "f1":
                return []
            return await asyncio.gather(
                _optional_section(_opponent_brief_suffix(start, source)),
                _optional_section(_h2h_suffix(start, source)),
                _optional_section(_odds_suffix(start, source)),
            )

        async def _no_suffix():
            return []

        # The lineup goes out once, from lineup_loop.
        slots = [
            ("d-1", start - timedelta(hours=24), _d1_suffix),
            ("m-30", start - timedelta(minutes=30), _m30_suffix),
            ("m-10", start - timedelta(minutes=10), _no_suffix),
        ]

        for kind, target, get_suffix in slots:
            if not within(target):
                continue
            k = make_key(source, ev["uid"], start_iso, kind)
            if not mark_notification_sent("notify", k):
                continue
            if not uids:
                continue

            sections = [s for s in await get_suffix() if s]
            label = _t_i18n(_NOTIFY_KEYS[kind])
            dm_title = f1_session_label(title_src) if source == "f1" else ""
            accent = {"spurs": ACCENT_SPURS, "kor_nt": ACCENT_KOR}.get(source, ACCENT_F1)
            card = notify_card(label, dm_title, ev, sections, accent)
            result = await deliver_or_release(
                _ctx,
                category="notify",
                key=k,
                uids=uids,
                builder=lambda card=card: card,
                label=kind,
                source=source,
                claim=False,
                give_up_after_s=8 * 60,
            )
            if result.status == "released":
                alert_window_release("notify", k)


@tasks.loop(seconds=300)
@loop_error_handler("lineup_loop")
async def lineup_loop():
    if _ctx is None:
        return
    from utils.failure_alert import record_failure, record_success

    try:
        pending = await asyncio.wait_for(_kor_lineup_check(), 40)
    except Exception as e:
        pending = None
        logger.warning("kor lineup check failed: %s %s", type(e).__name__, e)
        record_failure("KOR lineup check", after_s=30 * 60, detail=type(e).__name__)
    else:
        record_success("KOR lineup check")
    if pending:
        # Sent outside wait_for: a timeout must not cancel the fan-out or skip the key release.
        card, key = pending
        try:
            result = await deliver_or_release(
                _ctx,
                category="lineup",
                key=key,
                uids=get_kor_nt_subscribers(),
                builder=lambda: card,
                label="kor_lineup",
                source="kor_nt",
                give_up_after_s=10 * 60,
            )
            logger.info("kor lineup notification %s: %s", result.status, key)
        except Exception as e:
            logger.warning("kor lineup send failed: %s %s", type(e).__name__, e)
    spurs_ics = await fetch_ics_bytes_cached(SPURS_ICS_URL)
    spurs_next = find_lineup_window_match(parse_events(spurs_ics))

    if spurs_next:
        kickoff = spurs_next["start_kst"]
        state_key = f"spurs_lineup:{spurs_next['uid']}:{kickoff.isoformat()}"

        # Check already sent without committing — only commit after confirmed lineup
        if has_notification_key("lineup", state_key):
            return

        fpl_task = asyncio.create_task(fetch_fpl_availability())
        # Left running when unused (warms the cache); the callback keeps its error from going unretrieved.
        fpl_task.add_done_callback(lambda t: t.cancelled() or t.exception())
        data = await fetch_lineup_any(kickoff)

        if data:
            from utils.failure_alert import record_success

            record_success("Spurs lineup")
            try:
                fpl = await asyncio.wait_for(asyncio.shield(fpl_task), 5)
            except Exception as e:  # timeout or fetch error: lineup goes out without the section
                logger.warning("FPL availability skipped: %s", type(e).__name__)
                fpl = None
            try:
                absentees = absentees_section(fpl, data)
            except Exception as e:
                logger.warning("absentees section failed: %s %s", type(e).__name__, e)
                absentees = None
            spurs_uids = get_subscribers_for_source("spurs")
            _data = data
            result = await deliver_or_release(
                _ctx,
                category="lineup",
                key=state_key,
                uids=spurs_uids,
                builder=lambda: matchcentre_lineup_card(_data, absentees),
                label="lineup",
                source="spurs",
                give_up_after_s=10 * 60,
            )
            if result.status == "sent":
                logger.info(
                    "lineup notification sent: %s -> %d users",
                    spurs_next["summary"],
                    result.delivered,
                )
            elif result.status not in ("skipped", "duplicate"):
                logger.error(
                    "lineup notification send failed (%s): status=%s delivered=%d",
                    spurs_next["summary"],
                    result.status,
                    result.delivered,
                )
        elif datetime.now(KST) >= kickoff + timedelta(minutes=5):
            from utils.failure_alert import record_failure

            minutes_since = int((datetime.now(KST) - kickoff).total_seconds() // 60)
            detail = f"no confirmed XI {minutes_since}min after kickoff: {spurs_next['summary']}"
            record_failure("Spurs lineup", after_s=0, detail=detail[:120])


def _pulselive_settled(pl_result: dict | None, kickoff: datetime) -> bool:
    """True when Pulselive reports a finished match with real scores past its settle wait."""
    if not pl_result or not pl_result["is_finished"]:
        return False
    settled_after = (
        _RESULT_SETTLED_AFTER_ET if pl_result.get("went_to_et") else _RESULT_SETTLED_AFTER
    )
    return (
        datetime.now(KST) >= kickoff + settled_after
        and pl_result["home_score"] >= 0
        and pl_result["away_score"] >= 0
    )


def _fd_scorers(match_detail: dict) -> tuple[list[str], list[str]] | None:
    """football-data scorer entries as (home, away) lists; None when FD lists no goals."""
    goals = match_detail.get("goals") or []
    if not goals:
        return None
    home_id = (match_detail.get("homeTeam") or {}).get("id")
    home: list[str] = []
    away: list[str] = []
    for g in goals:
        scorer = ko_player_name((g.get("scorer") or {}).get("name", "?"))
        entry = f"{scorer} {g.get('minute', '?')}'"
        if g.get("type") == "OWN":
            entry += f" {_t_i18n('og_suffix')}"
        (home if (g.get("team") or {}).get("id") == home_id else away).append(entry)
    return home, away


async def _send_result(
    state_key: str, msg, summary: str, via: str, kickoff: datetime | None = None
) -> None:
    """Send a result DM whose key the caller claimed; release the key if nobody got it."""
    from utils.espn_match_stats import fetch_espn_match_stats, format_match_stats_sections
    from utils.failure_alert import record_success

    if kickoff is not None and isinstance(msg, Card):
        try:
            sections = format_match_stats_sections(
                await asyncio.wait_for(fetch_espn_match_stats(kickoff), 8)
            )
            if sections:
                # Keep the next-fixture section last.
                nxt = heading(_t_i18n("next_fixture"))
                last_is_next = msg.sections and msg.sections[-1].startswith(nxt)
                at = len(msg.sections) - bool(last_is_next)
                msg.sections[at:at] = sections
        except Exception as e:
            logger.warning("result stats skipped: %s", type(e).__name__)

    try:
        uids = get_subscribers_for_source("spurs")
    except Exception:
        alert_window_release("result", state_key)  # the caller claimed the key
        raise
    result = await deliver_or_release(
        _ctx,
        category="result",
        key=state_key,
        uids=uids,
        builder=lambda: msg,
        label="result",
        source="spurs",
        claim=False,
        give_up_after_s=10 * 60,
    )
    if result.status == "released":
        alert_window_release("result", state_key)
        return
    if result.status == "gave_up":
        logger.warning("result notification reached nobody after retries%s: %s", via, summary)
        return
    record_success("Spurs result")
    logger.info("result notification sent%s: %s", via, summary)
    await _ctx.update_presence()


async def _send_pulselive_result(
    pl_result: dict, kickoff: datetime, spurs_events: list, state_key: str, summary: str, via: str
) -> None:
    try:
        next_fixtures = find_next_n_events(spurs_events, 1)
        next_fx = next_fixtures[0] if next_fixtures else None
        msg = format_matchcentre_result_message(pl_result, "", next_fx)
    except Exception:
        alert_window_release("result", state_key)
        raise
    await _send_result(state_key, msg, summary, via, kickoff)


@tasks.loop(seconds=300)
@loop_error_handler("result_loop")
async def result_loop():
    if _ctx is None:
        return
    from utils.failure_alert import record_failure, record_success

    try:
        # Bounded: it runs before the Spurs result check in the same tick.
        await asyncio.wait_for(_kor_result_check(), 30)
    except Exception as e:
        logger.warning("kor result check failed: %s %s", type(e).__name__, e)
        record_failure("KOR result check", after_s=60 * 60, detail=type(e).__name__)
    else:
        record_success("KOR result check")
    await _report_missing_ko_names()
    spurs_ics = await fetch_ics_bytes_cached(SPURS_ICS_URL)
    spurs_events = parse_events(spurs_ics)
    recent_match = find_recent_spurs_match(spurs_events, hours=_RESULT_WINDOW_HOURS)

    if recent_match:
        kickoff = recent_match["start_kst"]
        state_key = f"spurs_result:{recent_match['uid']}:{kickoff.isoformat()}"

        # Check already sent without committing — only commit after FINISHED confirmed
        if has_notification_key("result", state_key):
            return

        try:
            fd_match = await find_fd_match_cached(kickoff)
        except Exception as e:
            logger.warning(
                "result football-data match fetch failed: %s %s",
                type(e).__name__,
                e,
            )
            fd_match = None

        if fd_match:
            match_id = fd_match["id"]
            is_home = fd_match.get("homeTeam", {}).get("id") == FOOTBALL_DATA_TEAM_ID

            from utils.failure_alert import record_failure, record_success

            claimed = False
            try:
                match_detail = await fetch_fd_match(match_id)
                status = match_detail.get("status", "")

                if status == "FINISHED" and mark_notification_sent("result", state_key):
                    claimed = True
                    standings_data = await fetch_standings_mini(match_detail, n=3, after_match=True)
                    mini_table, spurs_pos = standings_data if standings_data else ([], None)
                    next_fixtures = find_next_n_events(spurs_events, 1)
                    next_fx = next_fixtures[0] if next_fixtures else None

                    mc_result = None
                    try:
                        mc_result = await fetch_pulselive_result(kickoff)
                        if mc_result and not mc_result["is_finished"]:
                            # A stale in-play envelope would ship the wrong score and scorers.
                            mc_result = None
                        if mc_result and (
                            mc_result["home_score"] < 0 or mc_result["away_score"] < 0
                        ):
                            score = match_detail.get("score", {}).get("fullTime", {})
                            mc_result["home_score"] = score.get("home") or 0
                            mc_result["away_score"] = score.get("away") or 0
                    except Exception as e:
                        logger.warning(
                            "pulselive result fetch failed, fallback: %s %s",
                            type(e).__name__,
                            e,
                        )

                    if mc_result and mc_result.get("unnamed"):
                        # Pulselive cleared its lists over an unnamed goal row: expected, no page.
                        fd_scorers = _fd_scorers(match_detail)
                        if fd_scorers:
                            mc_result["home_scorers"], mc_result["away_scorers"] = fd_scorers
                    elif mc_result and (
                        len(mc_result["home_scorers"]) != mc_result["home_score"]
                        or len(mc_result["away_scorers"]) != mc_result["away_score"]
                    ):
                        detail = (
                            f"scorer rows {len(mc_result['home_scorers'])}-"
                            f"{len(mc_result['away_scorers'])} vs score "
                            f"{mc_result['home_score']}-{mc_result['away_score']}"
                        )
                        logger.warning("result scorers mismatch: %s", detail)
                        record_failure("Spurs result scorers", after_s=0, detail=detail)
                        fd_scorers = _fd_scorers(match_detail)
                        if fd_scorers:
                            mc_result["home_scorers"], mc_result["away_scorers"] = fd_scorers
                    elif mc_result:
                        record_success("Spurs result scorers")

                    standings_str_l = (
                        format_standings_mini(mini_table, spurs_pos) if mini_table else ""
                    )
                    if mc_result:
                        msg = format_matchcentre_result_message(mc_result, standings_str_l, next_fx)
                    else:
                        msg = format_result_message(
                            match_detail, is_home, standings_data, next_fixtures
                        )
                    claimed = False  # _send_result owns the release from here
                    await _send_result(state_key, msg, recent_match["summary"], "", kickoff)
                elif status != "FINISHED" and datetime.now(KST) >= kickoff + _RESULT_SETTLED_AFTER:
                    # FD can stay non-FINISHED past the result window (2026-10-25 Chelsea v
                    # Tottenham), so a settled Pulselive result is sent in its place.
                    try:
                        pl_result = await fetch_pulselive_result(kickoff)
                    except Exception as e:
                        logger.warning(
                            "pulselive result fallback fetch failed: %s %s", type(e).__name__, e
                        )
                        pl_result = None
                    if _pulselive_settled(pl_result, kickoff) and mark_notification_sent(
                        "result", state_key
                    ):
                        # _send_pulselive_result owns the release from here.
                        await _send_pulselive_result(
                            pl_result,
                            kickoff,
                            spurs_events,
                            state_key,
                            recent_match["summary"],
                            f" (pulselive fallback, FD status={status})",
                        )
                    elif (
                        status not in ("POSTPONED", "CANCELLED", "SUSPENDED", "AWARDED")
                        and datetime.now(KST) >= kickoff + _RESULT_GIVE_UP_AFTER
                    ):
                        # Neither source settled. after_s=0 plus the alerted set keeps it
                        # to one alert per missed match.
                        record_failure("Spurs result", after_s=0, detail=f"FD status={status}")
                record_success("Spurs result check")

            except Exception as e:
                if claimed:
                    alert_window_release("result", state_key)
                    logger.error("result build failed, key released: %s %s", type(e).__name__, e)
                else:
                    logger.warning("result status check failed: %s %s", type(e).__name__, e)
                    record_failure("Spurs result check", after_s=30 * 60, detail=type(e).__name__)
        else:
            # Friendlies and other matches absent from football-data.org are covered
            # by Pulselive only. Deliver a scorer-inclusive result from there.
            try:
                from utils.failure_alert import record_failure

                pl_result = await fetch_pulselive_result(kickoff)
                if _pulselive_settled(pl_result, kickoff) and mark_notification_sent(
                    "result", state_key
                ):
                    await _send_pulselive_result(
                        pl_result,
                        kickoff,
                        spurs_events,
                        state_key,
                        recent_match["summary"],
                        " (pulselive-only)",
                    )
                elif datetime.now(KST) >= kickoff + _RESULT_GIVE_UP_AFTER:
                    # This branch is the only result path for the match, so a
                    # silent miss would never reach the operator.
                    record_failure(
                        "Spurs result",
                        after_s=0,
                        detail=f"no settled result: {recent_match['summary']}"[:120],
                    )
            except Exception as e:
                logger.error("pulselive-only result check failed: %s %s", type(e).__name__, e)
