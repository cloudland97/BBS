import functools
import logging
import re
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from config import F1_SKIP_GPS, KST

if TYPE_CHECKING:
    from utils.cards import Card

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


def bbf1_card(gp_name: str, sessions: list, standings: list[str]) -> "Card":
    from utils.cards import ACCENT_F1, Card, heading
    from utils.i18n import t as _t, weekday_ko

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
) -> "Card":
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
