"""Disaster loop: casualty-level alerts (GDACS, USGS PAGER, JMA) to bongnews subscribers (10 min)."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from discord.ext import tasks

from loops.context import LoopContext, deliver_or_release
from utils.bongnews import get_bongnews_subscribers
from utils.db_storage import _load_category, mark_notification_sent
from utils.decorators import loop_error_handler
from utils.disaster_fetch import FETCHERS, same_quake
from utils.disaster_format import format_disaster
from utils.failure_alert import record_failure

logger = logging.getLogger(__name__)

_CATEGORY = "disaster"
_BURST_MAX = 5
_MAX_AGE = timedelta(hours=48)
_EQ_MEMORY = timedelta(hours=24)

_ctx: "LoopContext | None" = None


def setup(ctx: "LoopContext") -> None:
    global _ctx
    _ctx = ctx

    from utils.loop_registry import register, get_definition

    register(disaster_loop, get_definition("disaster_loop"))


def _keys(ev: dict) -> list[str]:
    return [k for k in (ev["key"], ev["red_key"]) if k]


def _mark(events: list[dict]) -> None:
    for ev in events:
        for key in _keys(ev):
            mark_notification_sent(_CATEGORY, key)


def _is_quake(ev: dict) -> bool:
    return ev["hazard"] == "EQ" and ev["lat"] is not None


def _eq_marker(ev: dict) -> str:
    return f"eq:{int(ev['ts'].timestamp())}:{ev['lat']:.3f}:{ev['lon']:.3f}"


def _recent_quakes(seen: dict, now: datetime) -> list[dict]:
    """Earthquakes DMed in the last 24 h, rebuilt from their stored markers."""
    out = []
    for key in seen:
        if not key.startswith("eq:"):
            continue
        _, ts, lat, lon = key.split(":")
        when = datetime.fromtimestamp(int(ts), timezone.utc)
        if now - when <= _EQ_MEMORY:
            out.append({"ts": when, "lat": float(lat), "lon": float(lon)})
    return out


@tasks.loop(seconds=600)
@loop_error_handler("disaster_loop")
async def disaster_loop():
    if _ctx is None:
        return

    seen = _load_category(_CATEGORY)
    events: list[dict] = []
    # Concurrent, so a slow GDACS recompute (up to ~2 min with its retry) does not hold back JMA/USGS.
    results = await asyncio.gather(*(fetch() for _, fetch in FETCHERS), return_exceptions=True)
    for (source, _), found in zip(FETCHERS, results, strict=True):
        if isinstance(found, BaseException):
            if not isinstance(found, Exception):
                raise found
            # One broken source must not discard the others' events this tick.
            logger.error("disaster %s fetch raised: %s %s", source, type(found).__name__, found)
            continue
        if found is None:
            continue
        seed_key = f"seeded:{source}"
        if seed_key not in seen:
            _mark(found)
            mark_notification_sent(_CATEGORY, seed_key)
            logger.info("disaster loop seeded %d %s events (no alerts)", len(found), source)
            continue
        events.extend(found)
    if not events:
        return

    now = datetime.now(timezone.utc)
    cutoff = now - _MAX_AGE
    recent = _recent_quakes(seen, now)
    # A JMA first report has no epicentre, so its eq marker is written once a later row adds one.
    for e in events:
        if e["key"] in seen and _is_quake(e) and now - e["ts"] <= _EQ_MEMORY:
            recent.append(e)
            if _eq_marker(e) not in seen:
                mark_notification_sent(_CATEGORY, _eq_marker(e))
    fresh: list[tuple[dict, str]] = []  # (event, key to claim)
    # Same-quake reports merged into an event sent this tick; marked only once that send settles.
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
        match = next((q for q in recent if same_quake(ev, q)), None) if _is_quake(ev) else None
        if match is not None:
            # Already alerted via another source: no later GDACS "upgraded" follow-up either.
            muted = dict(ev, red_key=ev["red_key"] or f"{ev['key']}:red")
            if match.get("key") in followers:
                followers[match["key"]].append(muted)
            else:
                _mark([muted])
            continue
        fresh.append((ev, ev["key"]))
        if _is_quake(ev):
            recent.append(ev)
            followers[ev["key"]] = []

    if len(fresh) > _BURST_MAX:
        _mark([ev for ev, _ in fresh] + [f for group in followers.values() for f in group])
        logger.warning("disaster loop reseeded %d fresh events in one poll (no alerts)", len(fresh))
        record_failure(
            "Disaster burst",
            after_s=0,
            detail=f"{len(fresh)} new events in one poll; reseeded without DMs",
        )
        return

    uids = get_bongnews_subscribers()
    for ev, send_key in fresh:
        group = [] if ev["upgraded"] else followers.get(ev["key"], [])
        if not uids:
            _mark([ev, *group])
            continue
        result = await deliver_or_release(
            _ctx,
            category=_CATEGORY,
            key=send_key,
            uids=uids,
            builder=lambda e=ev: format_disaster(e),
            label=f"disaster {send_key}",
            source="bongnews",
            give_up_after_s=20 * 60,
        )
        if result.status == "released":
            continue
        _mark([ev, *group])
        if _is_quake(ev) and not ev["upgraded"]:
            mark_notification_sent(_CATEGORY, _eq_marker(ev))
        if result.status == "sent":
            logger.info("disaster sent: %s -> %d users", send_key, result.delivered)
