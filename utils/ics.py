import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiohttp
from icalendar import Calendar

from config import ICS_CACHE_TTL, KOR_NT_ICS_URL, KST
from utils.cache import SingleFlight, TTLKeyCache
from utils.http_session import T_NORMAL
from utils.tasks import fire_and_forget

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)

_ics_cache = TTLKeyCache(default_ttl=ICS_CACHE_TTL)
_ics_flight = SingleFlight()
# url -> (monotonic time, bytes) of the last fetch with timed events; served when a fetch fails.
_ics_last_good: dict[str, tuple[float, bytes]] = {}
_ICS_LAST_GOOD_MAX_AGE = 24 * 3600
# The full ICS calendar body is larger than the other calls here, so it gets
# more time than T_NORMAL.
_ICS_TIMEOUT = aiohttp.ClientTimeout(total=40)
# Parsed-event memo keyed by payload hash. Bounded: a feed that stamps a generation
# time on every export would otherwise add an entry per fetch, forever.
_ICS_PARSED_MAX = 32
_ics_parsed_cache: dict[int, list] = {}  # {hash(bytes): parsed_events}

_TEAM_SHORT = {
    "atletico madrid": "Atletico",
    "manchester city": "Man City",
    "manchester united": "Man Utd",
    "newcastle united": "Newcastle",
    "nottingham forest": "Nott'm F",
    "west ham united": "West Ham",
    "sheffield united": "Sheffield",
    "brighton & hove albion": "Brighton",
    "brighton and hove albion": "Brighton",
    "wolverhampton wanderers": "Wolves",
    "bayer leverkusen": "Leverkusen",
    "borussia dortmund": "Dortmund",
    "real madrid": "R. Madrid",
    "barcelona": "Barcelona",
    "inter milan": "Inter",
    "ac milan": "AC Milan",
    "paris saint-germain": "PSG",
    "paris saint germain": "PSG",
}


async def fetch_ics_bytes(url: str, session: aiohttp.ClientSession | None = None) -> bytes:
    from utils.http_session import get_session

    s = session or get_session()
    async with s.get(url, timeout=_ICS_TIMEOUT) as r:
        r.raise_for_status()
        return await r.read()


async def fetch_ics_bytes_cached(url: str, *, max_stale_s: float | None = None) -> bytes:
    """ICS bytes within the TTL; max_stale_s serves the last good copy up to that old and refreshes in the background."""
    cached = _ics_cache.get(url)
    if cached is not None:
        return cached
    if max_stale_s is not None:
        last = _ics_last_good.get(url)
        if last is not None and time.monotonic() - last[0] <= max_stale_s:
            fire_and_forget(_ics_flight.run(url, lambda: _fetch_ics_uncached(url)), "ics_refresh")
            return last[1]
    return await _fetch_ics_uncached(url)


async def _fetch_ics_uncached(url: str) -> bytes:
    from utils.failure_alert import record_failure, record_success

    # Label by calendar, not by full URL: the URLs come from env and one of them
    # is a private subscription link.
    if "f1" in url.lower():
        label = "F1 calendar (ICS)"
    elif url == KOR_NT_ICS_URL:
        label = "KOR calendar (ICS)"
    else:
        label = "Spurs calendar (ICS)"
    try:
        data = await fetch_ics_bytes(url)
    except Exception as e:
        # Two polls' span: these are polled often, so a single blip resets on the
        # next success and only a real outage escalates.
        # Build detail from the exception type + HTTP status only, never str(e):
        # ClientResponseError stringifies the full request URL, and one of the
        # ICS URLs is a private subscription link.
        status = getattr(e, "status", "")
        detail = f"{type(e).__name__} {status}".strip() if status else type(e).__name__
        record_failure(label, after_s=2 * 5 * 60, detail=detail[:120])
        last = _ics_last_good.get(url)
        if last is not None and time.monotonic() - last[0] <= _ICS_LAST_GOOD_MAX_AGE:
            logger.warning("%s fetch failed (%s), serving last good copy", label, detail)
            return last[1]
        raise
    # Both feeds keep past events (measured 2026-11-02: Spurs back to July, F1 about
    # five weeks), so a 200 with no timed VEVENT is a broken body, never a quiet day.
    try:
        timed = len(parse_events(data))
    except Exception as e:
        timed, detail = 0, f"unparseable: {type(e).__name__}"
    else:
        detail = "0 timed VEVENTs"
    if timed:
        record_success(label)
        _ics_last_good[url] = (time.monotonic(), data)
    else:
        record_failure(label, after_s=5 * 60, detail=detail)
    _ics_cache.set(url, data)
    return data


