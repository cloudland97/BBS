"""Pulselive (Tottenham's own site feed): lineups, match envelope and results.
API: /v2/matches (by kickoff window), /v2/matches/{id} (envelope), /v3/matches/{id}/lineups."""

import logging
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp

from utils.cache import _MISSING, TTLKeyCache
from utils.http_session import get_session
from utils.i18n import t as _t

logger = logging.getLogger(__name__)

_BASE = "https://sdp-thfc-prod.platform-eu-prod.pulselive.com/api"
_TOTTENHAM = "Tottenham Hotspur"
_LONDON = ZoneInfo("Europe/London")
_WINDOW = timedelta(minutes=10)
_MAX_PAGES = 3

# kickoff_iso -> matchId (or None). Hit TTL 4h, miss TTL 2min.
_matchid_cache = TTLKeyCache(default_ttl=120)
_MATCHID_TTL_HIT = 14400  # 4h
_MATCHID_TTL_MISS = 120  # 2min

# matchId -> lineup result dict (or None). TTL 5min.
_lineup_cache = TTLKeyCache(default_ttl=300)

# matchId -> playerId/name map. Squads do not change mid-match, so 4h.
_names_cache = TTLKeyCache(default_ttl=14400)

# "Score not known": every reader tests `score < 0` rather than for None.
_SCORE_UNKNOWN = -1


async def _get_json(session: aiohttp.ClientSession, url: str) -> dict | None:
    try:
        async with session.get(url) as r:
            if r.status != 200:
                logger.warning("pulselive fetch failed (%s): status=%d", url, r.status)
                return None
            return await r.json()
    except Exception as e:
        logger.warning("pulselive fetch failed (%s): %s %s", url, type(e).__name__, e)
        return None


async def _find_match_id(session: aiohttp.ClientSession, kickoff_kst: datetime) -> int | None:
    """Spurs matchId for the ±10min kickoff window, following pagination._next up to 3 pages."""
    kickoff_london = kickoff_kst.astimezone(_LONDON)
    frm = quote((kickoff_london - _WINDOW).strftime("%Y-%m-%d %H:%M:%S"))
    to = quote((kickoff_london + _WINDOW).strftime("%Y-%m-%d %H:%M:%S"))
    url = f"{_BASE}/v2/matches/?kickoff%3E{frm}&kickoff%3C{to}"

    for _ in range(_MAX_PAGES):
        data = await _get_json(session, url)
        if not data:
            return None
        for row in data.get("data") or []:
            home = (row.get("homeTeam") or {}).get("name", "")
            away = (row.get("awayTeam") or {}).get("name", "")
            if home == _TOTTENHAM or away == _TOTTENHAM:
                return int(row["matchId"])
        next_token = (data.get("pagination") or {}).get("_next")
        if not next_token:
            return None
        url = f"{_BASE}/v2/matches/?kickoff%3E{frm}&kickoff%3C{to}&_next={next_token}"
    return None


async def _fetch_lineups(session: aiohttp.ClientSession, match_id: int) -> dict | None:
    return await _get_json(session, f"{_BASE}/v3/matches/{match_id}/lineups")


async def _fetch_envelope(session: aiohttp.ClientSession, match_id: int) -> dict | None:
    return await _get_json(session, f"{_BASE}/v2/matches/{match_id}")


def _map_player(p: dict) -> dict:
    known = p.get("knownName") or ""
    name = known if known.strip() else f"{p.get('firstName', '')} {p.get('lastName', '')}".strip()
    return {
        "id": p.get("id"),
        "number": str(p.get("shirtNum") or ""),
        "name": name,
        "position": p.get("position", ""),
        "is_captain": bool(p.get("isCaptain")),
        "subbed_off": False,
        "subbed_on": False,
        "injured": False,
        "goals": 0,
        "yellow": 0,
        "red": 0,
    }


def _flatten_ids(rows: list) -> list:
    ids = []
    for row in rows or []:
        if isinstance(row, list):
            ids.extend(row)
        else:
            ids.append(row)
    return ids


def _sort_by_ids(entries: list[dict], id_order: list) -> list[dict]:
    """Sort by position in id_order; entries whose id is absent sort last, in payload order."""
    index = {pid: i for i, pid in enumerate(id_order)}
    return sorted(entries, key=lambda p: index.get(p.get("id"), len(id_order)))


