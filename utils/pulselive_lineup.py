import logging
from datetime import datetime, timedelta
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp

from utils.cache import _MISSING, TTLKeyCache
from utils.http_session import get_session

logger = logging.getLogger(__name__)

_BASE = "https://sdp-thfc-prod.platform-eu-prod.pulselive.com/api"
_TOTTENHAM = "Tottenham Hotspur"
_LONDON = ZoneInfo("Europe/London")
_WINDOW = timedelta(minutes=10)
_MAX_PAGES = 3

_matchid_cache = TTLKeyCache(default_ttl=120)
_MATCHID_TTL_HIT = 14400
_MATCHID_TTL_MISS = 120

_lineup_cache = TTLKeyCache(default_ttl=300)
# Must stay well under lineup_loop's 300 s tick, or every other tick reads a stale "not yet".
UNPUBLISHED_TTL_S = 60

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
        "number": str(p.get("shirtNum") or ""),
        "name": name,
        "is_captain": bool(p.get("isCaptain")),
        "subbed_off": False,
        "subbed_on": False,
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


def _build_result(envelope: dict, lineups: dict) -> dict | None:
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
    }


async def _resolve_match_id(session: aiohttp.ClientSession, kickoff_kst: datetime) -> int | None:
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
            return None
        result = _build_result(envelope, lineups)
        _lineup_cache.set(str(match_id), result, ttl=None if result else UNPUBLISHED_TTL_S)
    except Exception as e:
        logger.warning("pulselive lineup fetch failed: %s %s", type(e).__name__, e)
        return None

    if result:
        logger.info(
            "pulselive lineup collected: matchId=%s %s vs %s",
            match_id,
            result["home_team"],
            result["away_team"],
        )
    return result


async def fetch_pulselive_player_names(kickoff_kst: datetime) -> dict[str, str]:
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
        if names:
            _names_cache.set(str(match_id), names)
        return names
    except Exception as e:
        logger.warning("pulselive player names fetch failed: %s %s", type(e).__name__, e)
        return {}


def envelope_score(team: dict) -> int:
    score = team.get("score")
    return _SCORE_UNKNOWN if score is None else score