def parse_events(ics_bytes: bytes) -> list:
    cache_key = hash(ics_bytes)
    if cache_key in _ics_parsed_cache:
        return _ics_parsed_cache[cache_key]
    cal = Calendar.from_ical(ics_bytes)
    events = []
    for c in cal.walk():
        if c.name != "VEVENT":
            continue
        summary = str(c.get("SUMMARY", "")).strip()
        if str(c.get("STATUS", "")).strip().upper() == "CANCELLED":
            continue
        uid = str(c.get("UID", "")).strip() or summary
        dtstart = c.get("DTSTART")
        if not dtstart:
            continue
        start = dtstart.dt
        if not isinstance(start, datetime):
            continue
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        events.append(
            {
                "uid": uid,
                "summary": summary,
                "start_kst": start.astimezone(KST),
                "location": str(c.get("LOCATION", "")).strip(),
            }
        )
    if len(_ics_parsed_cache) >= _ICS_PARSED_MAX:
        # Simple FIFO eviction: only a couple of calendars are ever live, so the
        # cap exists to survive a churning payload, not to be a smart cache.
        _ics_parsed_cache.pop(next(iter(_ics_parsed_cache)), None)
    _ics_parsed_cache[cache_key] = events
    return events


def find_next_n_events(events, n: int = 3) -> list:
    now = datetime.now(KST)
    future = sorted([e for e in events if e["start_kst"] > now], key=lambda x: x["start_kst"])
    return future[:n]


def find_next_event(events) -> dict | None:
    future = find_next_n_events(events, 1)
    return future[0] if future else None


def _earliest_in_window(events, ahead_min: int) -> dict | None:
    """Earliest event with kickoff from 150min ago (full match length) to *ahead_min* ahead."""
    now = datetime.now(KST)
    window_start = now - timedelta(minutes=150)
    window_end = now + timedelta(minutes=ahead_min)
    candidates = sorted(
        [e for e in events if window_start <= e["start_kst"] <= window_end],
        key=lambda x: x["start_kst"],
    )
    return candidates[0] if candidates else None


def find_lineup_window_match(events) -> dict | None:
    """Lineup loop: return match within kickoff -90min ~ +150min.
    150min covers: regular time (90) + half-time (15) + extra time (30) + penalties (15)."""
    return _earliest_in_window(events, 90)


def find_recent_spurs_match(events, hours: int = 3) -> dict | None:
    """Return a match whose kickoff has passed but is within the last *hours*.
    A tie decided in extra time only settles around kickoff+3h, so result_loop
    passes a wider window than the default."""
    now = datetime.now(KST)
    window = now - timedelta(hours=hours)
    recent = sorted(
        [e for e in events if window <= e["start_kst"] <= now],
        key=lambda x: x["start_kst"],
        reverse=True,
    )
    return recent[0] if recent else None


def find_live_match(events) -> dict | None:
    """Live score loop: return match within kickoff -5min ~ +150min."""
    return _earliest_in_window(events, 5)


# (summary needles, i18n key, short-form literal or None); first match wins.
_F1_SESSIONS = (
    (("sprint shootout", "sprint qualifying", "sprint qualification"), "f1_sprint_q", None),
    (("sprint",), "f1_sprint", None),
    (("practice 1", "fp1"), "f1_practice_1", "FP1"),
    (("practice 2", "fp2"), "f1_practice_2", "FP2"),
    (("practice 3", "fp3"), "f1_practice_3", "FP3"),
    (("qualifying", "qualify"), "f1_quali", None),
    (("race",), "f1_race", None),
)


