"""ESPN South Korea NT lineup and live key events (unofficial site API, measured 2026-11-14).
Endpoints: teams/451/schedule[?fixture=true], {league}/summary?event={id}. Self-check label: "KOR lineup"."""

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from config import KOR_NT_ESPN_ID
from utils.cache import TTLKeyCache
from utils.fotmob import ko_team_name
from utils.http_session import T_FAST, T_NORMAL, get_session

logger = logging.getLogger(__name__)

_BASE = "https://site.api.espn.com/apis/site/v2/sports/soccer"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
_EVENT_TOLERANCE = timedelta(hours=3)

_schedule_cache = TTLKeyCache(default_ttl=1800)

# ESPN league.name substring -> i18n key; qualifiers before their finals ("World Cup Qualifying - AFC").
_COMP_KEYS = (
    ("Friendly", "kor_comp_friendly"),
    ("World Cup Qualifying", "kor_comp_wc_qual"),
    ("World Cup", "kor_comp_wc"),
    ("Asian Cup Qualifying", "kor_comp_ac_qual"),
    ("Asian Cup", "kor_comp_ac"),
    ("EAFF", "kor_comp_eaff"),
)


def ko_competition(name: str) -> str:
    """Korean competition name for an ESPN league name; the input when unknown."""
    from utils.i18n import t as _t

    for needle, key in _COMP_KEYS:
        if needle in name:
            return _t(key)
    return name


# type.type -> normalized kind; a second yellow is told apart by type.text.
_KINDS = {
    "goal": "goal",
    "own-goal": "own_goal",
    "penalty---scored": "penalty",
    "penalty-scored": "penalty",
    "yellow-card": "yellow",
    "red-card": "red",
    "substitution": "sub",
}
_GOAL_KINDS = ("goal", "penalty", "own_goal")
_logged_unknown: set[str] = set()

_KO_NAMES_PATH = Path(__file__).with_name("kor_nt_names_espn.json")
_ko_names: dict[str, str] | None = None
_ko_names_mtime: float | None = None
# ("espn:<athlete id>", English name) of Korea players shown without a Korean name.
_missing_ko: set[tuple[str, str]] = set()


def ko_name_espn(athlete_id, fallback: str) -> str:
    """Korean name for a Korea NT player by ESPN athlete id (utils/kor_nt_names_espn.json)."""
    global _ko_names, _ko_names_mtime
    try:
        mtime = _KO_NAMES_PATH.stat().st_mtime
        if _ko_names is None or mtime != _ko_names_mtime:
            data = json.loads(_KO_NAMES_PATH.read_text(encoding="utf-8"))
            _ko_names = data if isinstance(data, dict) else {}
            _ko_names_mtime = mtime
    except (OSError, ValueError) as e:
        logger.warning("kor_nt_names_espn.json unreadable: %s %s", type(e).__name__, e)
        return fallback  # not cached: the next call retries the file
    name = _ko_names.get(str(athlete_id))
    if name:
        return name
    if athlete_id is not None:
        _missing_ko.add((f"espn:{athlete_id}", fallback))
    return fallback


def pop_missing_espn_names() -> set[tuple[str, str]]:
    """Korea players rendered in English since the last call, ids prefixed "espn:"."""
    out = set(_missing_ko)
    _missing_ko.clear()
    return out


async def find_espn_event(kickoff_kst: datetime) -> tuple[str, str] | None:
    """(event id, league slug) of the Korea fixture within 3 h of *kickoff_kst*; None when absent."""
    data = _schedule_cache.get("kor")
    if data is None:
        try:
            url = f"{_BASE}/all/teams/{KOR_NT_ESPN_ID}/schedule?fixture=true"
            async with get_session().get(url, headers=_HEADERS, timeout=T_NORMAL) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
        except Exception as e:
            logger.warning("espn kor schedule failed: %s %s", type(e).__name__, e)
            return None
        _schedule_cache.set("kor", data)
    for ev in (data or {}).get("events") or []:
        try:
            when = datetime.fromisoformat(ev["date"].replace("Z", "+00:00"))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if abs(when - kickoff_kst) <= _EVENT_TOLERANCE:
                return str(ev["id"]), ev["league"]["slug"]
        except (KeyError, TypeError, ValueError):
            continue
    return None


