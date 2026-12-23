"""OpenF1 results for non-race F1 sessions (practice, qualifying, sprint).
Public, unauthenticated API (probed 2026-10-24); calls are spaced >= 0.5 s for its rate limit."""

import asyncio
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from utils.cache import TTLKeyCache
from utils.http_session import T_FAST, get_json_with_retry
from utils.ics import _PODIUM_MEDALS

if TYPE_CHECKING:
    from utils.cards import Card

logger = logging.getLogger(__name__)

_BASE = "https://api.openf1.org/v1/"
_HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
_SOURCE = "OpenF1"
_MIN_GAP_SEC = 0.5

_sessions_cache = TTLKeyCache(default_ttl=3600)
_drivers_cache = TTLKeyCache(default_ttl=3600)
_rc_cache = TTLKeyCache(default_ttl=600)
_rc_warned: set = set()
_last_sessions: dict[str, list] = {}
_last_call = 0.0


async def _get(path: str) -> list | None:
    global _last_call
    wait = _last_call + _MIN_GAP_SEC - time.monotonic()
    if wait > 0:
        await asyncio.sleep(wait)
    try:
        data = await get_json_with_retry(
            _BASE + path, headers=_HEADERS, source=_SOURCE, attempts=2, backoff=2.0, timeout=T_FAST
        )
    finally:
        _last_call = time.monotonic()
    return data if isinstance(data, list) else None


async def fetch_openf1_sessions(year: int) -> list[dict] | None:
    """All OpenF1 sessions of *year* (1 h cache); on failure the last good list, else None. Never raises."""
    key = str(year)
    cached = _sessions_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"sessions?year={year}")
    except Exception as e:
        logger.warning("OpenF1 sessions fetch failed: %s %s", type(e).__name__, e)
        data = None
    if data is None:
        # Free tier gets 401 from 30 min before a session to 30 min after it
        # (openf1.org, checked 2026-10-31); the season list is still valid then.
        return _last_sessions.get(key)
    _sessions_cache.set(key, data)
    _last_sessions[key] = data
    return data


async def fetch_session_result(session_key: int) -> list[dict] | None:
    """session_result rows for *session_key*, or None on failure. Never raises."""
    try:
        return await _get(f"session_result?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 session_result fetch failed: %s %s", type(e).__name__, e)
        return None


async def fetch_session_drivers(session_key: int) -> list[dict] | None:
    """drivers rows for *session_key* (1 h cache), or None on failure. Never raises."""
    key = str(session_key)
    cached = _drivers_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"drivers?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 drivers fetch failed: %s %s", type(e).__name__, e)
        return None
    if data:
        _drivers_cache.set(key, data)
    return data


async def fetch_race_control(session_key: int) -> list[dict] | None:
    """race_control rows for *session_key* (10 min cache), or None on failure. Never raises."""
    key = str(session_key)
    cached = _rc_cache.get(key)
    if cached is not None:
        return cached
    try:
        data = await _get(f"race_control?session_key={session_key}")
    except Exception as e:
        logger.warning("OpenF1 race_control fetch failed: %s %s", type(e).__name__, e)
        return None
    if data:
        _rc_cache.set(key, data)
    return data


_PEN_RE = re.compile(
    r"^FIA STEWARDS:\s*(?P<pen>.+?) FOR CAR \d+ \((?P<drv>[A-Z]{3})\)"
    r"(?: - (?P<reason>.*?))?\s*(?:\(\d\d:\d\d:\d\d\))?$"
)
_SEC_RE = re.compile(r"^(\d+) SECOND TIME PENALTY$")


def _penalty_text(msg: str) -> str:
    from utils.i18n import t as _t

    m = _PEN_RE.match(msg)
    if not m:
        return msg[:80]
    pen = m["pen"]
    sec = _SEC_RE.match(pen)
    if sec:
        kind = _t("f1_rc_sec").format(n=sec[1])
    elif pen.startswith("DRIVE THROUGH"):
        kind = "DT"
    elif pen.startswith(("STOP AND GO", "STOP-AND-GO", "STOP/GO")):
        kind = "SG"
    else:
        kind = pen.removesuffix(" PENALTY")
    text = _t("f1_rc_pen").format(drv=m["drv"], pen=kind)
    return f"{text} ({m['reason']})" if m["reason"] else text