def _f1_match(summary: str) -> tuple | None:
    s = summary.lower()
    return next((row for row in _F1_SESSIONS if any(n in s for n in row[0])), None)


def f1_session_label(summary: str) -> str:
    from utils.i18n import t as _t

    row = _f1_match(summary)
    return f"🏎 F1 {_t(row[1])}" if row else "🏎 F1"


def f1_session_short(summary: str) -> str:
    from utils.i18n import t as _t

    row = _f1_match(summary)
    if row:
        return row[2] or _t(row[1])
    return summary.split(" - ")[-1].strip() if " - " in summary else summary


def f1_is_race(summary: str) -> bool:
    """True when *summary* is the Grand Prix race session (sprint excluded)."""
    row = _f1_match(summary)
    return bool(row) and row[1] == "f1_race"


def f1_gp_name(summary: str) -> str:
    if " - " in summary:
        return summary.split(" - ")[0].strip()
    return summary


def find_next_gp_sessions(events) -> tuple[str, list] | tuple[None, None]:
    from config import F1_SKIP_GPS

    now = datetime.now(KST)
    groups: dict[str, list] = {}
    for ev in events:
        gp = f1_gp_name(ev["summary"])
        if any(skip.lower() in gp.lower() for skip in F1_SKIP_GPS):
            continue
        groups.setdefault(gp, []).append(ev)

    upcoming: dict[str, list] = {}
    for gp, sessions in groups.items():
        future = [s for s in sessions if s["start_kst"] > now - timedelta(hours=3)]
        if future:
            # The feed spans seasons, so one GP name also matches next year's weekend;
            # keep only sessions of the weekend around the next upcoming session.
            anchor = min(s["start_kst"] for s in future)
            weekend = [s for s in sessions if abs(s["start_kst"] - anchor) <= timedelta(days=4)]
            upcoming[gp] = sorted(weekend, key=lambda x: x["start_kst"])

    if not upcoming:
        return None, None

    def earliest(gp):
        return min(
            s["start_kst"] for s in upcoming[gp] if s["start_kst"] > now - timedelta(hours=3)
        )

    return min(upcoming, key=earliest), upcoming[min(upcoming, key=earliest)]


def _shorten_team(name: str) -> str:
    return _TEAM_SHORT.get(name.lower(), name)


def extract_opponent(summary: str, team_kw: tuple[str, ...] = ("tottenham", "spurs")) -> str:
    clean = summary.strip().lstrip("⚽️🏆🎯🏴󠁧󠁢󠁥󠁮󠁧󠁿 ")
    for sep in [" vs ", " v ", " VS ", " V ", " - "]:
        if sep in clean:
            parts = clean.split(sep, 1)
            left, right = parts[0].strip(), parts[1].strip()
            opp = right if any(k in left.lower() for k in team_kw) else left
            return _shorten_team(opp)
    return _shorten_team(clean)


_MATCH_SPLIT = re.compile(r"\s+-\s+")
_SIDE = re.compile(r"^(\W*)(.*?)\s*(\(\d+\s*-\s*\d+\))?\s*$")


def ko_match_title(summary: str) -> str:
    """Football ICS summary with each side mapped through ko_team_name; flags and a trailing
    score kept. Anything that is not exactly "home - away" comes back unchanged."""
    from utils.fotmob import ko_team_name

    sides = _MATCH_SPLIT.split(summary.strip())
    if len(sides) != 2:
        return summary
    out = []
    for side in sides:
        mark, name, score = _SIDE.match(side).groups()
        out.append(" ".join(p for p in (mark.strip(), ko_team_name(name), score) if p))
    return " - ".join(out)


_LEAD_MARK = re.compile(r"^[^\w(]+")


def plain_match_title(summary: str) -> str:
    """ko_match_title without the per-side flags/emoji, so both sides read alike."""
    title = ko_match_title(_LEAD_MARK.sub("", summary))
    return " - ".join(_LEAD_MARK.sub("", side) for side in _MATCH_SPLIT.split(title))


