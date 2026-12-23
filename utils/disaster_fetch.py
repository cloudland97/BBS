"""Casualty-level disaster feeds (GDACS, USGS PAGER, JMA quake, JMA tsunami), normalized to one event shape."""

import logging
import math
import re
from datetime import datetime, timedelta, timezone

import aiohttp

from utils.http_session import get_json_with_retry

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}
_TIMEOUT = aiohttp.ClientTimeout(total=20, connect=10)
# GDACS answers in ~2 s from its cache but 31-51 s when it recomputes (worst just after the hour;
# measured 2026-12-19); 20 s turned every recompute into a failed poll.
_GDACS_TIMEOUT = aiohttp.ClientTimeout(total=60, connect=10)
_LOOKBACK = timedelta(days=3)

_GDACS_URL = (
    "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
    "?fromdate={start}&todate={end}&alertlevel=Orange;Red&pagesize=100"
)
_USGS_URL = "https://earthquake.usgs.gov/fdsnws/event/1/query?format=geojson&starttime={start}&alertlevel={level}"
_JMA_QUAKE_URL = "https://www.jma.go.jp/bosai/quake/data/list.json"
_JMA_TSUNAMI_URL = "https://www.jma.go.jp/bosai/tsunami/data/list.json"
_JMA_QUAKE_PAGE = "https://www.jma.go.jp/bosai/map.html#contents=earthquake_map"
_JMA_TSUNAMI_PAGE = "https://www.jma.go.jp/bosai/map.html#contents=tsunami"

# GDACS drought (DR) is slow onset and deliberately absent.
_GDACS_HAZARDS = frozenset({"EQ", "TC", "FL", "VO", "WF"})
_EAST_ASIA_ISO3 = frozenset({"JPN", "CHN", "KOR", "PRK", "TWN"})
_USGS_EAST_ASIA = ("Japan", "China", "South Korea", "North Korea", "Taiwan")
_SHINDO_RANK = {"5-": 0, "5+": 1, "6-": 2, "6+": 3, "7": 4}
_COD_RE = re.compile(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def _event(**kw) -> dict:
    base = {
        "red_key": None,
        "upgraded": False,
        "mag": None,
        "wind": None,
        "lat": None,
        "lon": None,
    }
    base.update(kw)
    return base


def _float(value: object) -> float | None:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def same_quake(
    a: dict, b: dict, *, max_dt: timedelta = timedelta(hours=2), max_km: float = 300.0
) -> bool:
    """True when two earthquake events (with lat/lon/ts) are within max_dt and max_km of each other."""
    if abs(a["ts"] - b["ts"]) > max_dt:
        return False
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(h)) <= max_km


def _gdacs_time(value: object) -> datetime:
    dt = datetime.fromisoformat(str(value))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _each(label: str, items: list, parse_one) -> list[dict]:
    """Parse items one by one, skipping malformed ones; raises only when every item failed."""
    out, errors = [], 0
    for item in items:
        try:
            ev = parse_one(item)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            errors += 1
            logger.warning("%s item skipped: %s %s", label, type(e).__name__, e)
            continue
        if ev is not None:
            out.append(ev)
    if errors and errors == len(items):
        raise ValueError(f"all {errors} {label} items malformed")
    from utils.failure_alert import record_failure, record_success

    if errors:  # a skipped item may be a missed alert, so page on the first one
        record_failure(f"{label} item", after_s=0, detail=f"{errors} malformed items skipped")
    else:
        record_success(f"{label} item")
    return out


def _parse_gdacs(payloads: list) -> list[dict]:
    if payloads[0] == {}:  # 204 No Content: no Orange/Red events in the window
        return []
    features = payloads[0].get("features") if isinstance(payloads[0], dict) else None
    if not isinstance(features, list):
        raise ValueError("GDACS payload has no features list")
    return _each("GDACS", features, _gdacs_event)


def _gdacs_event(feature: dict) -> dict | None:
    p = feature["properties"]
    hazard, event_id, level = p["eventtype"], p["eventid"], p["alertlevel"]
    if hazard not in _GDACS_HAZARDS or level not in ("Orange", "Red"):
        return None
    if level == "Orange":
        iso3 = {c.get("iso3") for c in p.get("affectedcountries") or []} | {p.get("iso3")}
        if not iso3 & _EAST_ASIA_ISO3:
            return None
    sev = p.get("severitydata") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or []
    key = f"gdacs:{hazard}{event_id}"
    return _event(
        key=key,
        red_key=f"{key}:red" if level == "Red" else None,
        source="gdacs",
        hazard=hazard,
        level=level,
        ts=_gdacs_time(p["fromdate"] if hazard in ("EQ", "VO") else p["datemodified"]),
        place=str(p.get("name") or p.get("country") or ""),
        mag=_float(sev.get("severity")) if sev.get("severityunit") == "M" else None,
        wind=_float(sev.get("severity")) if sev.get("severityunit") == "km/h" else None,
        lat=_float(coords[1]) if hazard == "EQ" and len(coords) >= 2 else None,
        lon=_float(coords[0]) if hazard == "EQ" and len(coords) >= 2 else None,
        url=str(p["url"]["report"]),
    )


def _parse_usgs(payloads: list) -> list[dict]:
    features = [f for data in payloads for f in data["features"]]
    return _each("USGS PAGER", features, _usgs_event)


def _usgs_event(feature: dict) -> dict | None:
    p = feature["properties"]
    level = p.get("alert")
    place = str(p.get("place") or "")
    if level not in ("orange", "red"):
        return None
    tail = place.rsplit(",", 1)[-1].strip()
    if level == "orange" and not tail.startswith(_USGS_EAST_ASIA):
        return None
    lon, lat = feature["geometry"]["coordinates"][:2]
    return _event(
        key=f"usgs:{feature['id']}",
        source="usgs",
        hazard="EQ",
        level=level,
        ts=datetime.fromtimestamp(p["time"] / 1000, timezone.utc),
        place=place,
        mag=_float(p.get("mag")),
        lat=float(lat),
        lon=float(lon),
        url=str(p["url"]),
    )