def _split_players(
    players: list[dict], lineup_ids: list, subs_ids: list
) -> tuple[list[dict], list[dict]]:
    starters = [p for p in players if p.get("position") != "Substitute"]
    bench = [p for p in players if p.get("position") == "Substitute"]
    starters = _sort_by_ids(starters, lineup_ids)
    bench = _sort_by_ids(bench, subs_ids)
    return [_map_player(p) for p in starters], [_map_player(p) for p in bench]


def _build_result(match_id: int, envelope: dict, lineups: dict) -> dict | None:
    home_team = lineups.get("home_team") or {}
    away_team = lineups.get("away_team") or {}
    home_formation = home_team.get("formation") or {}
    away_formation = away_team.get("formation") or {}

    home_xi, home_bench = _split_players(
        home_team.get("players") or [],
        _flatten_ids(home_formation.get("lineup")),
        home_formation.get("subs") or [],
    )
    away_xi, away_bench = _split_players(
        away_team.get("players") or [],
        _flatten_ids(away_formation.get("lineup")),
        away_formation.get("subs") or [],
    )
    if len(home_xi) != 11 or len(away_xi) != 11:
        return None

    return {
        "game_id": match_id,
        "competition": envelope.get("competition", ""),
        "round": str(envelope.get("matchWeek") or ""),
        "home_team": (envelope.get("homeTeam") or {}).get("name", ""),
        "away_team": (envelope.get("awayTeam") or {}).get("name", ""),
        "home_formation": home_formation.get("formation", ""),
        "away_formation": away_formation.get("formation", ""),
        "home_xi": home_xi,
        "away_xi": away_xi,
        "home_bench": home_bench,
        "away_bench": away_bench,
        "state": envelope.get("period", ""),
        "status": envelope.get("period", ""),
    }


async def _resolve_match_id(session: aiohttp.ClientSession, kickoff_kst: datetime) -> int | None:
    """MatchId lookup shared by every Pulselive caller, same 4h-hit/2min-miss cache."""
    cache_key = kickoff_kst.isoformat()
    match_id = _matchid_cache.get(cache_key, default=_MISSING)
    if match_id is _MISSING:
        match_id = await _find_match_id(session, kickoff_kst)
        ttl = _MATCHID_TTL_HIT if match_id else _MATCHID_TTL_MISS
        _matchid_cache.set(cache_key, match_id, ttl=ttl)
        if not match_id:
            logger.warning("pulselive matchId not found for kickoff %s", cache_key)
    return match_id


async def fetch_pulselive_envelope(kickoff_kst: datetime) -> dict | None:
    """Raw /v2 match envelope (score, team names, period) for kickoff_kst's match.
    None on matchId lookup or fetch failure.
    """
    try:
        session = get_session()
        match_id = await _resolve_match_id(session, kickoff_kst)
        if not match_id:
            return None
        return await _fetch_envelope(session, match_id)
    except Exception as e:
        logger.warning("pulselive envelope fetch failed: %s %s", type(e).__name__, e)
        return None


async def fetch_pulselive_lineup(kickoff_kst: datetime) -> dict | None:
    """Pulselive (official club feed) fallback lineup for kickoff_kst. Same dict shape as
    fetch_matchcentre_formation. Returns None unless the XI has exactly 11 starters per side.
    """
    result = None

    try:
        session = get_session()
        match_id = await _resolve_match_id(session, kickoff_kst)

        if not match_id:
            return None

        cached_lineup = _lineup_cache.get(str(match_id), default=_MISSING)
        if cached_lineup is not _MISSING:
            return cached_lineup

        lineups = await _fetch_lineups(session, match_id)
        envelope = await _fetch_envelope(session, match_id)
        if not (lineups and envelope):
            # A fetch failure is not "no lineup published": caching None here
            # would blank the live alerts' name map for the next 5 minutes.
            return None
        result = _build_result(match_id, envelope, lineups)
        _lineup_cache.set(str(match_id), result)
    except Exception as e:
        logger.warning("pulselive lineup fetch failed: %s %s", type(e).__name__, e)
        return None

    if result:
        logger.info(
            "pulselive lineup collected: matchId=%s %s vs %s",
            result["game_id"],
            result["home_team"],
            result["away_team"],
        )
    return result