def venue_line(match: str, location: str) -> str:
    """Stadium plus the listed home side; FotMob lists the nominal home first even at neutral venues."""
    from utils.i18n import t as _t

    if not location:
        return ""
    parts = [p.strip() for p in location.split(",") if p.strip()]
    venue = parts[0] if len(parts) == 1 else f"{parts[0]}, {parts[-1]}"
    sides = _MATCH_SPLIT.split(match)
    if len(sides) != 2:
        return f"\U0001f3df {venue}"
    home = re.sub(r"^\W+", "", sides[0]).strip()
    return f"\U0001f3df {venue} · " + _t("venue_home").format(team=home)


def notify_card(prefix: str, title: str, ev, sections: list[str], accent: int) -> "Card":
    """Pre-start DM card (D-1 / M-30 / M-10); *title* is the F1 session label or empty."""
    from utils.cards import Card
    from utils.i18n import t as _t, weekday_ko

    start = ev["start_kst"]
    when = start.strftime(f"%m/%d ({weekday_ko(start)}) %H:%M")
    match = re.sub(r"^\W+", "", ev["summary"])
    if title and _f1_match(match):
        # The title already names the series and the session; keep only the GP name.
        match = f1_gp_name(match).removeprefix("F1 ").strip()
    elif not title:
        match = plain_match_title(match)
    head = f"**{title}**\n{match}" if title else f"**{match}**"
    if not title and (venue := venue_line(match, ev.get("location", ""))):
        head += f"\n{venue}"
    return Card(
        accent=accent,
        title=prefix,
        subtitle=f"{_t('kickoff')} {when} KST",
        sections=[head, *sections],
        summary=" · ".join([prefix, *([title] if title else []), match, when]),
    )


def bbf1_card(gp_name: str, sessions: list, standings: list[str]) -> "Card":
    """/bbs F1 button card: next GP session times, then the standings sections."""
    from utils.cards import ACCENT_F1, Card, heading
    from utils.i18n import t as _t, weekday_ko

    lines = [heading(_t("card_f1_sched"))]
    now = datetime.now(KST)
    for ev in sessions:
        t = ev["start_kst"].strftime(f"%m/%d ({weekday_ko(ev['start_kst'])}) %H:%M")
        line = f"{f1_session_short(ev['summary'])} {t}"
        # Three hours is the race's red-flag cap, so a struck line is surely over.
        done = ev["start_kst"] + timedelta(hours=3) < now
        lines.append(f"~~{line}~~" if done else f"**{line}**")
    return Card(ACCENT_F1, f"\U0001f3ce {gp_name}", "KST", ["\n".join(lines), *standings])


_standings_cache = TTLKeyCache(default_ttl=3600)
_standings_flight = SingleFlight()
# season -> (monotonic, result); a week's bound keeps a new season from showing last season's table.
_standings_last_good: dict[str, tuple[float, tuple]] = {}
_LAST_GOOD_MAX_AGE_S = 7 * 86400

# `current/` lists the upcoming round before it is raced (2026-11-08: round 20 with
# round-19 points plus a 0-point entrant); `current/last/` is the last raced round.
_JOLPICA_DRIVER_URL = "https://api.jolpi.ca/ergast/f1/{season}/last/driverStandings.json"
_JOLPICA_CONSTRUCTOR_URL = "https://api.jolpi.ca/ergast/f1/{season}/last/constructorStandings.json"


# season -> error of the last uncached fetch (None = ok); the standings loop alerts off it.
_standings_error: dict[str, str | None] = {}


def standings_fetch_error(season: str = "current") -> str | None:
    return _standings_error.get(season)


async def fetch_f1_standings(
    session: aiohttp.ClientSession, season: str = "current", *, max_stale_s: float | None = None
) -> tuple:
    """Jolpica standings of *season* ("current" or a year): (drivers, constructors, round_no, season_year).
    ([], [], None, None) on failure or an empty season (the latter cached briefly). max_stale_s: past
    the TTL, serve the last good result up to that old and refresh in the background."""
    cached = _standings_cache.get(season)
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


