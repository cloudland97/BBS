import asyncio
import json
import logging
import math
import time
from datetime import date, datetime, timedelta as _td

from utils.failure_alert import record_failure, record_success
from utils.http_session import T_NORMAL, get_session as _get_session
from utils.database import get_db

logger = logging.getLogger(__name__)

PUBG_API_BASE = "https://api.pubg.com/shards/steam"

PUBG_API_ERROR: object = object()
from utils.cache import TTLCache
from utils.rate_limit import WindowRateLimiter

PUBG_MAX_SUBS = 2

_season_cache = TTLCache(ttl=24 * 3600)
_season_lock = asyncio.Lock()
_SEASON_STALE_MAX_AGE_S = 7 * 24 * 3600
_SEASON_MISS_HOLD_S = 3600
_season_miss_at = float("-inf")
_pubg_api_sem = asyncio.Semaphore(5)
# Free key: 10 requests/min; /matches and telemetry are exempt (documentation.pubg.com, verified 2026-12-17).
_pubg_rate = WindowRateLimiter(rate=9, per=60.0)
_blocked_until = 0.0
rate_limited_count = 0


def _is_api_outage(status: int) -> bool:
    return status in (401, 403) or status >= 500


def _outage_after_s(status: int) -> float:
    return 0 if status in (401, 403) else 10


async def _pubg_acquire() -> None:
    while (wait := _blocked_until - time.monotonic()) > 0:
        await asyncio.sleep(wait)
    await _pubg_rate.acquire()
    if (wait := _blocked_until - time.monotonic()) > 0:
        await asyncio.sleep(wait)


def _note_429(resp) -> None:
    global _blocked_until, rate_limited_count
    rate_limited_count += 1
    try:
        wait = min(60.0, max(1.0, float(resp.headers["X-RateLimit-Reset"]) - time.time()))
    except (KeyError, TypeError, ValueError):
        wait = 60.0
    _blocked_until = time.monotonic() + wait
    logger.warning("PUBG rate limited (429); pausing calls for %.0fs", wait)
    global _first_429_at
    now = time.monotonic()
    if _first_429_at is None:
        _first_429_at = now
    elif now - _first_429_at >= _PERSISTENT_429_S:
        record_failure("PUBG API rate limit", after_s=0, detail="HTTP 429 for 10+ min")


_PERSISTENT_429_S = 600
_first_429_at: float | None = None


def _pubg_ok() -> None:
    global _first_429_at
    _first_429_at = None
    record_success("PUBG API")
    record_success("PUBG API rate limit")


def pubg_wait_seconds(n: int = 0) -> int:
    wait = _blocked_until - time.monotonic()
    if n:
        wait = max(wait, _pubg_rate.delay(n))
    return max(0, math.ceil(wait))


def _headers(api_key: str) -> dict:
    return {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/vnd.api+json",
    }


async def fetch_pubg_player(nickname: str, api_key: str):
    """Return {"account_id", "nickname"}, None (not found), or PUBG_API_ERROR.
    Callers compare with `is`, so the failure path must return that exact object."""
    url = f"{PUBG_API_BASE}/players?filter[playerNames]={nickname}"
    try:
        session = _get_session()
        await _pubg_acquire()
        async with session.get(url, headers=_headers(api_key), timeout=T_NORMAL) as resp:
            if resp.status == 404:
                _pubg_ok()
                return None
            if resp.status == 429:
                _note_429(resp)
                return PUBG_API_ERROR
            if resp.status != 200:
                logger.warning("PUBG player lookup failed: %s", resp.status)
                if _is_api_outage(resp.status):
                    record_failure(
                        "PUBG API",
                        after_s=_outage_after_s(resp.status),
                        detail=f"HTTP {resp.status} (player lookup)",
                    )
                return PUBG_API_ERROR
            data = await resp.json()
            players = data.get("data", [])
            _pubg_ok()
            if not players:
                return None
            player = players[0]
            matches = player.get("relationships", {}).get("matches", {}).get("data", [])
            return {
                "account_id": player["id"],
                "nickname": player["attributes"]["name"],
                "match_ids": [m["id"] for m in matches],
            }
    except Exception as e:
        logger.warning("fetch_pubg_player error: %s %s", type(e).__name__, e)
        record_failure("PUBG API", after_s=10, detail=type(e).__name__)
        return PUBG_API_ERROR


