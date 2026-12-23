"""Tottenham MatchCentre fetch (YinzCam API https://app-tot-fa.yinzcam.com/V1/Game/).
/Scores?date=YYYY-MM-DD -> games (gameId lookup); /Formation/{gameId} -> XI, formation, bench (XML)."""

import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

from config import YINZCAM_DEVICE_ID
from utils.cache import TTLCache, TTLKeyCache
from utils.http_session import get_session as _get_session
from utils.storage import load_json, save_json

logger = logging.getLogger(__name__)

_BASE = "https://app-tot-fa.yinzcam.com/V1/Game"
_PARAMS = {
    "os": "iOS",
    "ff": "tablet",
    "rt": "web",
    "application": "FA_TOT",
    "version": "42.0",
    "app_version": "1.0.0",
    "width": "1280",
    "height": "720",
    "language": "en",
    "deviceId": YINZCAM_DEVICE_ID,
}

# game_id -> formation data. TTL 5min (includes unconfirmed lineups)
_formation_cache = TTLKeyCache(default_ttl=300)

# kickoff_iso -> game_id. Per-call TTL: hit=4h, miss=2min
_gameid_cache = TTLKeyCache(default_ttl=120)
_GAMEID_TTL_HIT = 14400  # 4h
_GAMEID_TTL_MISS = 120  # 2min

# Calendar cache — full season game list (includes all competitions). TTL 30min
_calendar_cache = TTLCache(ttl=1800)

# Persist gameId across restarts — kickoff_iso -> game_id (positive values only)
_GAMEID_PERSIST_FILE = str(Path(__file__).parent.parent / "data" / "matchcentre_gameid.json")


def _load_gameid_persist() -> dict[str, int]:
    return load_json(_GAMEID_PERSIST_FILE, default={})


def _save_gameid_persist(data: dict[str, int]) -> None:
    try:
        save_json(_GAMEID_PERSIST_FILE, data)
    except OSError as e:
        logger.warning("matchcentre gameId save failed: %s", e)


_gameid_persist: dict[str, int] = _load_gameid_persist()


async def _fetch_xml(
    session: aiohttp.ClientSession, url: str, extra: dict | None = None
) -> ET.Element | None:
    from utils.failure_alert import record_failure, record_success

    params = {**_PARAMS, **(extra or {})}
    try:
        async with session.get(url, params=params) as r:
            r.raise_for_status()
            text = await r.text(encoding="utf-8-sig")
        root = ET.fromstring(text)
        record_success("YinzCam matchcentre")
        return root
    except Exception as e:
        logger.warning("matchcentre fetch failed (%s): %s %s", url, type(e).__name__, e)
        record_failure(
            "YinzCam matchcentre", after_s=10 * 60, detail=f"{type(e).__name__}: {e}"[:120]
        )
        return None


def _nearest_game(
    games: list[ET.Element],
    kickoff_utc: datetime,
    ts_of: Callable[[ET.Element], str],
    keep: Callable[[ET.Element], bool] = lambda g: True,
) -> tuple[int | None, float]:
    """Return (game id, seconds apart) of the kept game whose timestamp is nearest kickoff."""
    best_id, best_diff = None, float("inf")
    for game in games:
        if not keep(game):
            continue
        try:
            game_dt = datetime.fromisoformat(ts_of(game).replace("Z", "+00:00"))
            diff = abs((game_dt - kickoff_utc).total_seconds())
            if diff < best_diff:
                best_id = int(game.get("Id", 0))
                best_diff = diff
        except (ValueError, TypeError):
            continue
    return best_id, best_diff


async def _find_gameid_from_calendar(kickoff_utc: datetime) -> int | None:
    """Fallback: search full-season Calendar for a game matching kickoff_utc (±1h)."""
    games = _calendar_cache.get()
    if games is None:
        session = _get_session()
        root = await _fetch_xml(session, f"{_BASE}/Calendar")
        if root is None:
            logger.warning("matchcentre Calendar fetch failed")
            return None
        games = root.findall(".//Game")
        _calendar_cache.set(games)
        logger.info("matchcentre Calendar refreshed: %d games", len(games))

    def _calendar_ts(g: ET.Element) -> str:
        date_el = g.find("Date")
        return date_el.get("Timestamp", "") if date_el is not None else ""

    best_id, best_diff = _nearest_game(
        games, kickoff_utc, _calendar_ts, keep=lambda g: g.find("Date") is not None
    )

    result = best_id if (best_id and best_diff <= 3600) else None
    if result:
        logger.info("matchcentre Calendar fallback found gameId=%s diff=%.0fs", result, best_diff)
    else:
        logger.warning("matchcentre Calendar fallback: no match within 1h for %s", kickoff_utc)
    return result


