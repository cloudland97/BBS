import logging
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

import aiohttp

from config import YINZCAM_DEVICE_ID
from utils.cache import TTLCache, TTLKeyCache
from utils.http_session import get_session as _get_session
from utils.pulselive_lineup import UNPUBLISHED_TTL_S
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

_formation_cache = TTLKeyCache(default_ttl=300)

_gameid_cache = TTLKeyCache(default_ttl=120)
_GAMEID_TTL_HIT = 14400
_GAMEID_TTL_MISS = 120

_calendar_cache = TTLCache(ttl=1800)

_GAMEID_PERSIST_FILE = str(Path(__file__).parent.parent / "data" / "matchcentre_gameid.json")


def _load_gameid_persist() -> dict[str, int]:
    return load_json(_GAMEID_PERSIST_FILE, default={})


def _save_gameid_persist(data: dict[str, int]) -> None:
    try:
        save_json(_GAMEID_PERSIST_FILE, data)
    except OSError as e:
        logger.warning("matchcentre gameId save failed: %s", e)


_gameid_persist: dict[str, int] = _load_gameid_persist()


async def _fetch_xml(session: aiohttp.ClientSession, url: str) -> ET.Element | None:
    from utils.failure_alert import record_failure, record_success

    try:
        async with session.get(url, params=_PARAMS) as r:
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


def _nearest_game(games: list[ET.Element], kickoff_utc: datetime) -> tuple[int | None, float]:
    best_id, best_diff = None, float("inf")
    for game in games:
        date_el = game.find("Date")
        if date_el is None:
            continue
        try:
            game_dt = datetime.fromisoformat(date_el.get("Timestamp", "").replace("Z", "+00:00"))
            diff = abs((game_dt - kickoff_utc).total_seconds())
            if diff < best_diff:
                best_id = int(game.get("Id", 0))
                best_diff = diff
        except (ValueError, TypeError):
            continue
    return best_id, best_diff


async def _find_gameid_from_calendar(kickoff_utc: datetime) -> int | None:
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

    best_id, best_diff = _nearest_game(games, kickoff_utc)
    result = best_id if (best_id and best_diff <= 3600) else None
    if result:
        logger.info("matchcentre Calendar found gameId=%s diff=%.0fs", result, best_diff)
    else:
        logger.warning("matchcentre Calendar: no match within 1h for %s", kickoff_utc)
    return result


async def find_matchcentre_game_id(kickoff_kst: datetime) -> int | None:
    from utils.cache import _MISSING

    cache_key = kickoff_kst.isoformat()
    cached = _gameid_cache.get(cache_key, default=_MISSING)
    if cached is not _MISSING:
        return cached

    if cache_key in _gameid_persist:
        game_id = _gameid_persist[cache_key]
        _gameid_cache.set(cache_key, game_id, ttl=_GAMEID_TTL_HIT)
        logger.info("matchcentre gameId recovered from file: %s -> %s", cache_key, game_id)
        return game_id

    result = await _find_gameid_from_calendar(kickoff_kst.astimezone(timezone.utc))
    ttl = _GAMEID_TTL_HIT if result else _GAMEID_TTL_MISS
    _gameid_cache.set(cache_key, result, ttl=ttl)
    if result:
        _gameid_persist[cache_key] = result
        _save_gameid_persist(_gameid_persist)
    return result


def _safe_int(value: str | None) -> int:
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
    from utils.cache import _MISSING

    key = str(game_id)
    cached = _formation_cache.get(key, default=_MISSING)
    if cached is not _MISSING:
        return cached

    session = _get_session()
    root = await _fetch_xml(session, f"{_BASE}/Formation/{game_id}")
    if root is None:
        _formation_cache.set(key, None, ttl=UNPUBLISHED_TTL_S)
        return None

    formations = root.find("Formations")
    if formations is None:
        _formation_cache.set(key, None, ttl=UNPUBLISHED_TTL_S)
        return None

    home_f = formations.find("HomeTeamFormation")
    away_f = formations.find("AwayTeamFormation")
    home_xi = _parse_players(home_f)
    away_xi = _parse_players(away_f)

    if not home_xi or not away_xi:
        _formation_cache.set(key, None, ttl=UNPUBLISHED_TTL_S)
        return None

    subs = root.find("Substitutes")
    home_bench = _parse_players(subs.find("HomeTeam") if subs is not None else None)
    away_bench = _parse_players(subs.find("AwayTeam") if subs is not None else None)

    home_el = root.find("HomeTeam")
    away_el = root.find("AwayTeam")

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
    game_id = await find_matchcentre_game_id(kickoff_kst)
    if not game_id:
        logger.warning("matchcentre gameId not found: %s", kickoff_kst)
        return None
    return await fetch_matchcentre_formation(game_id)
