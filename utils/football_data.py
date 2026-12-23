import asyncio
import copy
import logging
from datetime import datetime, timedelta, timezone

import aiohttp

from config import (
    FOOTBALL_DATA_BASE,
    FOOTBALL_DATA_TEAM_ID,
    FOOTBALL_DATA_TOKEN,
    FD_MATCH_CACHE_TTL,
    LEAGUE_COMPETITION_CODES,
)
from utils.cache import SingleFlight, TTLCache, TTLKeyCache
from utils.fotmob import licensed_book_name
from utils.failure_alert import record_failure, record_success
from utils.http_session import T_NORMAL, get_session
from utils.rate_limit import WindowRateLimiter
from utils.tasks import fire_and_forget

logger = logging.getLogger(__name__)

# football-data free plan: 10 req/min.
# Two limits: the semaphore bounds in-flight requests, the token bucket bounds
# start rate per minute — the semaphore alone can still blow the 10/min budget.
# Lazy-init: created inside the event loop on first use.
_fd_semaphore: asyncio.Semaphore | None = None
_FD_SEMAPHORE_LIMIT = 8  # keep 2 slots as buffer under the 10/min cap
# One under the 10/min cap so a window misaligned with the server's still fits.
_FD_RATE_PER_MIN = 9
_fd_rate_limiter = WindowRateLimiter(rate=_FD_RATE_PER_MIN, per=60.0)


def _get_fd_semaphore() -> asyncio.Semaphore:
    """Return the module-level semaphore, creating it on first call."""
    global _fd_semaphore
    if _fd_semaphore is None:
        _fd_semaphore = asyncio.Semaphore(_FD_SEMAPHORE_LIMIT)
    return _fd_semaphore


_fd_match_cache = TTLKeyCache(default_ttl=FD_MATCH_CACHE_TTL)
_recent_matches_cache = TTLCache(ttl=600)  # 10 minutes
_h2h_cache = TTLKeyCache(default_ttl=3600)  # 1 hour
_standings_cache = TTLKeyCache(default_ttl=600)  # 10 minutes
_scorers_cache = TTLCache(ttl=3600)  # 1 hour
_assists_cache = TTLCache(ttl=3600)  # 1 hour

_ESPN_PL_STATS_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1/statistics"


_fd_flight = SingleFlight()
_assists_flight = SingleFlight()
_scorers_flight = SingleFlight()


async def fetch_football_data(
    url: str, retries: int = 2, session: aiohttp.ClientSession | None = None
) -> dict:
    """Call football-data.org API; concurrent identical calls share one request (each gets its own copy)."""
    if session is not None:
        return await _fetch_football_data_uncached(url, retries, session)
    result = await _fd_flight.run(
        (url, retries), lambda: _fetch_football_data_uncached(url, retries, None)
    )
    return copy.deepcopy(result)


async def _fetch_football_data_uncached(
    url: str, retries: int, session: aiohttp.ClientSession | None
) -> dict:
    """Each attempt takes the semaphore and a 9/min limiter slot; a 429 waits 60s for one more."""
    timeout = T_NORMAL
    headers = {"X-Auth-Token": FOOTBALL_DATA_TOKEN}
    last_error: Exception = RuntimeError("Request failed")
    sem = _get_fd_semaphore()

    # Never close this session: it is the shared pool (or the caller's), closed at shutdown.
    s = session or get_session()
    for attempt in range(retries + 1):
        async with sem:
            await _fd_rate_limiter.acquire()
            try:
                async with s.get(url, headers=headers, timeout=timeout) as r:
                    if r.status == 429:
                        logger.warning(
                            "Rate limited (429) on attempt %d/%d (%s) — waiting 60s",
                            attempt + 1,
                            retries + 1,
                            url,
                        )
                        await asyncio.sleep(60)
                        last_error = aiohttp.ClientResponseError(
                            r.request_info, r.history, status=429
                        )
                        continue
                    r.raise_for_status()
                    data = await r.json()
                    record_success("football-data.org")
                    return data
            except aiohttp.ClientResponseError as e:
                last_error = e
                if 400 <= e.status < 500 and e.status not in (408, 429):
                    logger.warning("football-data bad status %d (%s); not retrying", e.status, url)
                    if e.status == 401:
                        record_failure("football-data.org", after_s=0, detail="HTTP 401 (token)")
                    raise
                if attempt < retries:
                    wait = 2**attempt  # 1s -> 2s
                    logger.warning("API retry %d/%d (%s): %s", attempt + 1, retries, url, e)
                    await asyncio.sleep(wait)
            except Exception as e:
                last_error = e
                if attempt < retries:
                    wait = 2**attempt
                    logger.warning("API retry %d/%d (%s): %s", attempt + 1, retries, url, e)
                    await asyncio.sleep(wait)

    # Every retry is spent. Short window because this is only called around match
    # windows, so two exhausted attempts already means a real outage during the
    # exact window the Tottenham alerts depend on.
    record_failure(
        "football-data.org",
        after_s=5 * 60,
        detail=getattr(last_error, "status", None)
        and f"HTTP {last_error.status}"
        or type(last_error).__name__,
    )
    raise last_error


