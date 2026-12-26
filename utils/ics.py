import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

import aiohttp
from icalendar import Calendar

from config import ICS_CACHE_TTL, KOR_NT_ICS_URL, KST
from utils.cache import SingleFlight, TTLKeyCache
from utils.f1_format import _f1_match, f1_gp_name
from utils.tasks import fire_and_forget

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)

_ics_cache = TTLKeyCache(default_ttl=ICS_CACHE_TTL)
_ics_flight = SingleFlight()
_ics_last_good: dict[str, tuple[float, bytes]] = {}
_ICS_LAST_GOOD_MAX_AGE = 24 * 3600
CLICK_ICS_MAX_STALE_S = 6 * 3600
# Must stay under the 20 s live tick, or a hanging host never reaches the last good copy.
_ICS_TIMEOUT = aiohttp.ClientTimeout(total=10)
_F1_ICS_TIMEOUT = aiohttp.ClientTimeout(total=40)
# The margin must exceed the D-1 reminder's lead plus the TTL, or a moved session is alerted late.
_F1_IDLE_MARGIN = timedelta(days=3)
_F1_IDLE_TTL_S = 6 * 3600
# Parsed-event memo keyed by payload hash. Bounded: a feed that stamps a generation
# time on every export would otherwise add an entry per fetch, forever.
_ICS_PARSED_MAX = 32
_ics_parsed_cache: dict[int, list] = {}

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
    timeout = _F1_ICS_TIMEOUT if "f1" in url.lower() else _ICS_TIMEOUT
    async with s.get(url, timeout=timeout) as r:
        r.raise_for_status()
        return await r.read()


async def fetch_ics_bytes_cached(url: str, *, max_stale_s: float | None = None) -> bytes:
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
        last = _ics_last_good.get(url)
        if last is not None and time.monotonic() - last[0] <= _ICS_LAST_GOOD_MAX_AGE:
            logger.warning("%s body unusable (%s), serving last good copy", label, detail)
            _ics_cache.set(url, last[1])
            return last[1]
    if url == KOR_NT_ICS_URL and timed and not _has_event_within(data, _F1_IDLE_MARGIN):
        _ics_cache.set(url, data, ttl=_F1_IDLE_TTL_S)
        return data
    idle_f1 = label.startswith("F1") and timed and not _has_event_within(data, _F1_IDLE_MARGIN)
    _ics_cache.set(url, data, ttl=_F1_IDLE_TTL_S if idle_f1 else None)
    return data


def _has_event_within(ics_bytes: bytes, margin: timedelta) -> bool:
    now = datetime.now(KST)
    return any(abs(e["start_kst"] - now) <= margin for e in parse_events(ics_bytes))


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


def _earliest_in_window(events, ahead_min: int, behind_min: int = 150) -> dict | None:
    now = datetime.now(KST)
    window_start = now - timedelta(minutes=behind_min)
    window_end = now + timedelta(minutes=ahead_min)
    candidates = sorted(
        [e for e in events if window_start <= e["start_kst"] <= window_end],
        key=lambda x: x["start_kst"],
    )
    return candidates[0] if candidates else None


def find_lineup_window_match(events) -> dict | None:
    return _earliest_in_window(events, 90)


def find_recent_spurs_match(events, hours: int = 3) -> dict | None:
    now = datetime.now(KST)
    window = now - timedelta(hours=hours)
    recent = sorted(
        [e for e in events if window <= e["start_kst"] <= now],
        key=lambda x: x["start_kst"],
        reverse=True,
    )
    return recent[0] if recent else None


# Extra time ended at kickoff+158 (2026-12-06 Crewe v Plymouth) and +172 (2024-01-30 KSA v KOR).
_LIVE_BEHIND_MIN = 190


def find_live_match(events) -> dict | None:
    return _earliest_in_window(events, 5, _LIVE_BEHIND_MIN)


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
    title = ko_match_title(_LEAD_MARK.sub("", summary))
    return " - ".join(_LEAD_MARK.sub("", side) for side in _MATCH_SPLIT.split(title))


def venue_line(match: str, location: str) -> str:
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
    from utils.cards import Card
    from utils.i18n import t as _t, weekday_ko

    start = ev["start_kst"]
    when = start.strftime(f"%m/%d ({weekday_ko(start)}) %H:%M")
    match = re.sub(r"^\W+", "", ev["summary"])
    if title and _f1_match(match):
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
