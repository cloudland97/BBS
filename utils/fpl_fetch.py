"""Fantasy Premier League player availability (injuries, doubts, suspensions)."""

import aiohttp

from utils.cache import SingleFlight, TTLCache
from utils.http_session import get_json_with_retry

_URL = "https://fantasy.premierleague.com/api/bootstrap-static/"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_TIMEOUT = aiohttp.ClientTimeout(total=8, connect=5)

_cache = TTLCache(ttl=30 * 60)
_flight = SingleFlight()


def parse_fpl_bootstrap(data: object) -> dict | None:
    """{"teams": {id: name}, "players": [...]} from bootstrap-static; None for an unexpected payload."""
    if not isinstance(data, dict):
        return None
    teams_raw, elements = data.get("teams"), data.get("elements")
    if not isinstance(teams_raw, list) or not isinstance(elements, list):
        return None
    teams = {
        t["id"]: str(t["name"])
        for t in teams_raw
        if isinstance(t, dict) and isinstance(t.get("id"), int) and t.get("name")
    }
    players = []
    for el in elements:
        if not isinstance(el, dict) or not isinstance(el.get("team"), int):
            continue
        chance = el.get("chance_of_playing_next_round")
        added = el.get("news_added")
        players.append(
            {
                "team": el["team"],
                "first_name": str(el.get("first_name") or ""),
                "second_name": str(el.get("second_name") or ""),
                "web_name": str(el.get("web_name") or ""),
                "status": str(el.get("status") or ""),
                "chance": chance if isinstance(chance, int) else None,
                "news": str(el.get("news") or ""),
                "news_added": added if isinstance(added, str) else None,
            }
        )
    if not teams or not players:
        return None
    return {"teams": teams, "players": players}


async def _fetch() -> dict | None:
    from utils.failure_alert import record_failure, record_success

    data = await get_json_with_retry(
        _URL, headers=_HEADERS, source="FPL", attempts=2, backoff=1.0, timeout=_TIMEOUT
    )
    parsed = parse_fpl_bootstrap(data) if data else None
    if parsed is None:
        record_failure(
            "FPL availability", after_s=6 * 3600, detail="bootstrap-static failed or bad payload"
        )
        return None
    record_success("FPL availability")
    _cache.set(parsed)
    return parsed


async def fetch_fpl_availability() -> dict | None:
    """Parsed FPL bootstrap (cached 30 min, concurrent callers share one request); None on failure."""
    cached = _cache.get()
    if cached is not None:
        return cached
    return await _flight.run("bootstrap", _fetch)