async def find_fd_match(kickoff_kst: datetime) -> dict | None:
    """Return the Tottenham match from football-data.org closest to the given kickoff time."""
    kickoff_utc = kickoff_kst.astimezone(timezone.utc)
    from_date = (kickoff_utc - timedelta(days=1)).strftime("%Y-%m-%d")
    to_date = (kickoff_utc + timedelta(days=1)).strftime("%Y-%m-%d")
    url = f"{FOOTBALL_DATA_BASE}/teams/{FOOTBALL_DATA_TEAM_ID}/matches?dateFrom={from_date}&dateTo={to_date}"
    try:
        data = await fetch_football_data(url)
        matches = data.get("matches", [])
        best, best_diff = None, float("inf")
        for match in matches:
            utc_date = match.get("utcDate", "")
            if not utc_date:
                continue
            match_dt = datetime.fromisoformat(utc_date.replace("Z", "+00:00"))
            diff = abs((match_dt - kickoff_utc).total_seconds())
            if diff < best_diff:
                best_diff = diff
                best = match
        return best if (best and best_diff <= 3600) else None
    except Exception as e:
        logger.warning("football-data match lookup failed: %s %s", type(e).__name__, e)
        return None


async def find_fd_match_cached(kickoff_kst: datetime) -> dict | None:
    from utils.cache import _MISSING

    key = kickoff_kst.isoformat()
    cached = _fd_match_cache.get(key, default=_MISSING)
    if cached is not _MISSING:
        return cached
    match = await find_fd_match(kickoff_kst)
    _fd_match_cache.set(key, match)
    return match


async def fetch_fd_match(match_id: int) -> dict:
    """Fetch match detail (status, score, scorers). No cache — live matches need fresh data."""
    return await fetch_football_data(f"{FOOTBALL_DATA_BASE}/matches/{match_id}")


async def fetch_fd_h2h(match_id: int) -> dict:
    """Fetch head-to-head record between two teams. 1-hour cache."""
    key = str(match_id)
    cached = _h2h_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await fetch_football_data(f"{FOOTBALL_DATA_BASE}/matches/{match_id}/head2head")
        _h2h_cache.set(key, data)
        return data
    except Exception as e:
        logger.warning("h2h fetch failed (%s): %s %s", match_id, type(e).__name__, e)
        return {}


async def fetch_spurs_recent_matches(n: int = 5) -> list[dict]:
    """Return list of recently finished Tottenham matches (newest first). 10-minute cache."""
    cached = _recent_matches_cache.get()
    if cached is not None:
        return cached[:n]
    try:
        today = datetime.now(timezone.utc)
        from_date = (today - timedelta(days=90)).strftime("%Y-%m-%d")
        to_date = today.strftime("%Y-%m-%d")
        url = f"{FOOTBALL_DATA_BASE}/teams/{FOOTBALL_DATA_TEAM_ID}/matches?status=FINISHED&dateFrom={from_date}&dateTo={to_date}"
        data = await fetch_football_data(url)
        matches = data.get("matches", [])
        matches.sort(key=lambda m: m.get("utcDate", ""), reverse=True)
        _recent_matches_cache.set(matches)
        return matches[:n]
    except Exception as e:
        logger.warning("recent matches fetch failed: %s %s", type(e).__name__, e)
        return []


