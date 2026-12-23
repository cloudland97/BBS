import logging
from datetime import datetime, timezone

from utils.cache import SingleFlight, TTLKeyCache
from utils.cards import heading
from utils.fotmob import ko_player_name, ko_team_name
from utils.http_session import T_NORMAL, get_session
from utils.i18n import t as _t

logger = logging.getLogger(__name__)

_ESPN_PL_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer/eng.1"
_stats_cache = TTLKeyCache(default_ttl=600)
_stats_flight = SingleFlight()
_MAX_PLAYER_LINES = 11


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
    """Per-team stats (Spurs first) from an ESPN eng.1 summary; None when nothing usable."""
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


async def _fetch_event_stats(event_id: str) -> dict | None:
    cached = _stats_cache.get(event_id)
    if cached is not None:
        return cached["v"]
    summary = await _get_json(f"{_ESPN_PL_URL}/summary?event={event_id}")
    result = parse_espn_match_stats(summary)
    _stats_cache.set(event_id, {"v": result})
    return result


async def fetch_espn_match_stats(kickoff: datetime) -> dict | None:
    """Spurs PL post-match stats from ESPN (team + players); None when absent or on any failure."""
    day = kickoff.astimezone(timezone.utc).strftime("%Y%m%d")
    try:
        board = await _get_json(f"{_ESPN_PL_URL}/scoreboard?dates={day}")
        for ev in board.get("events") or []:
            comps = ev["competitions"][0]["competitors"]
            if any("Tottenham" in c["team"]["displayName"] for c in comps):
                event_id = str(ev["id"])
                return await _stats_flight.run(event_id, lambda: _fetch_event_stats(event_id))
    except Exception as e:
        logger.warning("espn match stats failed: %s", type(e).__name__)
    return None


def _side_section(side: dict) -> str | None:
    lines = []
    team = side.get("team")
    if team:
        lines.append(
            _t("result_side_team_stats").format(
                poss=round(team["poss"]), shots=round(team["shots"]), sot=round(team["sot"])
            )
        )
    shown = [
        p
        for p in side.get("players") or []
        if any(p[k] > 0 for k in ("goals", "assists", "sot", "saves", "yellow", "red"))
    ]
    shown.sort(key=lambda p: (-p["goals"], -p["assists"], -p["sot"]))
    for p in shown[:_MAX_PLAYER_LINES]:
        parts = [ko_player_name(p["name"])]
        for key, label in (
            ("goals", "stat_goal"),
            ("assists", "stat_assist"),
            ("sot", "stat_sot"),
            ("saves", "stat_save"),
        ):
            if p[key] > 0:
                parts.append(f"{_t(label)} {p[key]}")
        tail = "🟨" * min(p["yellow"], 2) + "🟥" * min(p["red"], 1)
        lines.append(" · ".join(parts) + (f" {tail}" if tail else ""))
    if not lines:
        return None
    title = _t("result_side_stats_title").format(team=ko_team_name(side["name"]))
    return heading(title) + "\n" + "\n".join(lines)


def format_match_stats_sections(stats: dict | None) -> list[str]:
    """Card sections, one per team (Spurs first), for stats from fetch_espn_match_stats."""
    if not stats:
        return []
    return [sec for side in stats.get("sides") or [] if (sec := _side_section(side))]
