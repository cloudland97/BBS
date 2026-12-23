"""Pulselive live match events (goals, cards, subs) behind live_score_loop.
API: .../api/v1/matches/{matchId}/events; matchId and names come from utils/pulselive_lineup."""

import logging
from datetime import datetime

from utils.fotmob import ko_player_name
from utils.http_session import get_session
from utils.pulselive_lineup import (
    _BASE,
    _TOTTENHAM,
    _get_json,
    _resolve_match_id,
    fetch_pulselive_player_names,
)

logger = logging.getLogger(__name__)

# FirstHalf, SecondHalf, ExtraFirstHalf and ShootOut are measured (200 matches,
# 2026-09-19); the rest follow the same naming. Unknown periods sort last.
_PERIOD_ORDER = [
    "FirstHalf",
    "HalfTime",
    "SecondHalf",
    "FullTime",
    "ExtraFirstHalf",
    "ExtraHalfTime",
    "ExtraSecondHalf",
    "ShootOut",
]

# The feed does not publish shootout kicks as goals (measured 2026-09-20 on
# 2649029 and 2649034: the only ShootOut rows were cards). The skip stays as a
# cheap guard, because one DM per kick would carry the level 90min score.
_SHOOTOUT_PERIOD = "ShootOut"


def _period_rank(period: str) -> int:
    try:
        return _PERIOD_ORDER.index(period)
    except ValueError:
        return len(_PERIOD_ORDER)


def _minute_rank(minute: str) -> int:
    """Leading digits of the feed's "time" string, e.g. "45+2" -> 45; unparseable -> 0."""
    digits = ""
    for ch in minute or "":
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else 0


def _side_for(team_name: str) -> str:
    return "tot" if team_name == _TOTTENHAM else "opp"


def _event_key(kind: str, side: str, row: dict, player_id) -> str:
    # Identity is the feed's timestamp, not the display minute: two goals by one
    # player inside the same minute would collide into a single alert.
    stamp = row.get("timestamp") or row.get("time", "")
    return f"{kind}:{side}:{stamp}:{player_id or ''}"


def _event_slot(kind: str, side: str, row: dict) -> str:
    """Timestamp-free identity, as the feed revises timestamps and player ids mid-match."""
    return f"{kind}:{side}:{row.get('period', '')}:{row.get('time', '')}"


def _player_name(names: dict[str, str], player_id) -> str:
    name = names.get(str(player_id), "") if player_id else ""
    return ko_player_name(name) if name else name


def _normalize_goal(row: dict, side: str, names: dict[str, str]) -> dict:
    player_id = row.get("playerId")
    assist_id = row.get("assistPlayerId")
    minute = row.get("time", "")
    return {
        "key": _event_key("goal", side, row, player_id),
        "slot": _event_slot("goal", side, row),
        "pid": str(player_id) if player_id else "",
        "kind": "goal",
        "side": side,
        "minute": minute,
        "period": row.get("period", ""),
        "player": _player_name(names, player_id),
        "assist": _player_name(names, assist_id),
        "detail": row.get("goalType", ""),
    }


def _normalize_card(row: dict, side: str, names: dict[str, str]) -> dict:
    player_id = row.get("playerId")
    minute = row.get("time", "")
    return {
        "key": _event_key("card", side, row, player_id),
        # The card type keeps a yellow and a second yellow in one minute apart.
        "slot": f"{_event_slot('card', side, row)}:{row.get('type', '')}",
        "pid": str(player_id) if player_id else "",
        "kind": "card",
        "side": side,
        "minute": minute,
        "period": row.get("period", ""),
        "player": _player_name(names, player_id),
        "assist": "",
        "detail": row.get("type", ""),
    }


def _normalize_sub(row: dict, side: str, names: dict[str, str]) -> dict:
    on_id = row.get("playerOnId")
    off_id = row.get("playerOffId")
    minute = row.get("time", "")
    return {
        "key": _event_key("sub", side, row, on_id),
        "slot": _event_slot("sub", side, row),
        "pid": str(on_id) if on_id else "",
        "kind": "sub",
        "side": side,
        "minute": minute,
        "period": row.get("period", ""),
        "player": _player_name(names, on_id),
        "assist": "",
        "detail": _player_name(names, off_id),
    }


async def fetch_pulselive_events(kickoff_kst: datetime) -> list[dict] | None:
    """Normalized goal/card/sub events for kickoff_kst's live match, ordered by
    (period, minute). None on any network/parse failure; [] when there are no events yet.
    """
    try:
        session = get_session()
        match_id = await _resolve_match_id(session, kickoff_kst)
        if not match_id:
            return None

        events_data = await _get_json(session, f"{_BASE}/v1/matches/{match_id}/events")
        if events_data is None:
            return None

        names = await fetch_pulselive_player_names(kickoff_kst)

        rows = []
        names_seen = []
        for side_key in ("homeTeam", "awayTeam"):
            team = events_data.get(side_key) or {}
            team_name = team.get("name", "")
            names_seen.append(team_name)
            side = _side_for(team_name)
            for row in team.get("goals") or []:
                if row.get("period") == _SHOOTOUT_PERIOD:
                    continue
                rows.append((row.get("period", ""), row, _normalize_goal(row, side, names)))
            for row in team.get("cards") or []:
                card = {**_normalize_card(row, side, names), "team": team_name}
                rows.append((row.get("period", ""), row, card))
            for row in team.get("subs") or []:
                sub = {**_normalize_sub(row, side, names), "team": team_name}
                rows.append((row.get("period", ""), row, sub))

        if any(names_seen) and _TOTTENHAM not in names_seen:
            # Named nodes that are both somebody else mean the feed renamed the
            # club, and every Spurs event would be filed under the opponent.
            # Unnamed nodes are the pre-kickoff stub, which is not an error.
            logger.warning("pulselive events: neither team node is %s (%s)", _TOTTENHAM, names_seen)
            return None

        rows.sort(key=lambda r: (_period_rank(r[0]), _minute_rank(r[1].get("time", ""))))
        return [r[2] for r in rows]
    except Exception as e:
        logger.warning("pulselive events fetch failed: %s %s", type(e).__name__, e)
        return None
