"""Per-user list of today's subscribed events (Spurs, KOR, F1) for the morning tick."""

import asyncio
import hashlib
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from config import F1_ICS_URL, F1_SKIP_GPS, KOR_NT_ICS_URL, SPURS_ICS_URL
from utils.cards import ACCENT_MORNING, Card, heading
from utils.db_storage import get_kor_nt_subscribers, get_subscribers_for_source
from utils.i18n import t as _t
from utils.ics import (
    f1_gp_name,
    f1_session_short,
    fetch_ics_bytes_cached,
    parse_events,
    plain_match_title,
)

logger = logging.getLogger(__name__)

_WINDOW = timedelta(hours=24)
# The morning briefing must not wait on a calendar: all three feeds share this budget.
_FETCH_BUDGET_S = 5.0
# notify_loop refreshes these feeds every 5 min, so a last-good copy is current.
_MAX_STALE_S = 24 * 3600

_FEED_URLS = {"spurs": SPURS_ICS_URL, "kor": KOR_NT_ICS_URL, "f1": F1_ICS_URL}


def _when(start: datetime, now: datetime) -> str:
    hm = start.strftime("%H:%M")
    return _t("today_sched_next_day").format(hm=hm) if start.date() != now.date() else hm


def _line(feed: str, ev: dict, now: datetime) -> str:
    time_s = _when(ev["start_kst"], now)
    summary = ev["summary"]
    if feed == "f1":
        return _t("today_sched_f1").format(
            time=time_s, gp=f1_gp_name(summary), session=f1_session_short(summary)
        )
    key = "today_sched_spurs" if feed == "spurs" else "today_sched_kor"
    # The feed's own marks (⚽️, flags) would repeat the line's emoji.
    return _t(key).format(time=time_s, title=plain_match_title(summary))


def build_schedule(
    events: dict[str, list[dict]],
    subs: dict[str, list[int]],
    now: datetime,
    skip_gps: set[str] | frozenset[str] = frozenset(),
) -> dict[int, list[str]]:
    """uid -> schedule lines sorted by start, for events starting in [now, now + 24 h)."""
    per_user: dict[int, list[tuple[datetime, str]]] = defaultdict(list)
    for feed, feed_events in events.items():
        for ev in feed_events:
            if not now <= ev["start_kst"] < now + _WINDOW:
                continue
            if feed == "f1" and any(s.lower() in ev["summary"].lower() for s in skip_gps):
                continue
            line = _line(feed, ev, now)
            for uid in subs.get(feed, ()):
                per_user[int(uid)].append((ev["start_kst"], line))
    return {
        uid: [line for _start, line in sorted(items, key=lambda item: item[0])]
        for uid, items in per_user.items()
    }


def section_text(lines: list[str] | None) -> str:
    """Morning card section for *lines*; empty string when there is nothing to list."""
    return "\n".join([heading(_t("today_sched_title")), *lines]) if lines else ""


def section_hash(section: str) -> str:
    """Short stable id for a section, used to keep zero-delivery counters per distinct text."""
    return hashlib.sha1(section.encode("utf-8")).hexdigest()[:10]


def standalone_card(lines: list[str]) -> Card:
    """DM card for a subscriber who gets no morning briefing."""
    return Card(
        ACCENT_MORNING,
        _t("today_sched_title"),
        sections=["\n".join(lines)],
        summary=_t("today_sched_summary").format(n=len(lines)),
    )


async def _fetch_events(feeds: list[str]) -> dict[str, list[dict]]:
    """Parsed events per feed; a feed that fails or misses the shared budget contributes none."""
    if not feeds:
        return {}
    tasks = {
        feed: asyncio.ensure_future(
            fetch_ics_bytes_cached(_FEED_URLS[feed], max_stale_s=_MAX_STALE_S)
        )
        for feed in feeds
    }
    _done, pending = await asyncio.wait(tasks.values(), timeout=_FETCH_BUDGET_S)
    for task in pending:
        task.cancel()
    out: dict[str, list[dict]] = {}
    for feed, task in tasks.items():
        # Type names only below: str(e) can carry the private subscription URL.
        try:
            if task in pending:
                raise TimeoutError
            raw = task.result()
        except Exception as e:
            logger.warning("today schedule: %s ICS unavailable: %s", feed, type(e).__name__)
            continue
        try:
            out[feed] = parse_events(raw)
        except Exception as e:
            logger.error("today schedule: %s ICS parse failed: %s", feed, type(e).__name__)
    return out


async def load_schedule(now: datetime) -> dict[int, list[str]]:
    """Fetch the subscribed feeds and build every subscriber's schedule; never raises."""
    try:
        subs = {
            "spurs": get_subscribers_for_source("spurs"),
            "kor": get_kor_nt_subscribers(),
            "f1": get_subscribers_for_source("f1"),
        }
        events = await _fetch_events([feed for feed, uids in subs.items() if uids])
        return build_schedule(events, subs, now, F1_SKIP_GPS)
    except Exception as e:
        logger.error("today schedule: build failed: %s", type(e).__name__)
        return {}