def _jma_rows(rows: list) -> list[dict]:
    """Rows usable for grouping; malformed ones are logged and skipped."""
    good = [r for r in rows if isinstance(r, dict) and r.get("eid") and r.get("at")]
    if len(good) < len(rows):
        logger.warning("JMA list: skipped %d rows without eid/at", len(rows) - len(good))
    return good


def _parse_jma_quake(payloads: list) -> list[dict]:
    if not isinstance(payloads[0], list):
        raise ValueError("JMA quake payload is not a list")
    groups: dict[str, list[dict]] = {}
    for row in _jma_rows(payloads[0]):
        if row.get("maxi") in _SHINDO_RANK and "取消" not in str(row.get("ift") or ""):
            groups.setdefault(row["eid"], []).append(row)
    out = []
    for eid, rows in groups.items():
        row = next((r for r in rows if _COD_RE.match(r.get("cod") or "")), rows[0])
        cod = _COD_RE.match(row.get("cod") or "")
        out.append(
            _event(
                key=f"jma:{eid}",
                source="jma",
                hazard="EQ",
                level=max((r["maxi"] for r in rows), key=_SHINDO_RANK.__getitem__),
                ts=datetime.fromisoformat(row["at"]).astimezone(timezone.utc),
                place=" ".join(str(row.get("en_anm") or row.get("anm") or "").split()),
                mag=_float(row.get("mag")),
                lat=float(cod.group(1)) if cod else None,
                lon=float(cod.group(2)) if cod else None,
                url=_JMA_QUAKE_PAGE,
            )
        )
    return out


def _parse_jma_tsunami(payloads: list) -> list[dict]:
    if not isinstance(payloads[0], list):
        raise ValueError("JMA tsunami payload is not a list")
    # One quake's warning is reissued/upgraded under the same eid; one event per eid.
    groups: dict[str, tuple[list[dict], list[str]]] = {}
    for row in _jma_rows(payloads[0]):
        if "取消" in str(row.get("ift") or ""):
            continue
        kinds = [str(k.get("kind") or "") for k in row.get("kind") or []]
        warnings = [k for k in kinds if "津波警報" in k and "解除" not in k]
        if warnings:
            rows, levels = groups.setdefault(row["eid"], ([], []))
            rows.append(row)
            levels.extend(warnings)
    out = []
    for eid, (rows, levels) in groups.items():
        first = min(rows, key=lambda r: r["at"])
        out.append(
            _event(
                key=f"jmatsu:{eid}",
                source="jmatsu",
                hazard="TS",
                level=next((k for k in levels if "大津波警報" in k), levels[0]),
                ts=datetime.fromisoformat(first["at"]).astimezone(timezone.utc),
                place=" ".join(str(first.get("en_anm") or first.get("anm") or "").split()),
                mag=_float(first.get("mag")),
                url=_JMA_TSUNAMI_PAGE,
            )
        )
    return out


def _fail_after_s(label: str) -> float:
    # GDACS times out on 4-22 % of polls (2026-12-10..18); every poll re-reads the
    # 3-day _LOOKBACK, so a miss only delays. Page after 170 min down.
    return 170 * 60 if label == "GDACS" else 20 * 60


async def _fetch(label: str, urls: list[str], parse) -> list[dict] | None:
    """Fetch and parse one source; None (counted for the operator alert) on any failure."""
    from utils.failure_alert import record_failure, record_success

    payloads = []
    for url in urls:
        data = await get_json_with_retry(
            url,
            headers=_HEADERS,
            source=label,
            attempts=2,
            backoff=2.0,
            timeout=_GDACS_TIMEOUT if label == "GDACS" else _TIMEOUT,
            empty_ok=label == "GDACS",
        )
        if data is None:
            record_failure(label, after_s=_fail_after_s(label), detail="fetch failed")
            return None
        payloads.append(data)
    try:
        events = parse(payloads)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        logger.warning("%s parse failed: %s %s", label, type(e).__name__, e)
        record_failure(
            label,
            after_s=_fail_after_s(label),
            detail=f"unexpected payload: {type(e).__name__} {e}",
        )
        return None
    record_success(label)
    return events


async def fetch_gdacs() -> list[dict] | None:
    now = datetime.now(timezone.utc)
    url = _GDACS_URL.format(
        start=(now - _LOOKBACK).strftime("%Y-%m-%d"), end=now.strftime("%Y-%m-%d")
    )
    return await _fetch("GDACS", [url], _parse_gdacs)


async def fetch_usgs() -> list[dict] | None:
    start = (datetime.now(timezone.utc) - _LOOKBACK).strftime("%Y-%m-%dT%H:%M:%S")
    urls = [_USGS_URL.format(start=start, level=level) for level in ("red", "orange")]
    return await _fetch("USGS PAGER", urls, _parse_usgs)


async def fetch_jma_quake() -> list[dict] | None:
    return await _fetch("JMA quake", [_JMA_QUAKE_URL], _parse_jma_quake)


async def fetch_jma_tsunami() -> list[dict] | None:
    return await _fetch("JMA tsunami", [_JMA_TSUNAMI_URL], _parse_jma_tsunami)


# (seed-marker id, fetcher); events carry the same id in "source".
FETCHERS = (
    ("gdacs", fetch_gdacs),
    ("usgs", fetch_usgs),
    ("jma", fetch_jma_quake),
    ("jmatsu", fetch_jma_tsunami),
)
