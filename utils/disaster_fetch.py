import logging
import math
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import aiohttp

from utils import failure_alert
from utils.formatters import as_number
from utils.http_session import BROWSER_HEADERS as _HEADERS
from utils.http_session import get_json_with_retry

logger = logging.getLogger(__name__)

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
_LEVEL_RANK = {**_SHINDO_RANK, "Orange": 1, "orange": 1, "Red": 3, "red": 3}
_COD_RE = re.compile(r"^([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


_UNSAFE_URL_CHARS = re.compile(r"[\s()\[\]<>\\\x00-\x1f\x7f]")


def _own_link(url: str, site: str, fallback: str) -> str:
    """The source's report link, or its front page when the feed points anywhere else: the link
    goes out to every subscriber as the place to read more."""
    # The link is placed inside [label](url): a space, a bracket or a backslash in it would end
    # that link early or move the host.
    if _UNSAFE_URL_CHARS.search(url):
        return fallback
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return fallback
    own = parts.scheme in ("http", "https") and (host == site or host.endswith("." + site))
    return url if own else fallback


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


def same_quake(
    a: dict, b: dict, *, max_dt: timedelta = timedelta(hours=2), max_km: float = 300.0
) -> bool:
    if abs(a["ts"] - b["ts"]) > max_dt:
        return False
    lat1, lon1, lat2, lon2 = map(math.radians, (a["lat"], a["lon"], b["lat"], b["lon"]))
    h = (
        math.sin((lat2 - lat1) / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(math.sqrt(h)) <= max_km


def quakes_near(ev: dict, known: list[dict]) -> list[dict]:
    """The known quakes ev is judged against: its own source's, and those sent from another one."""
    near = []
    for q in known:
        other = q["source"] != ev["source"]
        if other and not q["sent"]:
            continue
        if q["lat"] is None:
            # Sent before JMA located it: only its time can match.
            if other and abs(ev["ts"] - q["ts"]) <= timedelta(minutes=5):
                near.append(q)
        elif same_quake(ev, q):
            near.append(q)
    return near


def _same_event(ev: dict, q: dict) -> bool:
    # One quake as another source, or a new USGS/GDACS id, reports it. JMA never reissues ids.
    return (
        q["sent"]
        and q["lat"] is not None
        and not ev["source"] == q["source"] == "jma"
        and abs(ev["ts"] - q["ts"]) <= timedelta(minutes=2)
    )


def judge_quake(ev: dict, near: list[dict]) -> str:
    """ "new", "upgrade" or "muted". ev is new when its magnitude, or its level, is above that of
    every quake near it, by a margin wide enough for what two agencies call the same quake."""
    by_mag = by_level = True
    for q in near:
        if _same_event(ev, q):
            mag_margin, level_margin = 1.0, 9
        elif q["source"] != ev["source"]:
            mag_margin, level_margin = 0.5, 1
        else:
            mag_margin, level_margin = 0.0, 0
        known_mags = ev["mag"] is not None and q["mag"] is not None
        by_mag = by_mag and known_mags and ev["mag"] > q["mag"] + mag_margin
        by_level = by_level and level_rank(ev) > level_rank(q) + level_margin
    if by_mag or by_level:
        return "new"
    reissued = [q for q in near if q["source"] == ev["source"] and _same_event(ev, q)]
    if ev["red_key"] and reissued and all(level_rank(q) < level_rank(ev) for q in reissued):
        return "upgrade"
    return "muted"


def level_rank(ev: dict) -> int:
    return _LEVEL_RANK.get(ev["level"], 9)


def strongest(quakes: list[dict]) -> dict:
    mags = [q["mag"] for q in quakes if q["mag"] is not None]
    levels = [q for q in quakes if q["level"] in _LEVEL_RANK]
    return {
        "mag": max(mags, default=None),
        "level": max(levels, key=level_rank)["level"] if levels else "",
    }


def _gdacs_time(value: object) -> datetime:
    dt = datetime.fromisoformat(str(value))
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


_warned: set[str] = set()


def _each(label: str, items: list, parse_one) -> list[dict]:
    out, errors = [], 0
    for item in items:
        try:
            ev = parse_one(item)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
            errors += 1
            # JMA keeps a row listed for weeks, so each bad item is logged once, not every poll.
            text = f"{label} item skipped: {type(e).__name__} {e}"
            if text not in _warned:
                _warned.add(text)
                logger.warning("%s", text)
            continue
        if ev is not None:
            out.append(ev)
    if errors and errors == len(items):
        raise ValueError(f"all {errors} {label} items malformed")

    if errors:
        failure_alert.record_failure(
            f"{label} item", after_s=0, detail=f"{errors} malformed items skipped"
        )
    else:
        failure_alert.record_success(f"{label} item")
    return out


def _parse_gdacs(payloads: list) -> list[dict]:
    if payloads[0] == {}:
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
        mag=as_number(sev.get("severity")) if sev.get("severityunit") == "M" else None,
        wind=as_number(sev.get("severity")) if sev.get("severityunit") == "km/h" else None,
        lat=as_number(coords[1]) if hazard == "EQ" and len(coords) >= 2 else None,
        lon=as_number(coords[0]) if hazard == "EQ" and len(coords) >= 2 else None,
        url=_own_link(str(p["url"]["report"]), "gdacs.org", "https://www.gdacs.org/"),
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
    key = f"usgs:{feature['id']}"
    return _event(
        key=key,
        red_key=f"{key}:red" if level == "red" else None,
        source="usgs",
        hazard="EQ",
        level=level,
        ts=datetime.fromtimestamp(p["time"] / 1000, timezone.utc),
        place=place,
        mag=as_number(p.get("mag")),
        lat=float(lat),
        lon=float(lon),
        url=_own_link(str(p["url"]), "usgs.gov", "https://earthquake.usgs.gov/earthquakes/map/"),
    )


def _jma_row(row: dict, **kw) -> dict:
    # Overlapping tsunamis share one row: eid "A-B" with "_"-joined at, anm and mag, newest last.
    def _last(field: str) -> str:
        return " ".join(str(row.get(field) or "").rsplit("_", 1)[-1].split())

    return {
        "eids": row["eid"].split("-"),
        "ctt": str(row.get("ctt") or ""),
        "ts": datetime.fromisoformat(_last("at")).astimezone(timezone.utc),
        "place": _last("en_anm") or _last("anm"),
        "mag": as_number(_last("mag")),
        **kw,
    }


def _jma_quake_row(row: dict) -> dict | None:
    if row.get("maxi") not in _SHINDO_RANK or "取消" in str(row.get("ift") or ""):
        return None
    cod = _COD_RE.match(row.get("cod") or "")
    return _jma_row(
        row,
        maxi=row["maxi"],
        lat=float(cod.group(1)) if cod else None,
        lon=float(cod.group(2)) if cod else None,
    )


def _parse_jma_quake(payloads: list) -> list[dict]:
    if not isinstance(payloads[0], list):
        raise ValueError("JMA quake payload is not a list")
    groups: dict[str, list[dict]] = {}
    for row in _each("JMA quake", payloads[0], _jma_quake_row):
        groups.setdefault(row["eids"][-1], []).append(row)
    out = []
    for eid, rows in groups.items():
        row = next((r for r in rows if r["lat"] is not None), rows[0])
        out.append(
            _event(
                key=f"jma:{eid}",
                source="jma",
                hazard="EQ",
                level=max((r["maxi"] for r in rows), key=_SHINDO_RANK.__getitem__),
                url=_JMA_QUAKE_PAGE,
                **{k: row[k] for k in ("ts", "place", "mag", "lat", "lon")},
            )
        )
    return out


def _jma_tsunami_row(row: dict) -> dict | None:
    kinds = [str(k.get("kind") or "") for k in row.get("kind") or []]
    if not kinds or "取消" in str(row.get("ift") or ""):
        return None
    warnings = [k for k in kinds if "津波警報" in k and "解除" not in k]
    major = next((k for k in warnings if "大津波警報" in k), None)
    level = major or next(iter(warnings), "")
    return _jma_row(row, level=level, rank=2 if major else 1 if warnings else 0)


def _parse_jma_tsunami(payloads: list) -> list[dict]:
    if not isinstance(payloads[0], list):
        raise ValueError("JMA tsunami payload is not a list")
    # Each bulletin with kinds restates every region still under an alert (Noto 2024, Kamchatka
    # 2025), so the newest one naming an event is its whole current state.
    newest: dict[str, dict] = {}
    rows = _each("JMA tsunami", payloads[0], _jma_tsunami_row)
    for row in sorted(reversed(rows), key=lambda r: r["ctt"]):
        warned = [newest[e] for e in row["eids"] if e in newest and newest[e]["rank"]]
        before = max(warned, key=lambda r: r["rank"], default=None)
        row["eid"] = row["eids"][-1]
        # A weaker quake joining a warning already in force is not a new warning.
        if before and before["eid"] != row["eid"] and row["rank"] <= before["rank"]:
            row |= {k: before[k] for k in ("eid", "ts", "place", "mag")}
        newest |= dict.fromkeys(row["eids"], row)
    out = []
    for row in {r["eid"]: r for r in newest.values() if r["rank"]}.values():
        key = f"jmatsu:{row['eid']}"
        out.append(
            _event(
                key=key,
                red_key=f"{key}:major" if row["rank"] == 2 else None,
                source="jmatsu",
                hazard="TS",
                level=row["level"],
                url=_JMA_TSUNAMI_PAGE,
                **{k: row[k] for k in ("ts", "place", "mag")},
            )
        )
    return out


def _fail_after_s(label: str) -> float:
    # GDACS times out on 4-22 % of polls (2026-12-10..18); every poll re-reads the
    # 3-day _LOOKBACK, so a miss only delays. Page after 170 min down.
    return 170 * 60 if label == "GDACS" else 20 * 60


async def _fetch(label: str, urls: list[str], parse) -> list[dict] | None:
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
            failure_alert.record_failure(label, after_s=_fail_after_s(label), detail="fetch failed")
            return None
        payloads.append(data)
    try:
        events = parse(payloads)
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        logger.warning("%s parse failed: %s %s", label, type(e).__name__, e)
        failure_alert.record_failure(
            label,
            after_s=_fail_after_s(label),
            detail=f"unexpected payload: {type(e).__name__} {e}",
        )
        return None
    failure_alert.record_success(label)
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


FETCHERS = (
    ("gdacs", fetch_gdacs),
    ("usgs", fetch_usgs),
    ("jma", fetch_jma_quake),
    ("jmatsu", fetch_jma_tsunami),
)
