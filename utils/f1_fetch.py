import asyncio
import logging
import time
from datetime import datetime, timezone

import aiohttp

from utils.cache import SingleFlight, TTLKeyCache
from utils.http_session import T_NORMAL
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

_standings_cache = TTLKeyCache(default_ttl=3600)
_standings_flight = SingleFlight()
_standings_last_good: dict[str, tuple[float, tuple]] = {}
_LAST_GOOD_MAX_AGE_S = 7 * 86400

# `current/` lists the upcoming round before it is raced (2026-11-08: round 20 with
# round-19 points plus a 0-point entrant); `current/last/` is the last raced round.
_JOLPICA_DRIVER_URL = "https://api.jolpi.ca/ergast/f1/{season}/last/driverStandings.json"
_JOLPICA_CONSTRUCTOR_URL = "https://api.jolpi.ca/ergast/f1/{season}/last/constructorStandings.json"


_standings_error: dict[str, str | None] = {}


def standings_fetch_error(season: str = "current") -> str | None:
    return _standings_error.get(season)


async def fetch_f1_standings(
    session: aiohttp.ClientSession,
    season: str = "current",
    *,
    max_stale_s: float | None = None,
    fresh: bool = False,
) -> tuple:
    cached = None if fresh else _standings_cache.get(season)
    if cached is not None:
        return cached
    if max_stale_s is not None:
        at, good = _standings_last_good.get(season, (0.0, None))
        if good is not None and time.monotonic() - at <= max_stale_s:
            fire_and_forget(
                _standings_flight.run(
                    season, lambda: _fetch_f1_standings_uncached(session, season)
                ),
                "f1_standings_refresh",
            )
            return good
    result = await _standings_flight.run(
        season, lambda: _fetch_f1_standings_uncached(session, season)
    )
    if result is None:
        at, good = _standings_last_good.get(season, (0.0, None))
        if good is not None and time.monotonic() - at <= _LAST_GOOD_MAX_AGE_S:
            return good
        return [], [], None, None
    return result


class _SeasonNotLoaded(Exception):
    pass


def _has_this_seasons_standings(season: str) -> bool:
    _at, good = _standings_last_good.get(season, (0.0, None))
    return good is not None and good[3] == str(datetime.now(timezone.utc).year)


async def _fetch_f1_standings_uncached(session: aiohttp.ClientSession, season: str) -> tuple | None:

    def _empty_season() -> tuple:
        empty = ([], [], None, None)
        _standings_cache.set(season, empty)
        _standings_error[season] = None
        return empty

    async def _get_json(url: str):
        async with session.get(url, timeout=T_NORMAL) as r:
            # Body check: any other 404 is a moved endpoint and must still alert.
            if r.status == 404 and "round not found" in (await r.text()).lower():
                raise _SeasonNotLoaded("404 round not found")
            r.raise_for_status()
            return await r.json(content_type=None)

    try:
        driver_json, constructor_json = await asyncio.gather(
            _get_json(_JOLPICA_DRIVER_URL.format(season=season)),
            _get_json(_JOLPICA_CONSTRUCTOR_URL.format(season=season)),
        )
    except Exception as _e:
        if isinstance(_e, _SeasonNotLoaded) and not _has_this_seasons_standings(season):
            return _empty_season()
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "fetch_f1_standings failed: %s %s", type(_e).__name__, _e
        )
        _standings_error[season] = f"{type(_e).__name__}: {_e}"
        return None

    try:
        standings_lists = driver_json["MRData"]["StandingsTable"]["StandingsLists"]
        if not standings_lists:
            if _has_this_seasons_standings(season):
                _standings_error[season] = "empty standings after the season started"
                return None
            return _empty_season()
        round_no = int(standings_lists[0].get("round", 0)) or None
        season_year = standings_lists[0].get("season")
        driver_list = standings_lists[0].get("DriverStandings", [])
    except (KeyError, IndexError, TypeError, ValueError) as _e:
        _standings_error[season] = f"schema: {type(_e).__name__}: {_e}"
        return None

    try:
        c_standings_lists = constructor_json["MRData"]["StandingsTable"]["StandingsLists"]
        constructor_list = (
            c_standings_lists[0].get("ConstructorStandings", []) if c_standings_lists else []
        )
    except (KeyError, IndexError, TypeError):
        constructor_list = []

    result = (driver_list, constructor_list, round_no, season_year)
    _standings_cache.set(season, result)
    _standings_last_good[season] = (time.monotonic(), result)
    _standings_error[season] = None
    return result


_JOLPICA_LAST_RESULT_URL = "https://api.jolpi.ca/ergast/f1/current/last/results.json"


async def fetch_f1_last_result(session: aiohttp.ClientSession) -> dict | None:
    try:
        timeout = T_NORMAL
        async with session.get(_JOLPICA_LAST_RESULT_URL, timeout=timeout) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
    except Exception as _e:
        logger.warning("fetch_f1_last_result failed: %s %s", type(_e).__name__, _e)
        return None

    try:
        races = data["MRData"]["RaceTable"]["Races"]
        if not races:
            return None
        race = races[0]
        return {
            "season": race.get("season", ""),
            "round": race.get("round", ""),
            "raceName": race.get("raceName", ""),
            "date": race.get("date", ""),
            "time": race.get("time", ""),
            "results": race.get("Results", []),
        }
    except (KeyError, IndexError, TypeError):
        return None
