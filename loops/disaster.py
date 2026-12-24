import asyncio
import logging
import math
import time
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.bongnews import get_bongnews_subscribers
from utils.db_storage import _load_category, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.disaster_fetch import FETCHERS, judge_quake, level_rank, quakes_near, strongest
from utils.disaster_format import format_disaster
from utils.failure_alert import notify_reseed

logger = logging.getLogger(__name__)

_CATEGORY = "disaster"
_BURST_MAX = 5
_MAX_AGE = timedelta(hours=48)
# Longer than _MAX_AGE plus the same_quake window, so a muted quake never outlives what muted it.
_EQ_MEMORY = timedelta(hours=51)
_RETRY_MAX_AGE = timedelta(hours=3)
_LOCATE_WAIT = timedelta(minutes=10)
_SLOW_SOURCES = frozenset({"gdacs", "usgs"})
_SLOW_EVERY_S = 590.0
_slow_polled_at = -math.inf

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(disaster_loop, get_definition("disaster_loop"))


def _mark(events: list[dict]) -> None:
    for ev in events:
        for key in (ev["key"], ev["red_key"]):
            if key:
                mark_notification_sent(_CATEGORY, key)
        if ev["hazard"] == "EQ":
            mark_notification_sent(_CATEGORY, _eq_marker(ev))


def _is_quake(ev: dict) -> bool:
    return ev["hazard"] == "EQ" and ev["lat"] is not None


def _eq_marker(ev: dict) -> str:
    position = f"{ev['lat']:.3f}:{ev['lon']:.3f}" if _is_quake(ev) else ":"
    mag = "" if ev["mag"] is None else ev["mag"]
    return f"eq2:{int(ev['ts'].timestamp())}:{position}:{mag}:{ev['level']}:{ev['key']}"


def _known_quakes(seen: dict, events: list[dict], now: datetime) -> list[dict]:
    """Quakes already sent, and muted ones: those have a marker but no key of their own, and the
    marker holds the strength of what muted them, so a chain of aftershocks stays silent."""
    known: dict[str, dict] = {}

    def _add(q: dict) -> dict:
        old = known.get(q["key"], q)
        where = old if q["lat"] is None else q
        known[q["key"]] = q = dict(
            q, lat=where["lat"], lon=where["lon"], sent=q["key"] in seen, via=frozenset()
        )
        q.update(strongest([q, old]))
        return q

    for marker in seen:
        if marker.startswith("eq2:"):
            _, ts, lat, lon, mag, level, key = marker.split(":", 6)
        elif marker.startswith("eq:"):
            # Written before 2026-12-24 without source or strength: covers any quake near it.
            _, ts, lat, lon = marker.split(":")
            mag, level, key = "", "", marker
        else:
            continue
        when = datetime.fromtimestamp(int(ts), timezone.utc)
        if now - when > _EQ_MEMORY:
            continue
        _add(
            {
                "hazard": "EQ",
                "key": key,
                "source": key.split(":")[0],
                "ts": when,
                "lat": float(lat) if lat else None,
                "lon": float(lon) if lon else None,
                "mag": float(mag) if mag else None,
                "level": level,
            }
        )
    # Later bulletins locate a sent quake and raise its strength.
    for ev in events:
        if ev["key"] in seen and ev["hazard"] == "EQ" and now - ev["ts"] <= _EQ_MEMORY:
            mark_notification_sent(_CATEGORY, _eq_marker(_add(ev)))
    return list(known.values())


def _awaits_location(ev: dict, recent: list[dict], now: datetime) -> bool:
    """A JMA flash report without an epicentre, no stronger than a JMA quake of the last two hours:
    likely an aftershock, so it waits to be located. A stronger one never waits."""
    return (
        ev["source"] == "jma"
        and ev["lat"] is None
        and now - ev["ts"] < _LOCATE_WAIT
        and any(
            q["source"] == "jma"
            and abs(ev["ts"] - q["ts"]) <= timedelta(hours=2)
            and level_rank(q) >= level_rank(ev)
            for q in recent
        )
    )