async def _fetch_current_season(api_key: str) -> str | None:
    cached = _season_cache.get()
    if cached is not None:
        return cached
    async with _season_lock:
        cached = _season_cache.get()
        if cached is not None:
            return cached
        if time.monotonic() - _season_miss_at < _SEASON_MISS_HOLD_S:
            return _season_cache.get_stale(max_age=_SEASON_STALE_MAX_AGE_S)
        return await _fetch_current_season_inner(api_key)


async def _fetch_current_season_inner(api_key: str) -> str | None:
    url = f"{PUBG_API_BASE}/seasons"
    try:
        session = _get_session()
        await _pubg_acquire()
        async with session.get(url, headers=_headers(api_key), timeout=T_NORMAL) as resp:
            if resp.status == 429:
                _note_429(resp)
                return _season_cache.get_stale(max_age=_SEASON_STALE_MAX_AGE_S)
            if resp.status != 200:
                logger.warning("PUBG seasons fetch failed: %s", resp.status)
                if _is_api_outage(resp.status):
                    record_failure(
                        "PUBG API",
                        after_s=_outage_after_s(resp.status),
                        detail=f"HTTP {resp.status} (seasons)",
                    )
                return _season_cache.get_stale(max_age=_SEASON_STALE_MAX_AGE_S)
            data = await resp.json()
            for s in data.get("data", []):
                if s.get("attributes", {}).get("isCurrentSeason"):
                    sid = s["id"]
                    _season_cache.set(sid)
                    _pubg_ok()
                    record_success("PUBG season")
                    return sid
            logger.warning("PUBG: no current season found")
            global _season_miss_at
            _season_miss_at = time.monotonic()
            record_failure("PUBG season", after_s=10, detail="no current season in response")
            return _season_cache.get_stale(max_age=_SEASON_STALE_MAX_AGE_S)
    except Exception as e:
        logger.warning("_fetch_current_season error: %s %s", type(e).__name__, e)
        record_failure("PUBG API", after_s=10, detail=type(e).__name__)
        return _season_cache.get_stale(max_age=_SEASON_STALE_MAX_AGE_S)


async def fetch_pubg_season_stats(account_id: str, api_key: str) -> dict | None:
    season_id = await _fetch_current_season(api_key)
    if not season_id:
        return None

    normal_url = f"{PUBG_API_BASE}/players/{account_id}/seasons/{season_id}"
    ranked_url = f"{PUBG_API_BASE}/players/{account_id}/seasons/{season_id}/ranked"

    async def _get(url: str) -> dict | None:
        try:
            session = _get_session()
            await _pubg_acquire()
            async with session.get(url, headers=_headers(api_key), timeout=T_NORMAL) as resp:
                if resp.status == 404:
                    _pubg_ok()
                    return {}
                if resp.status == 429:
                    _note_429(resp)
                    return None
                if resp.status != 200:
                    logger.warning(
                        "PUBG stats fetch failed (%s): %s",
                        url.split("/")[-1],
                        resp.status,
                    )
                    if _is_api_outage(resp.status):
                        record_failure(
                            "PUBG API",
                            after_s=_outage_after_s(resp.status),
                            detail=f"HTTP {resp.status} (stats {url.split('/')[-1]})",
                        )
                    return None
                _pubg_ok()
                return await resp.json()
        except Exception as e:
            logger.warning("PUBG stats error: %s %s", type(e).__name__, e)
            record_failure("PUBG API", after_s=10, detail=type(e).__name__)
            return None

    normal_data, ranked_data = await asyncio.gather(_get(normal_url), _get(ranked_url))
    if normal_data is None or ranked_data is None:
        return None

    normal_stats = {}
    ranked_stats = {}
    if normal_data and "data" in normal_data:
        normal_stats = normal_data["data"].get("attributes", {}).get("gameModeStats", {})
    if ranked_data and "data" in ranked_data:
        ranked_stats = ranked_data["data"].get("attributes", {}).get("rankedGameModeStats", {})

    return {"normal": normal_stats, "ranked": ranked_stats, "season_id": season_id}