async def _fetch_f1_standings_uncached(session: aiohttp.ClientSession, season: str) -> tuple | None:
    """Result tuple, or None when the fetch or parse failed."""

    async def _get_json(url: str):
        async with session.get(url, timeout=T_NORMAL) as r:
            r.raise_for_status()
            return await r.json(content_type=None)

    try:
        driver_json, constructor_json = await asyncio.gather(
            _get_json(_JOLPICA_DRIVER_URL.format(season=season)),
            _get_json(_JOLPICA_CONSTRUCTOR_URL.format(season=season)),
        )
    except Exception as _e:
        import logging as _logging

        _logging.getLogger(__name__).warning(
            "fetch_f1_standings failed: %s %s", type(_e).__name__, _e
        )
        _standings_error[season] = f"{type(_e).__name__}: {_e}"
        return None

    try:
        standings_lists = driver_json["MRData"]["StandingsTable"]["StandingsLists"]
        if not standings_lists:
            empty = ([], [], None, None)
            _standings_cache.set(season, empty, ttl=600)
            _standings_error[season] = None
            return empty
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

_PODIUM_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


async def fetch_f1_last_result(session: aiohttp.ClientSession) -> dict | None:
    """Latest race from Jolpica /current/last/results.json, or None on failure.
    Keys: season, round, raceName, date, results (every entry, API order)."""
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
            "date": race.get("date", ""),  # "YYYY-MM-DD" for stale guard
            "time": race.get("time", ""),  # "HH:MM:SSZ" race start (UTC)
            "results": race.get("Results", []),
        }
    except (KeyError, IndexError, TypeError):
        return None


def format_f1_race_result(
    race_data: dict, sent_positions: dict[str, int] | None = None, extra_section: str = ""
) -> "Card":
    """F1 race result DM card: top 10 with grid delta, fastest lap, not classified.
    sent_positions (driver code -> position) renders the revision card: change vs the sent position."""
    from utils.cards import ACCENT_F1, Card
    from utils.i18n import t as _t

    round_no = race_data.get("round", "")
    race_name = race_data.get("raceName", "")
    results = race_data.get("results", [])

    gp_label = f"R{round_no} {race_name}" if round_no else race_name
    if sent_positions is None:
        title = _t("f1_result_title").format(gp=gp_label).replace("**", "")
        subtitle = _t("f1_grid_legend")
    else:
        title = f"{_t('f1_result_revised').replace('**', '')} · {gp_label}"
        subtitle = _t("f1_result_revised_note")
    lines = []

    classified = [e for e in results if str(e.get("positionText", "")).isdigit()]
    scored = [e for e in classified if _points(e.get("points")) > 0]
    for entry in scored or classified[:10]:
        pos_str = entry.get("position", "?")
        try:
            pos = int(pos_str)
        except (ValueError, TypeError):
            pos = 0
        prefix = _PODIUM_MEDALS.get(pos, f"{pos}.")
        driver = entry.get("Driver", {})
        code = driver.get("code", "???")
        family = driver.get("familyName", "")
        constructor = entry.get("Constructor", {}).get("name", "")
        pts = entry.get("points", "0")
        if sent_positions is None:
            grid = _grid_suffix(entry.get("grid"), pos)
        else:
            grid = _grid_suffix(str(sent_positions.get(code)), pos)
        lines.append(f"{prefix} **{code}** {family} · {constructor}  +{pts}pts{grid}")

    extra = []
    fl_entry = next((e for e in results if (e.get("FastestLap") or {}).get("rank") == "1"), None)
    if fl_entry:
        fl_code = fl_entry.get("Driver", {}).get("code", "???")
        fl_time = ((fl_entry.get("FastestLap") or {}).get("Time") or {}).get("time")
        fl_text = f"{fl_code} {fl_time}" if fl_time else fl_code
        extra.append(f"{_t('f1_fastest_lap')}: {fl_text}")

    unit = _t("f1_laps_unit")
    dnf = []
    for entry in results:
        pos_text = str(entry.get("positionText", ""))
        if not pos_text or pos_text.isdigit():
            continue
        item = f"{entry.get('Driver', {}).get('code', '???')}({entry.get('laps', '?')}{unit})"
        if pos_text == "D":
            item += f" {_t('f1_dsq')}"
        dnf.append(item)
    if dnf:
        extra.append(f"{_t('f1_not_classified')}: " + " · ".join(dnf))

    sections = ["\n".join(lines)] if lines else []
    if extra:
        sections.append("\n".join(extra))
    if extra_section:
        sections.append(extra_section)
    podium = [f"{ln.split(' **')[0]} {ln.split('**')[1]}" for ln in lines[:3]]
    return Card(
        accent=ACCENT_F1,
        title=title,
        subtitle=subtitle,
        sections=sections,
        summary=" · ".join([title, *podium]),
    )