async def _fetch_competition_table(competition_code: str, fresh: bool = False) -> list:
    """Return TOTAL-type standings table. 10-minute cache; fresh=True skips the cache read."""
    cached = None if fresh else _standings_cache.get(competition_code)
    if cached is not None:
        return cached
    try:
        data = await fetch_football_data(
            f"{FOOTBALL_DATA_BASE}/competitions/{competition_code}/standings"
        )
        for group in data.get("standings", []):
            if group.get("type") == "TOTAL":
                table = group.get("table", [])
                _standings_cache.set(competition_code, table)
                return table
        return []
    except Exception as e:
        logger.warning(
            "standings table fetch failed (%s): %s %s",
            competition_code,
            type(e).__name__,
            e,
        )
        return []


async def fetch_opponent_standing(match: dict) -> dict | None:
    """Return opponent's standings row. Returns None for cup competitions or on lookup failure."""
    competition_code = match.get("competition", {}).get("code", "")
    if competition_code not in LEAGUE_COMPETITION_CODES:
        return None
    is_home = match.get("homeTeam", {}).get("id") == FOOTBALL_DATA_TEAM_ID
    opponent_id = (
        match.get("awayTeam", {}).get("id") if is_home else match.get("homeTeam", {}).get("id")
    )
    if not opponent_id:
        return None
    table = await _fetch_competition_table(competition_code)
    for row in table:
        if row.get("team", {}).get("id") == opponent_id:
            return row
    return None


async def fetch_pl_full_standings() -> list:
    """Full PL standings table (all teams)."""
    return await _fetch_competition_table("PL")


async def fetch_pl_scorers(limit: int = 50, *, max_stale_s: float | None = None) -> list:
    """PL top scorers including assists. 1h cache.
    max_stale_s: past the TTL, serve the stored list up to that old and refresh in the background.
    """
    cached = _scorers_cache.get()
    if cached is not None:
        return cached
    if max_stale_s is not None:
        stale = _scorers_cache.get_stale(max_age=max_stale_s)
        if stale is not None:
            fire_and_forget(
                _scorers_flight.run("pl", lambda: _fetch_pl_scorers_uncached(limit)),
                "pl_scorers_refresh",
            )
            return stale
    return await _scorers_flight.run("pl", lambda: _fetch_pl_scorers_uncached(limit))


async def _fetch_pl_scorers_uncached(limit: int) -> list:
    try:
        data = await fetch_football_data(
            f"{FOOTBALL_DATA_BASE}/competitions/PL/scorers?limit={limit}"
        )
        scorers = data.get("scorers", [])
        _scorers_cache.set(scorers)
        return scorers
    except Exception as e:
        logger.warning("scorers fetch failed: %s %s", type(e).__name__, e)
        return []


async def fetch_pl_assists(*, max_stale_s: float | None = None) -> list | None:
    """PL assist leaders from ESPN, shaped like scorers rows; None on failure.
    football-data's scorers list misses 0-goal assist leaders (2026-11-08: Rice, 5 assists).
    """
    cached = _assists_cache.get()
    if cached is not None:
        return cached
    if max_stale_s is not None:
        stale = _assists_cache.get_stale(max_age=max_stale_s)
        if stale is not None:
            fire_and_forget(
                _assists_flight.run("pl", _fetch_pl_assists_uncached), "pl_assists_refresh"
            )
            return stale
    return await _assists_flight.run("pl", _fetch_pl_assists_uncached)


async def _fetch_pl_assists_uncached() -> list | None:
    # Same team labels as the goals list: ESPN "Arsenal" -> football-data "Arsenal FC" shortName.
    short = {}
    for row in await fetch_pl_full_standings():
        team = row.get("team", {})
        name = team.get("name") or ""
        short[name.removesuffix(" FC")] = team.get("shortName") or name
    try:
        async with get_session().get(_ESPN_PL_STATS_URL, timeout=T_NORMAL) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
        leaders = next(s for s in data["stats"] if s.get("name") == "assistsLeaders")["leaders"]
        rows = []
        for leader in leaders:
            athlete = leader.get("athlete") or {}
            team = (athlete.get("team") or {}).get("displayName") or "?"
            rows.append(
                {
                    "player": {"name": athlete.get("displayName") or "?"},
                    "team": {"shortName": short.get(team, team)},
                    "assists": int(leader.get("value") or 0),
                }
            )
    except Exception as e:
        # A shape change must not take the goals list down with it.
        logger.warning("assists fetch failed: %s %s", type(e).__name__, e)
        return None
    # Unmapped names (standings down) or no rows: show them, but retry next time.
    if rows and short:
        _assists_cache.set(rows)
    return rows or None