async def fetch_pulselive_player_names(kickoff_kst: datetime) -> dict[str, str]:
    """playerId -> display name for both squads. Empty dict when unavailable.
    Ungated on purpose: the 11-per-side rule guards lineup announcements, and a
    short team sheet still has to resolve the names of whoever scores."""
    try:
        session = get_session()
        match_id = await _resolve_match_id(session, kickoff_kst)
        if not match_id:
            return {}

        cached = _names_cache.get(str(match_id), default=_MISSING)
        if cached is not _MISSING:
            return cached

        lineups = await _fetch_lineups(session, match_id)
        if not lineups:
            return {}

        names = {}
        for side in ("home_team", "away_team"):
            for player in (lineups.get(side) or {}).get("players") or []:
                player_id = player.get("id")
                if player_id is not None:
                    names[str(player_id)] = _map_player(player)["name"]
        _names_cache.set(str(match_id), names)
        return names
    except Exception as e:
        logger.warning("pulselive player names fetch failed: %s %s", type(e).__name__, e)
        return {}


def envelope_score(team: dict) -> int:
    """Score off a /v2 team node. The key is absent before kickoff and can be
    null on a void fixture; both mean "no score", which readers test as < 0."""
    score = team.get("score")
    return _SCORE_UNKNOWN if score is None else score


async def fetch_pulselive_result(kickoff_kst: datetime) -> dict | None:
    """Match result and scorers for kickoff_kst, shaped for
    format_matchcentre_result_message. None when either feed is unavailable.
    """
    from utils.pulselive_events import fetch_pulselive_events

    envelope = await fetch_pulselive_envelope(kickoff_kst)
    if not envelope:
        return None

    # [] is "nothing happened", None is "could not read the feed" -- reporting a
    # goalless match for the second would ship a result DM with no scorers.
    events = await fetch_pulselive_events(kickoff_kst)
    if events is None:
        return None

    home_team = envelope.get("homeTeam") or {}
    away_team = envelope.get("awayTeam") or {}
    is_home_tot = home_team.get("name", "") == _TOTTENHAM
    period = envelope.get("period", "")

    # resultType is NormalResult, AfterExtraTime or PenaltyShootout (measured
    # 2026-09-20 on 2645244, 2644534, 2649029) and only appears once the match
    # is decided, so it settles a tie that `period` alone reports as FullTime.
    result_type = envelope.get("resultType", "")

    home_scorers: list[str] = []
    away_scorers: list[str] = []
    unnamed = False
    for event in events:
        if event.get("kind") != "goal":
            continue
        goal_is_home = (event.get("side") == "tot") == is_home_tot
        name = event.get("player", "")
        if not name:
            unnamed = True
            continue
        minute = event.get("minute", "")
        entry = f"{name} {minute}'" if minute else name
        if (event.get("detail") or "").lower() == "own":
            entry += f" {_t('og_suffix')}"
        elif event.get("assist"):
            entry += f" ({event['assist']})"
        (home_scorers if goal_is_home else away_scorers).append(entry)

    if unnamed:
        # A partial scorer list next to the real score reads as a wrong list.
        home_scorers, away_scorers = [], []

    match_id = str(envelope.get("matchId") or "")
    scores = (envelope_score(home_team), envelope_score(away_team))
    if period == "FullTime" and result_type and min(scores) >= 0 and sum(scores) > 0:
        from utils.failure_alert import record_failure, record_success

        # A finished match with goals but no parsed goal rows means the events schema moved.
        if any(e.get("kind") == "goal" for e in events):
            record_success("Pulselive events schema")
        else:
            record_failure(
                # One poll of slack: the events feed can trail the envelope by one poll.
                "Pulselive events schema",
                after_s=5 * 60,
                detail=f"matchId={match_id} 0 goal rows",
            )
    return {
        "game_id": int(match_id) if match_id.isdigit() else None,
        "competition": envelope.get("competition", ""),
        "home_team": home_team.get("name", ""),
        "away_team": away_team.get("name", ""),
        "home_score": envelope_score(home_team),
        "away_score": envelope_score(away_team),
        "home_pens": envelope.get("homePenaltyScore"),
        "away_pens": envelope.get("awayPenaltyScore"),
        "status": period,
        "is_finished": period == "FullTime" and bool(result_type),
        # A shootout that skipped extra time is decided by kickoff+2h15
        # (2649029 and 2649034 ended on clock 95 and 97), so only a real extra
        # time earns the longer wait.
        "went_to_et": result_type == "AfterExtraTime",
        "home_scorers": home_scorers,
        "away_scorers": away_scorers,
        "unnamed": unnamed,
        "is_home_tot": is_home_tot,
    }