def _points(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _grid_suffix(grid, pos: int) -> str:
    """Grid-to-finish delta suffix: ' ▲n' / ' ▼n', ' (PL)' for pit-lane start, '' otherwise."""
    if grid == "0":
        return " (PL)"
    try:
        delta = int(grid) - pos
    except (TypeError, ValueError):
        return ""
    if not pos or delta == 0:
        return ""
    return f" ▲{delta}" if delta > 0 else f" ▼{-delta}"


def f1_standings_sections(
    drivers: list,
    constructors: list,
    round_no,
    driver_deltas: dict | None = None,
    constructor_deltas: dict | None = None,
) -> list[str]:
    """Top-5 driver and constructor standings as two card sections (code tables, ~30 columns).
    Deltas map driver code / constructor name to points gained; only positive values render (" +N")."""
    from utils.cards import heading
    from utils.i18n import t as _t

    driver_deltas = driver_deltas or {}
    constructor_deltas = constructor_deltas or {}

    round_label = _t("f1_standings_round").format(n=round_no) if round_no else ""
    driver_header = _t("f1_driver_standings")
    if round_label:
        driver_header = driver_header + f"  ({round_label})"

    def table(head: str, rows: list[str]) -> str:
        return "\n".join([heading(head), "```", *rows, "```"])

    driver_rows = []
    for entry in drivers[:5]:
        pos = entry.get("position", "?")
        pts = str(entry.get("points") or "?")
        driver = entry.get("Driver", {})
        code = driver.get("code", "???")
        family = (driver.get("familyName") or "")[:11]
        row = f"{pos:>2} {code:<3} {family:<11} {pts:>5}p"
        d = driver_deltas.get(code, 0)
        if d > 0:
            row = f"{row} +{d}"
        driver_rows.append(row)

    constructor_rows = []
    for entry in constructors[:5]:
        pos = entry.get("position", "?")
        pts = str(entry.get("points") or "?")
        name = entry.get("Constructor", {}).get("name", "?")
        row = f"{pos:>2} {name[:15]:<15} {pts:>5}p"
        d = constructor_deltas.get(name, 0)
        if d > 0:
            row = f"{row} +{d}"
        constructor_rows.append(row)

    sections = [
        table(driver_header, driver_rows),
        table(_t("f1_constructor_standings"), constructor_rows),
    ]
    if any(v > 0 for v in (*driver_deltas.values(), *constructor_deltas.values())):
        sections[-1] += f"\n-# {_t('f1_delta_note')}"
    return sections


def f1_standings_card(drivers: list, constructors: list, round_no, **deltas) -> "Card":
    """Standings-change DM card; summary is the top three drivers."""
    from utils.cards import ACCENT_F1, Card
    from utils.i18n import t as _t

    title = _t("card_f1_standings_title")
    top = [f"{e.get('Driver', {}).get('code', '???')} {e.get('points', '?')}" for e in drivers[:3]]
    return Card(
        accent=ACCENT_F1,
        title=title,
        sections=f1_standings_sections(drivers, constructors, round_no, **deltas),
        summary=" · ".join([title, *top]),
    )
