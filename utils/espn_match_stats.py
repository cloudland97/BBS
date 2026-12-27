import logging
from datetime import datetime, timezone

from utils.cache import SingleFlight, TTLKeyCache
from utils.http_session import T_NORMAL, get_session

logger = logging.getLogger(__name__)

_ESPN_PL_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"
_stats_cache = TTLKeyCache(default_ttl=600)
_stats_flight = SingleFlight()


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _stat_map(rows) -> dict[str, float]:
    return {r.get("name"): _num(r.get("value", r.get("displayValue"))) for r in rows or []}


def _players(roster_entry: dict) -> list[dict]:
    out = []
    for p in (roster_entry or {}).get("roster") or []:
        st = _stat_map(p.get("stats"))
        if st.get("appearances", 0) < 1:
            continue
        out.append(
            {
                "name": (p.get("athlete") or {}).get("displayName") or "?",
                "goals": int(st.get("totalGoals", 0)),
                "assists": int(st.get("goalAssists", 0)),
                "sot": int(st.get("shotsOnTarget", 0)),
                "saves": int(st.get("saves", 0)),
                "yellow": int(st.get("yellowCards", 0)),
                "red": int(st.get("redCards", 0)),
            }
        )
    return out


def parse_espn_match_stats(summary: dict) -> dict | None:
    boxes = (summary.get("boxscore") or {}).get("teams") or []
    rosters = summary.get("rosters") or []
    names = [(b.get("team") or {}).get("displayName", "") for b in boxes] or [
        (r.get("team") or {}).get("displayName", "") for r in rosters
    ]
    names.sort(key=lambda n: "Tottenham" not in n)
    stat_by = {
        (b.get("team") or {}).get("displayName", ""): _stat_map(b.get("statistics")) for b in boxes
    }
    roster_by = {(r.get("team") or {}).get("displayName", ""): r for r in rosters}
    both_poss = len(stat_by) == 2 and all("possessionPct" in m for m in stat_by.values())
    sides = []
    for name in names[:2]:
        st = stat_by.get(name, {})
        team = (
            {
                "poss": st["possessionPct"],
                "shots": st.get("totalShots", 0),
                "sot": st.get("shotsOnTarget", 0),
            }
            if both_poss
            else None
        )
        players = _players(roster_by.get(name))
        if team or players:
            sides.append({"name": name, "team": team, "players": players})
    return {"sides": sides} if sides else None


async def _get_json(url: str) -> dict:
    async with get_session().get(url, timeout=T_NORMAL) as r:
        r.raise_for_status()
        return await r.json(content_type=None)


async def _find_spurs_event(day: str) -> dict | None:
    board = await _get_json(f"{_ESPN_PL_URL}/scoreboard?dates={day}")
    for ev in board.get("events") or []:
        comps = ev["competitions"][0]["competitors"]
        if any("Tottenham" in c["team"]["displayName"] for c in comps):
            return ev
    return None


async def _fetch_event_stats(event_id: str) -> dict | None:
    cached = _stats_cache.get(event_id)
    if cached is not None:
        return cached["v"]
    summary = await _get_json(f"{_ESPN_PL_URL}/summary?event={event_id}")
    result = parse_espn_match_stats(summary)
    _stats_cache.set(event_id, {"v": result})
    return result


async def fetch_espn_match_stats(kickoff: datetime) -> dict | None:
    day = kickoff.astimezone(timezone.utc).strftime("%Y%m%d")
    try:
        ev = await _find_spurs_event(day)
        if ev is not None:
            event_id = str(ev["id"])
            return await _stats_flight.run(event_id, lambda: _fetch_event_stats(event_id))
    except Exception as e:
        logger.warning("espn match stats failed: %s", type(e).__name__)
    return None


# UK/US-licensed books whose name may appear in a DM; for anything else (offshore books, renamed keys)
# the odds line is dropped, so a partner change can never surface an offshore brand.
_LICENSED_BOOKS = (
    ("bet365", "bet365"),
    ("betfair", "Betfair"),
    ("william hill", "William Hill"),
    ("williamhill", "William Hill"),
    ("sky bet", "Sky Bet"),
    ("skybet", "Sky Bet"),
    ("sky_bet", "Sky Bet"),
    ("paddy power", "Paddy Power"),
    ("paddypower", "Paddy Power"),
    ("betfred", "Betfred"),
    ("ladbrokes", "Ladbrokes"),
    ("coral", "Coral"),
    ("draftkings", "DraftKings"),
    ("fanduel", "FanDuel"),
    ("betmgm", "BetMGM"),
    ("caesars", "Caesars"),
    ("espn bet", "ESPN BET"),
)


def licensed_book_name(raw: str) -> str | None:
    low = raw.split("_")[0].strip().lower() if "sky_bet" not in raw.lower() else "sky bet"
    return next((n for key, n in _LICENSED_BOOKS if low == key or low.startswith(key + " ")), None)


def implied_pct(odds) -> tuple[int, int, int] | None:
    try:
        inv = [1 / float(o) for o in odds]
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if len(inv) != 3:
        return None
    raw = [x / sum(inv) * 100 for x in inv]
    out = [int(r) for r in raw]
    for i in sorted(range(3), key=lambda i: raw[i] - out[i], reverse=True)[: 100 - sum(out)]:
        out[i] += 1
    return out[0], out[1], out[2]


_espn_odds_cache = TTLKeyCache(default_ttl=1800)


def _american_to_decimal(ml) -> float:
    ml = float(ml)
    return 1 + ml / 100 if ml > 0 else 1 + 100 / -ml


async def fetch_espn_pickcenter(kickoff: datetime) -> dict | None:
    day = kickoff.astimezone(timezone.utc).strftime("%Y%m%d")
    cached = _espn_odds_cache.get(day)
    if cached is not None:
        return cached["v"]
    result = None
    try:
        ev = await _find_spurs_event(day)
        pick = None
        if ev is not None:
            comps = ev["competitions"][0]["competitors"]
            sides = {c["homeAway"]: c["team"]["displayName"] for c in comps}
            summary = await _get_json(f"{_ESPN_PL_URL}/summary?event={ev['id']}")
            pick = (summary.get("pickcenter") or [None])[0]
        if pick:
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
    except Exception as e:
        logger.warning("espn pickcenter failed: %s %s", type(e).__name__, e)
        return None
    _espn_odds_cache.set(day, {"v": result})
    return result
