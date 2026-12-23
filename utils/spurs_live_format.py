"""Pure Spurs live-event helpers: feed dedupe, score line and DM cards (no DB, network or state)."""

import logging
from collections import Counter
from datetime import timedelta

from utils.cards import ACCENT_SPURS, Card
from utils.fotmob import ko_team_name
from utils.i18n import t as _t_i18n
from utils.ics import ko_match_title
from utils.pulselive_lineup import _TOTTENHAM, envelope_score

logger = logging.getLogger(__name__)

# An unnamed event is sent as-is after this many held ticks (60 s each).
_LIVE_HOLD_TICKS = 2

# Pulselive reports `FullTime` both at the 90min whistle and after extra time
# (measured 2026-09-20 on 2644534, 2649029, 2649034), so `resultType` is what
# proves a tie is decided. These waits sit on top of it: stoppage time routinely
# pushes a regulation match to kickoff+2h05, and extra time to about +2h50.
_RESULT_SETTLED_AFTER = timedelta(hours=2, minutes=20)
_RESULT_SETTLED_AFTER_ET = timedelta(hours=3, minutes=5)


def _unique_by_key(events: list[dict]) -> list[dict]:
    """Feed rows deduplicated by key, first occurrence wins, feed order kept."""
    unique: dict[str, dict] = {}
    for e in events:
        unique.setdefault(e["key"], e)
    return list(unique.values())


def _new_live_events(rows: list[dict], keys: set[str], slots: dict[str, list[str]]) -> list[dict]:
    """Rows not yet alerted; per slot, DMs sent equal the most distinct rows ever shown."""
    # A pid row matching an unmatched "" is that unnamed send's revision, so the
    # "" in *slots* is replaced by its pid.
    by_slot: dict[str, list[dict]] = {}
    for e in rows:
        by_slot.setdefault(e["slot"], []).append(e)
    new_keys: set[str] = set()
    for slot, slot_rows in by_slot.items():
        alerted = slots.get(slot, [])
        remaining = Counter(alerted)
        # Rows already sent claim their own credit first, so a newcomer listed
        # before them cannot take it.
        fresh = []
        for e in slot_rows:
            if e["key"] not in keys:
                fresh.append(e)
                continue
            own = next((p for p in (e["pid"], "") if remaining[p] > 0), None)
            if own is None:
                own = next((p for p, n in remaining.items() if n > 0), None)
            if own is not None:
                remaining[own] -= 1
        slot_rows = fresh
        for e in slot_rows:
            pid = e["pid"]
            if not pid:
                continue
            if remaining[pid] > 0:
                remaining[pid] -= 1
            elif remaining[""] > 0:
                remaining[""] -= 1
                alerted[alerted.index("")] = pid
            elif e["key"] not in keys:
                new_keys.add(e["key"])
        for e in slot_rows:
            if e["pid"]:
                continue
            left = next((p for p, n in remaining.items() if n > 0), None)
            if left is not None:
                remaining[left] -= 1
            elif e["key"] not in keys:
                new_keys.add(e["key"])
    return [e for e in rows if e["key"] in new_keys]


def _missing_goals(rows: list[dict], slots: dict[str, list[str]]) -> list[tuple[str, str]]:
    """Alerted goals (slot, pid) with no feed row left in their slot to account for them."""
    missing = []
    for slot, alerted in slots.items():
        if not slot.startswith("goal:"):
            continue
        feed = Counter(e["pid"] for e in rows if e["slot"] == slot)
        unmatched = []
        for pid in alerted:
            if feed[pid] > 0:
                feed[pid] -= 1
            else:
                unmatched.append(pid)
        for pid in unmatched:
            # An unnamed send is matched by any row; a named one by an unnamed row.
            other = next((p for p, n in feed.items() if n > 0 and (not pid or not p)), None)
            if other is None:
                missing.append((slot, pid))
            else:
                feed[other] -= 1
    return missing


def _score_line(
    envelope: dict | None, live_event: dict, feed_goals: dict[str, int] | None = None
) -> tuple[str, dict[str, int] | None]:
    """Score line and per-side score ("tot"/"opp") or None; floored at *feed_goals* (envelope lags)."""
    if not envelope:
        # The event itself is the alert, so name the fixture from the ICS
        # summary rather than shipping a line with no teams and no score.
        logger.warning("live_score_loop: envelope unavailable, naming the fixture from ICS")
        return ko_match_title(live_event["summary"]), None
    home_team = envelope.get("homeTeam") or {}
    away_team = envelope.get("awayTeam") or {}
    hs = envelope_score(home_team)
    as_ = envelope_score(away_team)
    if hs < 0 or as_ < 0:
        score_str, scores = "? - ?", None
    else:
        tot_home = home_team.get("name", "") == _TOTTENHAM
        if feed_goals:
            home_side, away_side = ("tot", "opp") if tot_home else ("opp", "tot")
            hs = max(hs, feed_goals.get(home_side, 0))
            as_ = max(as_, feed_goals.get(away_side, 0))
        score_str = f"{hs} - {as_}"
        scores = {"tot": hs, "opp": as_} if tot_home else {"tot": as_, "opp": hs}
    home_name = ko_team_name(home_team.get("name", ""))
    away_name = ko_team_name(away_team.get("name", ""))
    return f"{home_name} {score_str} {away_name}", scores


