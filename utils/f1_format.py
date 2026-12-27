import functools
import logging
import re
from datetime import datetime, timedelta

from config import F1_SKIP_GPS, KST
from utils.cards import ACCENT_F1, Card, heading
from utils.formatters import parse_iso_utc
from utils.i18n import t as _t
from utils.i18n import weekday_ko

logger = logging.getLogger(__name__)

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
    row = _f1_match(summary)
    return f"🏎 F1 {_t(row[1])}" if row else "🏎 F1"


def f1_session_short(summary: str) -> str:
    row = _f1_match(summary)
    if row:
        return row[2] or _t(row[1])
    return summary.split(" - ")[-1].strip() if " - " in summary else summary


def f1_is_race(summary: str) -> bool:
    row = _f1_match(summary)
    return bool(row) and row[1] == "f1_race"


def f1_gp_name(summary: str) -> str:
    if " - " in summary:
        return summary.split(" - ")[0].strip()
    return summary


_F1_SKIP_ENTRY = re.compile(r"(\d{4})\s*:\s*(\S.*)")


@functools.lru_cache(maxsize=4)
def _parse_f1_skips(entries: frozenset[str]) -> tuple[tuple[int, str], ...]:
    parsed = [m for m in map(_F1_SKIP_ENTRY.fullmatch, entries) if m]
    # Never fall back to matching without a year: it would mute the same GP next season.
    # The value stays out of the message: this line goes to Telegram and env values can be secret.
    if len(parsed) < len(entries):
        logger.error(
            "F1_SKIP_GPS: %d entry(ies) ignored, expected YEAR:NAME, e.g. 2026:Bahrain",
            len(entries) - len(parsed),
        )
    return tuple((int(m[1]), m[2].lower()) for m in parsed)


def f1_skipped(ev: dict) -> bool:
    summary, year = ev["summary"].lower(), ev["start_kst"].year
    return any(y == year and n in summary for y, n in _parse_f1_skips(frozenset(F1_SKIP_GPS)))


def find_next_gp_sessions(events) -> tuple[str, list] | tuple[None, None]:
    now = datetime.now(KST)
    groups: dict[str, list] = {}
    for ev in events:
        if f1_skipped(ev):
            continue
        groups.setdefault(f1_gp_name(ev["summary"]), []).append(ev)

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


def bbf1_card(gp_name: str, sessions: list, standings: list[str]) -> Card:
    lines = [heading(_t("card_f1_sched"))]
    now = datetime.now(KST)
    for ev in sessions:
        t = ev["start_kst"].strftime(f"%m/%d ({weekday_ko(ev['start_kst'])}) %H:%M")
        line = f"{f1_session_short(ev['summary'])} {t}"
        done = ev["start_kst"] + timedelta(hours=3) < now
        lines.append(f"~~{line}~~" if done else f"**{line}**")
    return Card(ACCENT_F1, f"\U0001f3ce {gp_name}", "KST", ["\n".join(lines), *standings])


_PODIUM_MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}


def format_f1_race_result(
    race_data: dict,
    sent_positions: dict[str, int] | None = None,
    extra_section: str = "",
    points_only: bool = False,
) -> Card:
    round_no = race_data.get("round", "")
    race_name = race_data.get("raceName", "")
    results = race_data.get("results", [])

    gp_label = f"R{round_no} {race_name}" if round_no else race_name
    if sent_positions is None:
        title = _t("f1_result_title").format(gp=gp_label).replace("**", "")
        subtitle = _t("f1_grid_legend")
    else:
        title = f"{_t('f1_result_revised').replace('**', '')} · {gp_label}"
        subtitle = _t("f1_result_points_note" if points_only else "f1_result_revised_note")
    lines = []

    classified = [e for e in results if str(e.get("positionText", "")).isdigit()]
    scored = [e for e in classified if f1_points(e.get("points")) > 0]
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


def f1_points(v) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _grid_suffix(grid, pos: int) -> str:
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


def f1_standings_card(drivers: list, constructors: list, round_no, **deltas) -> Card:
    title = _t("card_f1_standings_title")
    top = [f"{e.get('Driver', {}).get('code', '???')} {e.get('points', '?')}" for e in drivers[:3]]
    return Card(
        accent=ACCENT_F1,
        title=title,
        sections=f1_standings_sections(drivers, constructors, round_no, **deltas),
        summary=" · ".join([title, *top]),
    )


def format_circuit_card(card: dict) -> str:
    facts = " · ".join(
        [
            _t("f1_card_first").format(year=card.get("first_year")),
            f"{card.get('laps')}{_t('f1_laps_unit')}",
            f"{card.get('length_km')}km",
            _t("f1_card_total").format(km=card.get("distance_km")),
        ]
    )
    lines = [f"🏟 **{card.get('name', '')}**", facts]
    record = card.get("lap_record")
    if record:
        lines.append(
            f"{_t('f1_card_lap_record')} {record['time']} · {record['driver']} ({record['year']})"
        )
    winner = card.get("prev_winner")
    if winner:
        lines.append(f"{_t('f1_card_prev_winner')} {winner['driver']} ({winner['year']})")
    return "\n".join(lines)


_rc_warned: set = set()

_PEN_RE = re.compile(
    r"^FIA STEWARDS:\s*(?P<pen>.+?) FOR CAR \d+ \((?P<drv>[A-Z]{3})\)"
    r"(?: - (?P<reason>.*?))?\s*(?:\(\d\d:\d\d:\d\d\))?$"
)
_SEC_RE = re.compile(r"^(\d+) SECOND TIME PENALTY$")


def _penalty_text(msg: str) -> str:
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


def filter_race_control(rows: list[dict] | None, keep_sc: bool = True) -> list[str]:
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
            at = parse_iso_utc(r.get("date"))
            if at and last_red and abs((at - last_red).total_seconds()) <= 120:
                continue
            last_red = at
        lap = r.get("lap_number")
        out.append(f"L{lap} {text}" if lap else text)
    return out


def format_race_control(rows: list[dict] | None, keep_sc: bool = True) -> str:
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
    return sum(1 for r in results or [] if _is_pos(r.get("position")))


def _segment(v, idx: int | None):
    if isinstance(v, list):
        return v[idx] if idx is not None and idx < len(v) else None
    return v


def _leader_segment(leader: dict) -> int | None:
    dur = leader.get("duration")
    if not isinstance(dur, list):
        return None
    return next((i for i in range(len(dur) - 1, -1, -1) if dur[i] is not None), None)


def _shown_rows(session_name: str, classified: list[dict]) -> list[dict]:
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
) -> Card:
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
