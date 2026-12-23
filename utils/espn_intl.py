import logging
import re
from datetime import date, datetime, timedelta, timezone

from utils.cache import TTLKeyCache
from utils.espn_kor import _BASE, _HEADERS
from utils.http_session import T_NORMAL, get_session

logger = logging.getLogger(__name__)

SETTLE = timedelta(hours=2, minutes=45)
WINDOW = timedelta(hours=72)

_SPURS_ESPN_ID = 367
_US_EASTERN_LAG = timedelta(hours=5)
_SENIOR_LEAGUES = {
    "2395": "nations league",
    "3947": "euro qualifying",
    "781": "euro",
    "3922": "friendly",
    "606": "world cup",
    "786": "world cup qualifying uefa",
    "787": "world cup qualifying conmebol",
    "790": "world cup qualifying caf",
    "788": "world cup qualifying concacaf",
    "789": "world cup qualifying afc",
    "3908": "africa cup of nations",
    "8315": "africa cup of nations qualifying",
    "780": "copa america",
    "4004": "gold cup",
    "19267": "concacaf nations league",
    "20219": "asian cup",
    "5662": "asian cup qualifying",
}
_LEAGUE_RE = re.compile(r"(?:^|~)l:(\d+)(?:~|$)")
_MINUTE_RE = re.compile(r"\d+")

_squad_cache = TTLKeyCache(default_ttl=24 * 3600)
_board_cache = TTLKeyCache(default_ttl=20 * 3600)


async def _get_json(url: str) -> dict:
    async with get_session().get(url, headers=_HEADERS, timeout=T_NORMAL) as r:
        r.raise_for_status()
        return await r.json(content_type=None)


async def fetch_spurs_squad() -> set[str] | None:
    cached = _squad_cache.get("squad")
    if cached is not None:
        return cached
    try:
        data = await _get_json(f"{_BASE}/eng.1/teams/{_SPURS_ESPN_ID}/roster")
        squad = {str(a["id"]) for a in data["athletes"]}
    except Exception as e:
        logger.warning("espn spurs squad failed: %s %s", type(e).__name__, e)
        return None
    if not squad:
        logger.warning("espn spurs squad is empty")
        return None
    _squad_cache.set("squad", squad)
    return squad


def _senior_match(event: dict) -> dict | None:
    try:
        league = _LEAGUE_RE.search(event["uid"])
        if league is None or league.group(1) not in _SENIOR_LEAGUES:
            return None
        kickoff = datetime.fromisoformat(event["date"].replace("Z", "+00:00"))
        if kickoff.tzinfo is None:
            kickoff = kickoff.replace(tzinfo=timezone.utc)
        return {"id": str(event["id"]), "kickoff": kickoff.astimezone(timezone.utc)}
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


async def fetch_senior_matches(day: date) -> list[dict] | None:
    key = day.strftime("%Y%m%d")
    cached = _board_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get_json(f"{_BASE}/all/scoreboard?dates={key}&limit=1000")
        matches = [m for m in map(_senior_match, data["events"]) if m is not None]
    except Exception as e:
        logger.warning("espn scoreboard %s failed: %s %s", key, type(e).__name__, e)
        return None
    _board_cache.set(key, matches)
    return matches


def espn_days(now: datetime) -> list[date]:
    now = now.astimezone(timezone.utc)
    first = (now - WINDOW - _US_EASTERN_LAG).date()
    last = (now - _US_EASTERN_LAG).date()
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def _minute(play: dict, full_time: int) -> int:
    match = _MINUTE_RE.match(play["clock"]["displayValue"])
    if match is None:
        raise ValueError(f"bad clock {play['clock']['displayValue']!r}")
    return min(int(match.group()), full_time)


def _player_row(row: dict, full_time: int) -> dict | None:
    if not row.get("starter") and not row.get("subbedIn"):
        return None
    plays = row.get("plays") or []
    subs = [p for p in plays if p.get("substitution")]
    start = 0
    if not row.get("starter"):
        start = _minute(subs.pop(0), full_time)
    reds = [p for p in plays if p.get("redCard")]
    if row.get("subbedOut"):
        end = _minute(subs[0], full_time)
    elif reds:
        end = _minute(reds[0], full_time)
    else:
        end = full_time
    stats = {s.get("name"): s.get("value") for s in row.get("stats") or []}
    return {
        "name": str(row["athlete"]["displayName"]),
        "minutes": max(1, end - start),
        "goals": int(stats.get("totalGoals") or 0),
        "assists": int(stats.get("goalAssists") or 0),
    }


def parse_spurs_players(summary: dict, squad: set[str]) -> dict | None:
    """None only for an unfinished match; a malformed payload raises so the loop counts a failure."""
    header = summary["header"]
    comp = header["competitions"][0]
    if not comp["status"]["type"]["completed"]:
        return None
    sides = {c["homeAway"]: c for c in comp["competitors"]}
    out = {
        "home": str(sides["home"]["team"]["displayName"]),
        "away": str(sides["away"]["team"]["displayName"]),
        "home_score": int(sides["home"]["score"]),
        "away_score": int(sides["away"]["score"]),
        "league": str((header.get("league") or {}).get("name") or ""),
    }
    periods = {(e.get("period") or {}).get("number") for e in summary.get("keyEvents") or []}
    rosters = [r["roster"] for r in summary.get("rosters") or [] if r.get("roster")]
    full_time = 120 if periods & {3, 4} else 90
    players = []
    bad_rows = 0
    for row in (row for roster in rosters for row in roster):
        try:
            if str(row["athlete"]["id"]) not in squad:
                continue
            player = _player_row(row, full_time)
        except (KeyError, TypeError, IndexError, ValueError, AttributeError) as e:
            logger.warning("espn player row skipped: %s %s", type(e).__name__, e)
            bad_rows += 1
            continue
        if player is not None:
            players.append(player)
    return {**out, "both_rosters": len(rosters) >= 2, "bad_rows": bad_rows, "players": players}