def _goal_header(side: str, detail: str) -> str:
    # goalType is Goal, Penalty or Own (measured over 200 matches, 2026-09-19).
    # An Own row sits under the team it benefits and names the opposing scorer.
    is_tot = side == "tot"
    detail_lower = (detail or "").lower()
    if detail_lower == "own":
        return _t_i18n("own_goal") if is_tot else _t_i18n("own_goal_against")
    if detail_lower == "penalty":
        return _t_i18n("penalty") if is_tot else _t_i18n("concede_penalty")
    return _t_i18n("goal") if is_tot else _t_i18n("concede")


def _player_minute_line(player: str, minute: str) -> str:
    return f"{player} {minute}'" if player else f"{minute}'"


def _live_card(header: str, body: list[str], tail: str, accent: int = ACCENT_SPURS) -> Card:
    """Live event DM card; the push preview is the title followed by *tail*."""
    title = header.replace("**", "")
    sections = ["\n".join(body)] if body else []
    return Card(accent, title, sections=sections, summary=f"{title} {tail}".strip())


def _live_line(header: str, tail: str) -> str:
    """One-line live event DM, plain text so the push preview shows all of it."""
    return f"{header.replace('**', '')} {tail}".strip()


def _format_live_event(
    event: dict, score_line: str, own_label: str = "", accent: int = ACCENT_SPURS
) -> tuple[str, str]:
    # Only a goal carries the score line: it is the event that changed it.
    player = event["player"]
    minute = event["minute"]
    team = (
        (own_label or _t_i18n("src_spurs"))
        if event["side"] == "tot"
        else ko_team_name(event.get("team", ""))
    )

    if event["kind"] == "goal":
        who = _player_minute_line(player, minute)
        tail = f"{score_line} · {who}" if score_line else f"· {who}"
        if event["assist"]:
            tail += f" · {_t_i18n('assist')}: {event['assist']}"
        header = _goal_header(event["side"], event["detail"])
        return _live_line(header, tail), "goal_alert"

    if event["kind"] == "card":
        # card type is Yellow, StraightRed or SecondYellow (measured over 200
        # matches, 2026-09-19). A plain "Red" never occurs.
        card_type = (event["detail"] or "").lower()
        is_red = card_type in ("straightred", "secondyellow")
        if card_type == "secondyellow":
            header = _t_i18n("second_yellow")
        else:
            header = _t_i18n("red_card") if is_red else _t_i18n("yellow_card")
        who = _player_minute_line(player, minute)
        head = f"{header} · {team}" if team else header
        return _live_line(head, f"· {who}"), "red_card" if is_red else "yellow_card"

    return _format_sub_group([event], own_label, accent)


def _format_sub_group(
    subs: list[dict], own_label: str = "", accent: int = ACCENT_SPURS
) -> tuple[str, str]:
    """One DM line for substitutions of one side at one minute."""
    first = subs[0]
    team = (
        (own_label or _t_i18n("src_spurs"))
        if first["side"] == "tot"
        else ko_team_name(first.get("team", ""))
    )
    head = f"{_t_i18n('sub_alert')} · {team}" if team else _t_i18n("sub_alert")
    head = f"{head} {first['minute']}'"
    lines = []
    for e in subs:
        moves = [f"↑ {e['player']}"] if e["player"] else []
        if e["detail"]:
            moves.append(f"↓ {e['detail']}")
        if moves:
            lines.append("  ".join(moves))
    tail = f"· {' / '.join(lines)}" if lines else ""
    return _live_line(head, tail), "sub_alert"


def _sub_group_key(e: dict) -> tuple:
    return (e["side"], e["minute"])


def _group_tick_events(events: list[dict]) -> list[list[dict]]:
    """One group per DM, in feed order: same-side same-minute subs share a group."""
    groups: list[list[dict]] = []
    subs: dict[tuple, list[dict]] = {}
    for e in events:
        if e["kind"] != "sub":
            groups.append([e])
        elif _sub_group_key(e) in subs:
            subs[_sub_group_key(e)].append(e)
        else:
            subs[_sub_group_key(e)] = [e]
            groups.append(subs[_sub_group_key(e)])
    return groups


def _format_goal_cancelled(score_line: str) -> tuple[Card, str]:
    note = _t_i18n("goal_cancelled_note")
    return _live_card(_t_i18n("goal_cancelled"), [f"**{score_line}**", note], score_line), (
        "goal_cancelled"
    )