async def fetch_kor_results() -> list[dict] | None:
    """Past Korea events (id, date, league.slug), newest first, cached 30 min; None on failure."""
    data = _schedule_cache.get("kor_results")
    if data is None:
        try:
            url = f"{_BASE}/all/teams/{KOR_NT_ESPN_ID}/schedule"
            async with get_session().get(url, headers=_HEADERS, timeout=T_NORMAL) as r:
                r.raise_for_status()
                data = await r.json(content_type=None)
        except Exception as e:
            logger.warning("espn kor results failed: %s %s", type(e).__name__, e)
            return None
        _schedule_cache.set("kor_results", data)
    events = (data or {}).get("events") if isinstance(data, dict) else None
    return events if isinstance(events, list) else []


async def fetch_espn_summary(event_id: str, league: str) -> dict | None:
    """Live ESPN match summary, uncached; None on any failure."""
    try:
        url = f"{_BASE}/{league}/summary?event={event_id}"
        async with get_session().get(url, headers=_HEADERS, timeout=T_FAST) as r:
            r.raise_for_status()
            data = await r.json(content_type=None)
        return data if isinstance(data, dict) else None
    except Exception as e:
        logger.warning("espn kor summary failed: %s %s", type(e).__name__, e)
        return None


def _competitors(summary: dict) -> dict[str, dict]:
    comp = summary["header"]["competitions"][0]
    return {c["homeAway"]: c for c in comp["competitors"]}


def _is_kor(team: dict | None) -> bool:
    return str((team or {}).get("id")) == str(KOR_NT_ESPN_ID)


def score_line(summary: dict, events: list[dict] | None = None) -> str:
    """'{home} {hs} - {as} {away}', Korean names; a side's score is at least its parsed goals."""
    try:
        sides = _competitors(summary)
        parts, scores = [], []
        for key in ("home", "away"):
            team = sides[key]["team"]
            parts.append(ko_team_name(team["displayName"]))
            side = "kor" if _is_kor(team) else "opp"
            goals = sum(1 for e in events or [] if e["side"] == side and e["kind"] in _GOAL_KINDS)
            scores.append(max(int(sides[key]["score"]), goals))
        return f"{parts[0]} {scores[0]} - {scores[1]} {parts[1]}"
    except (KeyError, TypeError, IndexError, ValueError):
        return ""


def parse_espn_lineup(summary: dict) -> dict | None:
    """Both XIs as {"league", "sides": [home, away]}; None unless each roster has 11 starters."""
    try:
        sides = []
        for ros in sorted(summary["rosters"], key=lambda r: r["homeAway"] != "home"):
            kor = _is_kor(ros["team"])
            starters, bench = [], []
            for p in ros["roster"]:
                name = p["athlete"]["displayName"]
                shown = ko_name_espn(p["athlete"].get("id"), name) if kor else name
                row = {"jersey": str(p.get("jersey") or ""), "name": shown}
                if p.get("starter"):
                    row["place"] = int(p.get("formationPlace") or 99)
                    starters.append(row)
                else:
                    bench.append(row)
            if len(starters) != 11:
                return None
            starters.sort(key=lambda r: r["place"])
            sides.append(
                {
                    "team": ros["team"]["displayName"],
                    "formation": ros.get("formation") or "",
                    "is_kor": kor,
                    "starters": starters,
                    "bench": bench if kor else [],
                }
            )
        if len(sides) != 2:
            return None
        league = (summary.get("header") or {}).get("league") or {}
        return {"league": ko_competition(league.get("name") or ""), "sides": sides}
    except (KeyError, TypeError, ValueError):
        return None