@tasks.loop(seconds=120)
@loop_error_handler("disaster_loop")
async def disaster_loop():
    global _slow_polled_at
    if _ctx is None:
        return

    fetchers = FETCHERS
    if time.monotonic() - _slow_polled_at < _SLOW_EVERY_S:
        fetchers = [f for f in FETCHERS if f[0] not in _SLOW_SOURCES]
    else:
        _slow_polled_at = time.monotonic()
    # Handled as each source answers: GDACS can take two minutes and must not hold up a JMA alert.
    polls = [asyncio.ensure_future(_poll(source, fetch)) for source, fetch in fetchers]
    try:
        for poll in asyncio.as_completed(polls):
            source, found = await poll
            if found is not None:
                await _handle(source, found)
    finally:
        for poll in polls:
            poll.cancel()


async def _poll(source: str, fetch) -> tuple[str, list[dict] | None]:
    try:
        return source, await fetch()
    except Exception as e:
        logger.error("disaster %s fetch raised: %s %s", source, type(e).__name__, e)
        return source, None


async def _handle(source: str, events: list[dict]) -> None:
    seen = _load_category(_CATEGORY)
    seed_key = f"seeded:{source}"
    if seed_key not in seen:
        _mark(events)
        mark_notification_sent(_CATEGORY, seed_key)
        logger.info("disaster loop seeded %d %s events (no alerts)", len(events), source)
        return
    if not events:
        return

    now = datetime.now(timezone.utc)
    cutoff = now - _MAX_AGE
    recent = _known_quakes(seen, events, now)
    fresh: list[tuple[dict, str]] = []
    followers: dict[str, list[dict]] = {}
    for ev in sorted(events, key=lambda e: e["ts"]):
        red_key = ev["red_key"]
        if ev["key"] in seen:
            if red_key and red_key not in seen:
                if ev["ts"] >= cutoff:
                    fresh.append((dict(ev, upgraded=True), red_key))
                else:
                    mark_notification_sent(_CATEGORY, red_key)
            continue
        if ev["ts"] < cutoff:
            _mark([ev])
            continue
        if _awaits_location(ev, recent, now):
            continue
        near = quakes_near(ev, recent) if _is_quake(ev) else []
        verdict = judge_quake(ev, near)
        if verdict == "muted":
            if any(q["lat"] is None for q in near):
                continue  # Judged again once JMA has located the one sent.
            # via: the alerts of this poll the verdict rests on; it stands only if they go out.
            via = frozenset().union(*(q["via"] for q in near))
            muted = dict(ev, sent=False, via=via, **strongest([ev, *near]))
            recent.append(muted)
            for key in via:
                followers[key].append(muted)
            if not via and _eq_marker(muted) not in seen:
                mark_notification_sent(_CATEGORY, _eq_marker(muted))
            continue
        if verdict == "upgrade":
            ev = dict(ev, upgraded=True)
        fresh.append((ev, ev["key"]))
        if _is_quake(ev):
            recent.append(dict(ev, sent=True, via=frozenset({ev["key"]})))
            followers[ev["key"]] = []

    if len(fresh) > _BURST_MAX:
        _mark([ev for ev, _ in fresh] + [f for group in followers.values() for f in group])
        notify_reseed("Disaster feeds", f"{len(fresh)} new events in one poll")
        return

    uids = get_bongnews_subscribers()
    released: set[str] = set()
    for ev, send_key in fresh:
        if not uids:
            _mark([ev])
            continue
        # An outage outlasts any retry count, so the event's age ends the retries instead.
        too_old = now - ev["ts"] >= _RETRY_MAX_AGE
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=send_key,
            uids=uids,
            builder=lambda e=ev: format_disaster(e),
            label=f"disaster {send_key}",
            source="bongnews",
            give_up_after_s=20 * 60 if too_old else math.inf,
        )
        if result.status == "released":
            released.add(ev["key"])
            continue
        _mark([ev])
        if result.status == "sent":
            logger.info("disaster sent: %s -> %d users", send_key, result.delivered)
    for muted in (f for group in followers.values() for f in group):
        if not muted["via"] & released:
            mark_notification_sent(_CATEGORY, _eq_marker(muted))
