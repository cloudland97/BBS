from collections import Counter
from datetime import timedelta

from utils.pulselive_events import _minute_rank
from utils.pulselive_lineup import envelope_score

_LIVE_HOLD_TICKS = 2
_LIVE_OVER_GRACE_TICKS = 5

# What the envelope says at the 90min whistle of a tie going to extra time is unconfirmed:
# only finished matches were measured (2026-09-20). Hence these waits on top of `resultType`:
# regulation runs to about kickoff+2h05, extra time to about +2h50.
_RESULT_SETTLED_AFTER = timedelta(hours=2, minutes=20)
_RESULT_SETTLED_AFTER_ET = timedelta(hours=3, minutes=5)


def match_over(envelope: dict) -> bool:
    if envelope.get("period") != "FullTime":
        return False
    result = envelope.get("resultType")
    # In a cup NormalResult might also mark the 90min whistle, and stopping there loses extra time.
    if result == "NormalResult":
        return envelope.get("competition") == "Premier League"
    return result in ("AfterExtraTime", "PenaltyShootout")


def is_scoreless(envelope: dict | None) -> bool:
    teams = [(envelope or {}).get(side) or {} for side in ("homeTeam", "awayTeam")]
    return all(envelope_score(team) == 0 for team in teams)


def _unique_by_key(events: list[dict]) -> list[dict]:
    unique: dict[str, dict] = {}
    for e in events:
        unique.setdefault(e["key"], e)
    return list(unique.values())


def _new_live_events(rows: list[dict], keys: set[str], slots: dict[str, list[str]]) -> list[dict]:
    # A pid row matching an unmatched "" is that unnamed send's revision, so the
    # "" in *slots* is replaced by its pid.
    by_slot: dict[str, list[dict]] = {}
    for e in rows:
        by_slot.setdefault(e["slot"], []).append(e)
    new_keys: set[str] = set()
    uncredited: list[dict] = []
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
            else:
                uncredited.append(e)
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
    # A sent row is back without its credit. If an unsent row took it, that one was a new event
    # after all; otherwise the goal was corrected away and is news again.
    for e in uncredited:
        taker = _credit_taker(e, rows, keys, slots)
        if taker is not None:
            slots[taker["slot"]].remove(taker["pid"])
            slots.setdefault(e["slot"], []).append(e["pid"])
            new_keys.add(taker["key"])
        elif e["kind"] == "goal" and e["pid"]:
            new_keys.add(e["key"])
    out = []
    seen: set[tuple] = set()
    for e in rows:
        if e["key"] not in new_keys:
            continue
        if e["pid"]:
            identity = _identity(e["slot"], e["pid"])
            if identity in seen or _is_revision(e, rows, keys, slots):
                continue
            if e["kind"] != "goal":
                seen.add(identity)
        out.append(e)
    return out


def _identity(slot: str, pid: str) -> tuple:
    parts = slot.split(":")
    return parts[0], parts[1], ":".join(parts[4:]), pid


# How far the feed may move an event's minute and still count as the same event.
_RETIME_MINUTES = 5


def _is_near(slot: str, other: str) -> bool:
    (period, minute), (other_period, other_minute) = slot.split(":")[2:4], other.split(":")[2:4]
    return (
        slot != other
        and _identity(slot, "") == _identity(other, "")
        and period == other_period
        and abs(_minute_rank(minute) - _minute_rank(other_minute)) <= _RETIME_MINUTES
    )


def _credit_taker(
    e: dict, rows: list[dict], keys: set[str], slots: dict[str, list[str]]
) -> dict | None:
    if e["pid"] and e["kind"] != "goal":
        return None
    for r in rows:
        if r["key"] in keys or not r["pid"] or e["pid"] not in ("", r["pid"]):
            continue
        if _is_near(r["slot"], e["slot"]) and r["pid"] in slots.get(r["slot"], []):
            return r
    return None


def _is_revision(e: dict, rows: list[dict], keys: set[str], slots: dict[str, list[str]]) -> bool:
    """The feed re-times rows it already published, which changes both key and slot.

    A player comes on once and gets each card type once, so those match on identity alone. A goal,
    or a row sent unnamed, also needs its sent row gone from the feed; the credit then moves."""
    pid = e["pid"]
    identity = _identity(e["slot"], pid)
    if e["kind"] != "goal" and any(
        pid in pids and _identity(s, pid) == identity for s, pids in slots.items()
    ):
        return True
    same_stamp = e["key"] in keys
    for credit in (pid, ""):
        for slot, pids in slots.items():
            if credit not in pids or not (
                _is_near(slot, e["slot"])
                or (same_stamp and slot != e["slot"] and _identity(slot, pid) == identity)
            ):
                continue
            if pids.count(credit) > sum(r["slot"] == slot and r["pid"] == credit for r in rows):
                pids.remove(credit)
                slots.setdefault(e["slot"], []).append(pid)
                return True
    return False


def _missing_goals(rows: list[dict], slots: dict[str, list[str]]) -> list[tuple[str, str]]:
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
            other = next((p for p, n in feed.items() if n > 0 and (not pid or not p)), None)
            if other is None:
                missing.append((slot, pid))
            else:
                feed[other] -= 1
    return missing


def _sub_group_key(e: dict) -> tuple:
    return (e["side"], e["minute"])


def _group_tick_events(events: list[dict]) -> list[list[dict]]:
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