def parse_espn_events(summary: dict) -> list[dict]:
    """Key events as {id, kind, side, minute, player, assist, off}; unsupported types are skipped."""
    out = []
    for ev in summary.get("keyEvents") or []:
        try:
            if (ev.get("period") or {}).get("number", 0) >= 5:
                continue  # penalty shootout
            etype = ev["type"]["type"]
            # Goals come refined by technique ("goal---header", 2026-11-14 KSA-KOR 59').
            kind = _KINDS.get(etype) or ("goal" if etype.startswith("goal---") else None)
            if kind is None:
                if (
                    etype not in ("kickoff", "halftime")
                    and not etype.startswith(("start", "end"))
                    and etype not in _logged_unknown
                ):
                    _logged_unknown.add(etype)
                    logger.info("espn kor: unhandled key event type %r", etype)
                continue
            if kind == "red" and "second yellow" in (ev["type"].get("text") or "").lower():
                kind = "second_yellow"
            # Own goals are assumed filed under the benefiting side (unverified).
            side = "kor" if _is_kor(ev.get("team")) else "opp"
            athletes = [p.get("athlete") or {} for p in ev.get("participants") or []]
            names = [a.get("displayName", "") for a in athletes] + ["", ""]
            player_raw = names[0]
            # The scorer of an own goal plays for the side the event is not filed under.
            if (side == "kor") != (kind == "own_goal"):
                names = [
                    ko_name_espn(a.get("id"), n) if n else n
                    for a, n in zip(athletes + [{}, {}], names, strict=True)
                ]
            if kind == "sub":
                player, assist, off = names[0], "", names[1]
            elif kind in ("goal", "penalty"):
                player, assist, off = names[0], names[1], ""
            else:
                player, assist, off = names[0], "", ""
            # "45'+1'" -> "45+1": every apostrophe goes, the formatter adds one back.
            minute = (ev.get("clock") or {}).get("displayValue", "").replace("'", "")
            out.append(
                {
                    "id": str(ev["id"]),
                    "kind": kind,
                    "side": side,
                    "minute": minute,
                    "player": player,
                    "player_raw": player_raw,
                    "assist": assist,
                    "off": off,
                }
            )
        except (KeyError, TypeError, AttributeError):
            continue
    return out


def parse_espn_result(summary: dict) -> dict | None:
    """Finished-match summary for format_fotmob_result_card; None unless completed; no shootout kicks."""
    try:
        comp = summary["header"]["competitions"][0]
        status = comp["status"]["type"]
        if not status.get("completed"):
            return None
        sides = _competitors(summary)
        home, away = sides["home"], sides["away"]
        hs, as_ = int(home["score"]), int(away["score"])
        state = str(status.get("name") or "").upper()
        short = "Pen" if "PEN" in state else ("AET" if "AET" in state else "")
        # shootoutScore is a float (4.0) and only on shootout matches (2022 WC final, 633850).
        pens = None
        if short == "Pen":
            pens = (int(float(home["shootoutScore"])), int(float(away["shootoutScore"])))
        league = ko_competition((summary["header"].get("league") or {}).get("name") or "")
        home_kor = _is_kor(home["team"])
        goals = [
            {
                "home": (e["side"] == "kor") == home_kor,
                "name": e["player"],
                "minute": e["minute"],
                "own": e["kind"] == "own_goal",
            }
            for e in parse_espn_events(summary)
            if e["kind"] in _GOAL_KINDS
        ]
        return {
            "home": str(home["team"]["displayName"]),
            "away": str(away["team"]["displayName"]),
            "home_id": int(home["team"]["id"]),
            "away_id": int(away["team"]["id"]),
            "hs": hs,
            "as": as_,
            "short": short,
            "pens": pens,
            "comp": str(league),
            "goals": goals,
        }
    except (KeyError, TypeError, IndexError, ValueError, AttributeError):
        return None