_ESPN_PL_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"
_espn_odds_cache = TTLKeyCache(default_ttl=1800)


def _american_to_decimal(ml) -> float:
    ml = float(ml)
    return 1 + ml / 100 if ml > 0 else 1 + 100 / -ml


async def fetch_espn_pickcenter(kickoff: datetime) -> dict | None:
    """Spurs PL match odds from ESPN pickcenter: {"provider", "odds": (h, d, a), "spurs_home", "opponent"}.
    Finds the event on that UTC day's scoreboard; None when absent, empty or implausible.
    """
    day = kickoff.astimezone(timezone.utc).strftime("%Y%m%d")
    cached = _espn_odds_cache.get(day)
    if cached is not None:
        return cached["v"]
    result = None
    try:
        async with get_session().get(
            f"{_ESPN_PL_URL}/scoreboard?dates={day}", timeout=T_NORMAL
        ) as r:
            r.raise_for_status()
            board = await r.json(content_type=None)
        for ev in board.get("events") or []:
            comps = ev["competitions"][0]["competitors"]
            sides = {c["homeAway"]: c["team"]["displayName"] for c in comps}
            if not any("Tottenham" in n for n in sides.values()):
                continue
            async with get_session().get(
                f"{_ESPN_PL_URL}/summary?event={ev['id']}", timeout=T_NORMAL
            ) as r:
                r.raise_for_status()
                pick = ((await r.json(content_type=None)).get("pickcenter") or [None])[0]
            if not pick:
                break
            odds = tuple(
                _american_to_decimal(pick[k]["moneyLine"])
                for k in ("homeTeamOdds", "drawOdds", "awayTeamOdds")
            )
            if min(odds) > 1 and 1.0 <= sum(1 / o for o in odds) <= 1.25:
                result = {
                    "provider": licensed_book_name(str(pick["provider"]["name"])),
                    "odds": odds,
                    "spurs_home": "Tottenham" in sides["home"],
                    "opponent": next((n for n in sides.values() if "Tottenham" not in n), ""),
                }
            break
    except Exception as e:
        logger.warning("espn pickcenter failed: %s %s", type(e).__name__, e)
        return None
    _espn_odds_cache.set(day, {"v": result})
    return result


async def _count_finished_league_matches(competition_code: str) -> int | None:
    """Tottenham's FINISHED matches in the competition's current season; None on failure."""
    try:
        data = await fetch_football_data(
            f"{FOOTBALL_DATA_BASE}/teams/{FOOTBALL_DATA_TEAM_ID}/matches"
            f"?competitions={competition_code}&status=FINISHED"
        )
        return len(data.get("matches", []))
    except Exception as e:
        logger.warning(
            "finished match count failed (%s): %s %s", competition_code, type(e).__name__, e
        )
        return None


async def fetch_standings_mini(
    match: dict, n: int = 3, after_match: bool = False
) -> tuple[list, int | None]:
    """Return standings rows ±n around Tottenham's position, plus Tottenham's rank. Cup competitions return ([], None).
    after_match=True fetches fresh and returns ([], None) unless the table already counts the finished match.
    """
    competition_code = match.get("competition", {}).get("code", "")
    if competition_code not in LEAGUE_COMPETITION_CODES:
        return [], None
    table = await _fetch_competition_table(competition_code, fresh=after_match)
    if not table:
        return [], None
    spurs_pos = None
    spurs_played = None
    for row in table:
        if row.get("team", {}).get("id") == FOOTBALL_DATA_TEAM_ID:
            spurs_pos = row.get("position")
            spurs_played = row.get("playedGames")
            break
    if spurs_pos is None:
        return [], None
    if after_match:
        # The finished match is in the count, so a table that includes it has playedGames >= count.
        finished = await _count_finished_league_matches(competition_code)
        if finished is None or spurs_played is None or spurs_played < finished:
            logger.info(
                "standings omitted: table playedGames=%s, finished matches=%s",
                spurs_played,
                finished,
            )
            return [], None
    start = max(0, spurs_pos - 1 - n)  # position is 1-based
    end = min(len(table), spurs_pos + n)
    return table[start:end], spurs_pos