def get_pubg_subscribers() -> list:
    """One entry per (user, account) row: user_id, account_id, nickname, season_snapshot.
    A row with a corrupt snapshot is left out: read as empty, it would re-send reported matches."""
    with get_db() as conn:
        rows = conn.execute(
            "SELECT user_id, account_id, nickname, season_snapshot_json FROM pubg_subscribers"
        ).fetchall()
    result = []
    for row in rows:
        try:
            snapshot = json.loads(row["season_snapshot_json"])
            if not isinstance(snapshot, dict):
                raise ValueError(f"snapshot is {type(snapshot).__name__}, not a dict")
        except (TypeError, ValueError) as e:
            logger.error(
                "PUBG snapshot unreadable, subscriber skipped (uid=%s account=%s): %s",
                row["user_id"],
                row["account_id"],
                e,
            )
            continue
        result.append(
            {
                "user_id": str(row["user_id"]),
                "account_id": row["account_id"],
                "nickname": row["nickname"],
                "season_snapshot": snapshot,
            }
        )
    return result


def get_pubg_subscription(uid: int) -> dict | None:
    with get_db() as conn:
        row = conn.execute(
            "SELECT account_id, nickname FROM pubg_subscribers WHERE user_id = ?", (uid,)
        ).fetchone()
    return dict(row) if row else None


def add_pubg_subscription(uid: int, account_id: str, nickname: str) -> bool:
    with get_db() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM pubg_subscribers WHERE user_id = ?", (uid,)
        ).fetchone()[0]
        if count >= PUBG_MAX_SUBS:
            return False
        conn.execute(
            "INSERT OR IGNORE INTO pubg_subscribers"
            " (user_id, account_id, nickname, season_snapshot_json)"
            " VALUES (?, ?, ?, '{}')",
            (uid, account_id, nickname),
        )
    return True


def remove_pubg_subscription(uid: int) -> None:
    with get_db() as conn:
        conn.execute("DELETE FROM pubg_subscribers WHERE user_id = ?", (uid,))


def update_pubg_snapshot(uid: int, account_id: str, snapshot: dict) -> None:
    snapshot_json = json.dumps(snapshot, ensure_ascii=False)
    with get_db() as conn:
        conn.execute(
            "UPDATE pubg_subscribers SET season_snapshot_json = ? WHERE user_id = ? AND account_id = ?",
            (snapshot_json, uid, account_id),
        )


def is_pubg_subscriber(uid: int) -> bool:
    with get_db() as conn:
        row = conn.execute("SELECT 1 FROM pubg_subscribers WHERE user_id = ?", (uid,)).fetchone()
    return row is not None


def get_pubg_subscriptions(uid: int) -> list:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT account_id, nickname FROM pubg_subscribers WHERE user_id = ?", (uid,)
        ).fetchall()
    return [dict(r) for r in rows]


def remove_pubg_subscription_by_nickname(uid: int, nickname: str) -> None:
    with get_db() as conn:
        conn.execute(
            "DELETE FROM pubg_subscribers WHERE user_id = ? AND nickname = ?", (uid, nickname)
        )


async def fetch_pubg_recent_match_ids(
    account_id: str, api_key: str, limit: int = 10
) -> list | None:
    """None when the call failed: an empty list means the player has no matches."""
    url = f"{PUBG_API_BASE}/players/{account_id}"
    try:
        session = _get_session()
        await _pubg_acquire()
        async with session.get(url, headers=_headers(api_key), timeout=T_NORMAL) as resp:
            if resp.status == 429:
                _note_429(resp)
                return None
            if resp.status == 404:
                _pubg_ok()
                return []
            if resp.status != 200:
                logger.warning("PUBG player-by-id failed: %s", resp.status)
                if _is_api_outage(resp.status):
                    record_failure(
                        "PUBG API",
                        after_s=_outage_after_s(resp.status),
                        detail=f"HTTP {resp.status} (player-by-id)",
                    )
                return None
            data = await resp.json()
            _pubg_ok()
            matches = (
                data.get("data", {}).get("relationships", {}).get("matches", {}).get("data", [])
            )
            return [m["id"] for m in matches[:limit]]
    except Exception as e:
        logger.warning("fetch_pubg_recent_match_ids error: %s %s", type(e).__name__, e)
        record_failure("PUBG API", after_s=10, detail=type(e).__name__)
        return None