async def find_matchcentre_game_id(kickoff_kst: datetime) -> int | None:
    """KST kickoff -> Spurs gameId for that day. Returns None if not found."""
    from utils.cache import _MISSING

    cache_key = kickoff_kst.isoformat()
    cached = _gameid_cache.get(cache_key, default=_MISSING)
    if cached is not _MISSING:
        return cached

    # Recover from file when in-memory cache is cold (e.g. after restart)
    if cache_key in _gameid_persist:
        game_id = _gameid_persist[cache_key]
        _gameid_cache.set(cache_key, game_id, ttl=_GAMEID_TTL_HIT)
        logger.info("matchcentre gameId recovered from file: %s -> %s", cache_key, game_id)
        return game_id

    date_str = kickoff_kst.strftime("%Y-%m-%d")
    kickoff_utc = kickoff_kst.astimezone(timezone.utc)

    session = _get_session()
    root = await _fetch_xml(session, f"{_BASE}/Scores", {"date": date_str})
    if root is None:
        logger.warning("matchcentre Scores API no response (date=%s)", date_str)
        return None

    games = root.findall(".//Game")
    logger.info(
        "matchcentre Scores %s -> %d game(s) / root.tag=%s",
        date_str,
        len(games),
        root.tag,
    )

    def _is_tot(game: ET.Element) -> bool:
        home = game.find("HomeTeam")
        away = game.find("AwayTeam")
        home_tc = home.get("TriCode", "") if home is not None else ""
        away_tc = away.get("TriCode", "") if away is not None else ""
        logger.debug("  game id=%s %s vs %s", game.get("Id"), home_tc, away_tc)
        return "TOT" in (home_tc, away_tc)

    def _scores_ts(g: ET.Element) -> str:
        return g.findtext("Timestamp", "")

    best_id, best_diff = _nearest_game(games, kickoff_utc, _scores_ts, keep=_is_tot)

    # TOT TriCode not found — FA_TOT app is Spurs-only so retry by timestamp
    if best_id is None and games:

        def _tricode(g: ET.Element, tag: str) -> str:
            el = g.find(tag)
            return el.get("TriCode", "?") if el is not None else "?"

        all_tc = [f"{_tricode(g, 'HomeTeam')} v {_tricode(g, 'AwayTeam')}" for g in games]
        logger.warning("matchcentre: TOT TriCode missing, timestamp fallback -> %s", all_tc)
        best_id, best_diff = _nearest_game(games, kickoff_utc, _scores_ts)

    result = best_id if (best_id and best_diff <= 3600) else None

    if result is None:
        logger.info("matchcentre Scores returned no TOT game, trying Calendar fallback")
        result = await _find_gameid_from_calendar(kickoff_utc)

    ttl = _GAMEID_TTL_HIT if result else _GAMEID_TTL_MISS
    _gameid_cache.set(cache_key, result, ttl=ttl)
    if result:
        _gameid_persist[cache_key] = result
        _save_gameid_persist(_gameid_persist)
    return result


def _safe_int(value: str | None) -> int:
    """Parse an XML attribute to int; non-numeric/empty -> 0 (YinzCam sends 'N/A' etc.)."""
    try:
        return int(str(value or "0").strip() or "0")
    except (ValueError, TypeError):
        return 0


def _parse_players(parent: ET.Element | None) -> list[dict]:
    if parent is None:
        return []
    players = []
    for p in parent.findall(".//Player"):
        players.append(
            {
                "number": p.get("Number", ""),
                "name": p.get("Name", ""),
                "position": p.get("Position", ""),
                "is_captain": p.get("IsCaptain", "false").lower() == "true",
                "subbed_off": p.get("SubbedOff", "false").lower() == "true",
                "subbed_on": p.get("SubbedOn", "false").lower() == "true",
                "yellow": _safe_int(p.get("YellowCards")),
                "red": _safe_int(p.get("RedCards")),
                "goals": _safe_int(p.get("Goals")),
                "injured": p.get("Injured", "false").lower() == "true",
            }
        )
    return players


async def fetch_matchcentre_formation(game_id: int) -> dict | None:
    """Parse Formation XML -> {game_id, competition, round, home/away team, formation, xi, bench}.
    None if the lineup is not confirmed."""
    from utils.cache import _MISSING

    key = str(game_id)
    cached = _formation_cache.get(key, default=_MISSING)
    if cached is not _MISSING:
        return cached

    session = _get_session()
    root = await _fetch_xml(session, f"{_BASE}/Formation/{game_id}")
    if root is None:
        _formation_cache.set(key, None)
        return None

    formations = root.find("Formations")
    if formations is None:
        _formation_cache.set(key, None)
        return None

    home_f = formations.find("HomeTeamFormation")
    away_f = formations.find("AwayTeamFormation")
    home_xi = _parse_players(home_f)
    away_xi = _parse_players(away_f)

    if not home_xi or not away_xi:
        _formation_cache.set(key, None)
        return None

    subs = root.find("Substitutes")
    home_bench = _parse_players(subs.find("HomeTeam") if subs is not None else None)
    away_bench = _parse_players(subs.find("AwayTeam") if subs is not None else None)

    home_el = root.find("HomeTeam")
    away_el = root.find("AwayTeam")

    # State: "F" = Full-time/Final, "P" = in Progress, "S" = Scheduled, etc.
    state = root.findtext("State", "")

    result = {
        "game_id": game_id,
        "competition": root.findtext("Competition", ""),
        "round": root.findtext("Round", ""),
        "home_team": home_el.get("FullName", "") if home_el is not None else "",
        "away_team": away_el.get("FullName", "") if away_el is not None else "",
        "home_formation": home_f.get("Name", "") if home_f is not None else "",
        "away_formation": away_f.get("Name", "") if away_f is not None else "",
        "home_xi": home_xi,
        "away_xi": away_xi,
        "home_bench": home_bench,
        "away_bench": away_bench,
        "state": state,
        "status": root.get("Status") or root.get("GameStatus") or root.findtext("Status") or state,
    }
    _formation_cache.set(key, result)
    logger.info(
        "matchcentre lineup collected: gameId=%s %s vs %s",
        game_id,
        result["home_team"],
        result["away_team"],
    )
    return result


async def fetch_matchcentre_lineup(kickoff_kst: datetime) -> dict | None:
    """KST kickoff -> gameId lookup -> lineup. Returns None if not found."""
    game_id = await find_matchcentre_game_id(kickoff_kst)
    if not game_id:
        logger.warning("matchcentre gameId not found: %s", kickoff_kst)
        return None
    return await fetch_matchcentre_formation(game_id)