def _row_time(r: dict) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(r.get("date")))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def filter_race_control(rows: list[dict] | None, keep_sc: bool = True) -> list[str]:
    """Whitelisted race_control events (SC/VSC, red flag, penalties) as 'L{lap} text', in time order.
    keep_sc=False drops SC/VSC: practice sessions run 1-3 minute VSC system tests (2026 season: 14).
    """
    from utils.i18n import t as _t

    out: list[str] = []
    last_red: datetime | None = None
    good = [r for r in rows or [] if isinstance(r, dict) and isinstance(r.get("message"), str)]
    for r in sorted(good, key=lambda x: str(x.get("date") or "")):
        msg = r["message"].strip().upper()
        red = False
        if r.get("category") == "SafetyCar" and "DEPLOYED" in msg:
            if not keep_sc:
                continue
            text = "VSC" if "VIRTUAL" in msg or msg.startswith("VSC") else "SC"
        # Word boundary: "CHEQUERED FLAG" contains the substring "RED FLAG".
        elif re.search(r"\bRED FLAG\b", msg) and "INFRINGEMENT" not in msg:
            text = _t("f1_rc_red")
            red = True
        elif msg.startswith("FIA STEWARDS:") and "PENALTY FOR CAR" in msg and "SERVED" not in msg:
            text = _penalty_text(msg)
            sk = r.get("session_key")
            if not _PEN_RE.match(msg) and sk not in _rc_warned:
                _rc_warned.add(sk)
                logger.warning("OpenF1 race_control: unparsed penalty row in session %s", sk)
        else:
            continue
        if red:
            # A race suspension arrives as a "RED FLAG" Flag row and a message row seconds apart.
            at = _row_time(r)
            if at and last_red and abs((at - last_red).total_seconds()) <= 120:
                continue
            last_red = at
        lap = r.get("lap_number")
        out.append(f"L{lap} {text}" if lap else text)
    return out


def format_race_control(rows: list[dict] | None, keep_sc: bool = True) -> str:
    """Card section: heading, at most 10 lines, then an overflow count; '' when nothing passes."""
    from utils.cards import heading
    from utils.i18n import t as _t

    lines = filter_race_control(rows, keep_sc)
    if not lines:
        return ""
    shown = lines[:10]
    if len(lines) > 10:
        shown.append(_t("f1_rc_more").format(n=len(lines) - 10))
    return "\n".join([heading(_t("f1_rc_hdr")), *shown])


def _is_pos(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def classified_count(results: list[dict] | None) -> int:
    """Number of rows with an int position."""
    return sum(1 for r in results or [] if _is_pos(r.get("position")))


def _segment(v, idx: int | None):
    # Qualifying returns [Q1, Q2, Q3] with None for segments not reached.
    if isinstance(v, list):
        return v[idx] if idx is not None and idx < len(v) else None
    return v


def _leader_segment(leader: dict) -> int | None:
    """Index of the leader's last timed qualifying segment; every row is shown in that segment."""
    dur = leader.get("duration")
    if not isinstance(dur, list):
        return None
    return next((i for i in range(len(dur) - 1, -1, -1) if dur[i] is not None), None)


def _shown_rows(session_name: str, classified: list[dict]) -> list[dict]:
    """Points finishers for Sprint, 5 for practice, 10 (Q3) otherwise."""
    if session_name == "Sprint":
        scored = [r for r in classified if (r.get("points") or 0) > 0]
        return scored or classified[:8]
    if session_name.startswith("Practice"):
        return classified[:5]
    return classified[:10]


def _lap_time(sec: float) -> str:
    ms = round(sec * 1000)
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    if h:
        return f"{h}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m}:{s:02d}.{ms:03d}"


def _time_text(row: dict, leader: bool, seg: int | None) -> str:
    val = _segment(row.get("duration") if leader else row.get("gap_to_leader"), seg)
    if isinstance(val, str):
        return val
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return ""
    return _lap_time(val) if leader else f"+{val:.3f}"


def format_session_result(
    gp: str,
    session_label: str,
    results: list[dict],
    drivers: list[dict] | None,
    session_name: str = "",
) -> "Card":
    """Non-race session result DM card: rows per _shown_rows, then the not-classified line."""
    from utils.cards import ACCENT_F1, Card
    from utils.i18n import t as _t

    by_no = {d.get("driver_number"): d for d in drivers or []}

    def who(num) -> dict:
        return by_no.get(num) or {}

    def code(num) -> str:
        return who(num).get("name_acronym") or f"#{num}"

    title = _t("f1_session_result_title").format(gp=gp, session=session_label).replace("**", "")
    lines = []
    classified = sorted(
        (r for r in results if _is_pos(r.get("position"))), key=lambda r: r["position"]
    )
    seg = _leader_segment(classified[0]) if classified else None
    for i, row in enumerate(_shown_rows(session_name, classified)):
        pos = row["position"]
        num = row.get("driver_number")
        d = who(num)
        line = f"{_PODIUM_MEDALS.get(pos, f'{pos}.')} **{code(num)}**"
        name, team = d.get("last_name"), d.get("team_name")
        if name:
            line += f" {name}"
        if team:
            line += f" · {team}"
        t = _time_text(row, leader=(i == 0), seg=seg)
        if t:
            line += f"  {t}"
        lines.append(line)

    out = []
    for row in results:
        if _is_pos(row.get("position")):
            continue
        flag = next((k for k in ("dsq", "dnf", "dns") if row.get(k)), None)
        item = code(row.get("driver_number"))
        out.append(f"{item} {_t('f1_' + flag)}" if flag else item)
    sections = ["\n".join(lines)] if lines else []
    if out:
        head = _t("f1_not_classified") if session_name == "Sprint" else _t("f1_no_time")
        sections.append(f"{head}: {' · '.join(out)}")
    podium = [f"{ln.split(' **')[0]} {ln.split('**')[1]}" for ln in lines[:3]]
    return Card(ACCENT_F1, title, sections=sections, summary=" · ".join([title, *podium]))