async def fetch_pubg_match_participant(match_id: str, account_id: str, api_key: str) -> dict | None:
    url = f"{PUBG_API_BASE}/matches/{match_id}"
    try:
        session = _get_session()
        async with (
            _pubg_api_sem,
            session.get(url, headers=_headers(api_key), timeout=T_NORMAL) as resp,
        ):
            if resp.status != 200:
                logger.warning(
                    "fetch_pubg_match_participant %s failed: HTTP %s", match_id[:8], resp.status
                )
                if _is_api_outage(resp.status):
                    record_failure(
                        "PUBG API",
                        after_s=_outage_after_s(resp.status),
                        detail=f"HTTP {resp.status} (match {match_id[:8]})",
                    )
                return None
            data = await resp.json()
            _pubg_ok()
            game_mode = data.get("data", {}).get("attributes", {}).get("gameMode", "")
            for item in data.get("included", []):
                if item.get("type") != "participant":
                    continue
                stats = item.get("attributes", {}).get("stats", {})
                if stats.get("playerId") == account_id:
                    missing = [
                        k for k in ("kills", "damageDealt", "winPlace") if stats.get(k) is None
                    ]
                    if missing:
                        logger.warning(
                            "PUBG match %s participant missing %s; skipped", match_id[:8], missing
                        )
                        return None
                    match_type = (
                        data.get("data", {}).get("attributes", {}).get("matchType", "official")
                    )
                    return {
                        "kills": stats["kills"],
                        "headshotKills": stats.get("headshotKills", 0),
                        "damageDealt": stats["damageDealt"],
                        "winPlace": stats["winPlace"],
                        "gameMode": game_mode,
                        "matchType": match_type,
                        "createdAt": data.get("data", {})
                        .get("attributes", {})
                        .get("createdAt", ""),
                    }
    except Exception as e:
        logger.warning(
            "fetch_pubg_match_participant error (%s): %s %s",
            match_id,
            type(e).__name__,
            e,
        )
        record_failure("PUBG API", after_s=10, detail=type(e).__name__)
    return None


async def fetch_pubg_recent_matches(account_id: str, api_key: str, limit: int = 10) -> list:
    match_ids = await fetch_pubg_recent_match_ids(account_id, api_key, limit)
    if not match_ids:
        return []
    results = await asyncio.gather(
        *[fetch_pubg_match_participant(mid, account_id, api_key) for mid in match_ids]
    )
    return [r for r in results if r is not None]


async def fetch_pubg_unreported_matches(
    account_id: str, api_key: str, cutoff: "datetime | None"
) -> tuple[list, str | None]:
    """Matches after cutoff, or the last two played days without one, and the last played MM/DD."""
    from config import KST

    match_ids = await fetch_pubg_recent_match_ids(account_id, api_key, limit=40)
    if match_ids is None:
        match_ids = await fetch_pubg_recent_match_ids(account_id, api_key, limit=40)
    if match_ids is None:
        logger.error("PUBG daily DM skipped (account=%s): match list unavailable", account_id)
        return [], None
    if not match_ids:
        logger.info("PUBG recent matches: no match IDs returned for account=%s", account_id[:8])
        return [], None

    async def _participants(ids: list) -> dict:
        found = await asyncio.gather(
            *[fetch_pubg_match_participant(mid, account_id, api_key) for mid in ids]
        )
        return dict(zip(ids, found, strict=True))

    def _parse_kst(created_at: str):
        try:
            dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            return dt.astimezone(KST)
        except Exception:
            return None

    def _is_new(kst_dt: datetime, last_day: date) -> bool:
        return kst_dt > cutoff if cutoff else kst_dt.date() >= last_day - _td(days=1)

    valid: list[tuple[datetime, dict]] = []
    last_day = None
    # IDs come newest first. Small batches keep the shared slots free for panel lookups.
    for i in range(0, len(match_ids), 10):
        results = await _participants(match_ids[i : i + 10])
        # The caller moves its cutoff past the newest match, so a failed one would never come back.
        results |= await _participants([mid for mid, r in results.items() if r is None])
        dated = [(_parse_kst(m.get("createdAt", "")), m) for m in results.values() if m]
        valid += [(kst_dt, m) for kst_dt, m in dated if kst_dt is not None]
        if valid:
            last_day = max(kst_dt for kst_dt, _ in valid).date()
            if not all(_is_new(kst_dt, last_day) for kst_dt, _ in valid):
                break
    if last_day is None:
        logger.warning(
            "PUBG recent matches: none of %d fetches was usable for account=%s",
            len(match_ids),
            account_id[:8],
        )
        return [], None
    return [m for kst_dt, m in valid if _is_new(kst_dt, last_day)], last_day.strftime("%m/%d")
