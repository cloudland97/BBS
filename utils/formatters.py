import re
import unicodedata
from datetime import datetime, timezone

from config import FOOTBALL_DATA_TEAM_ID, KST
from utils.cards import ACCENT_SPURS, Card, as_section, heading
from utils.i18n import t as _t
from utils.i18n import weekday_ko
from utils.ics import plain_match_title
from utils.names_ko import ko_player_name, ko_team_name

_ABBREV_UNITS = ((1_000, "K"), (1_000_000, "M"), (1_000_000_000, "B"))


def abbrev_count(n: float, prefix: str = "") -> str:
    value = float(n)
    magnitude = abs(value)
    if magnitude < _ABBREV_UNITS[0][0]:
        return f"{prefix}{value:,.0f}"

    index = max(i for i, (unit, _s) in enumerate(_ABBREV_UNITS) if magnitude >= unit)
    unit, suffix = _ABBREV_UNITS[index]
    text = f"{value / unit:.1f}"
    if abs(float(text)) >= 1000 and index + 1 < len(_ABBREV_UNITS):
        index += 1
        unit, suffix = _ABBREV_UNITS[index]
        text = f"{value / unit:.1f}"
    if suffix == "K" and "." in text:
        text = text.rstrip("0").rstrip(".")
    return f"{prefix}{text}{suffix}"


def as_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_iso_utc(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


_COMP_ABBR = {
    "Premier League": "PL",
    "FA Cup": "FA",
    "EFL Cup": "LC",
    "UEFA Champions League": "UCL",
    "UEFA Europa League": "UEL",
    "UEFA Conference League": "ECL",
    "Championship": "CH",
}


def _ko_side(team: dict | None) -> str:
    team = team or {}
    full = team.get("name") or ""
    for raw in (full, re.sub(r"^AFC\s+|\s+A?FC$", "", full), team.get("shortName")):
        if raw and ko_team_name(raw) != raw:
            return ko_team_name(raw)
    return team.get("shortName") or team.get("name") or "?"


def _kst_date(utc_date: str | None, fmt: str) -> str:
    try:
        when = datetime.fromisoformat(utc_date or "")
    except ValueError:
        return ""
    return when.astimezone(KST).strftime(fmt)


def fd_score(match: dict) -> tuple[int | None, int | None, tuple[int, int] | None]:
    """(home, away, shootout tally or None) of a football-data match.

    fullTime adds the shootout kicks in (measured 2026-11-08 on 524100, 524102)."""
    node = match.get("score") or {}
    full = node.get("fullTime") or {}
    home, away = full.get("home"), full.get("away")
    if node.get("duration") != "PENALTY_SHOOTOUT" or home is None or away is None:
        return home, away, None
    kicks = node.get("penalties") or {}
    pens = (kicks.get("home") or 0, kicks.get("away") or 0)
    regular, extra = node.get("regularTime"), node.get("extraTime") or {}
    if not regular:
        return home - pens[0], away - pens[1], pens
    return (
        (regular.get("home") or 0) + (extra.get("home") or 0),
        (regular.get("away") or 0) + (extra.get("away") or 0),
        pens,
    )


def pens_suffix(pens: tuple[int, int] | None) -> str:
    return f" ({_t('pens_label')} {pens[0]}-{pens[1]})" if pens else ""


def format_previous_result(match: dict) -> str:
    home_name = _ko_side(match.get("homeTeam"))
    away_name = _ko_side(match.get("awayTeam"))
    h, a, pens = fd_score(match)
    tournament = match.get("competition", {}).get("name", "?")
    comp_abbr = _COMP_ABBR.get(tournament, tournament)
    date_short = _kst_date(match.get("utcDate"), "%m/%d")
    icon = _OUTCOME_ICON[_spurs_outcome(match) or "D"]

    return (
        f"{_t('prev_result')} **{comp_abbr}** \u00b7 {date_short}\n"
        f"**{home_name} {h or 0} - {a or 0} {away_name}**{pens_suffix(pens)} {icon}"
    )


_OUTCOME_ICON = {"W": "✅", "D": "\U0001f7e1", "L": "❌"}


def _spurs_outcome(match: dict) -> str | None:
    h, a, pens = fd_score(match)
    if h is None or a is None:
        return None
    is_home = (match.get("homeTeam") or {}).get("id") == FOOTBALL_DATA_TEAM_ID
    winner = (match.get("score") or {}).get("winner")
    if pens and winner in ("HOME_TEAM", "AWAY_TEAM"):
        return "W" if (winner == "HOME_TEAM") == is_home else "L"
    if pens:
        h, a = pens
    spurs_g = h if is_home else a
    opp_g = a if is_home else h
    return "W" if spurs_g > opp_g else ("D" if spurs_g == opp_g else "L")


def format_recent_form(matches: list[dict]) -> str:
    if not matches:
        return ""

    outcomes = [o for o in map(_spurs_outcome, matches) if o]
    wins, draws, losses = (outcomes.count(k) for k in "WDL")
    emojis = [_OUTCOME_ICON[o] for o in outcomes]

    emoji_str = "".join(reversed(emojis))
    w, d, l = _t("wins"), _t("draws"), _t("losses")
    return (
        f"**{_t('form_pre')} {len(emojis)}{_t('gp')}** "
        f"{wins}{w} {draws}{d} {losses}{l}\n{emoji_str}"
    )


def format_h2h_message(h2h_data: dict) -> str:
    matches = h2h_data.get("matches", [])
    if not matches:
        return ""

    recent = sorted(matches, key=lambda m: m.get("utcDate", ""), reverse=True)[:5]

    outcomes = []
    match_lines = []
    for m in recent:
        home_name = _ko_side(m.get("homeTeam"))
        away_name = _ko_side(m.get("awayTeam"))
        h, a, pens = fd_score(m)
        date_short = _kst_date(m.get("utcDate"), "%y/%m/%d")

        outcome = _spurs_outcome(m)
        if outcome:
            outcomes.append(outcome)
            match_lines.append(
                f"{_OUTCOME_ICON[outcome]} {date_short}  {home_name} {h}-{a} {away_name}"
                f"{pens_suffix(pens)}"
            )
        else:
            match_lines.append(f"\u2753 {date_short}  {home_name} vs {away_name}")

    wins, draws, losses = (outcomes.count(k) for k in "WDL")
    w, d, l = _t("wins"), _t("draws"), _t("losses")
    header = f"{_t('h2h')}  {wins}{w} {draws}{d} {losses}{l}"
    return "\n".join([header] + match_lines)


def format_opponent_brief(standing_row: dict) -> str:
    team_name = _ko_side(standing_row.get("team"))
    pos = standing_row.get("position", "?")
    return f"{_t('opp_hdr')} **{team_name}** ({pos}{_t('rank_sfx')})"


def _cells(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def format_pl_full_standings(table: list, spurs_pos: int | None = None) -> str:
    if not table:
        return ""
    lines = [_t("standings"), _t("standings_cols"), "```"]
    names = [_ko_side(r.get("team")) for r in table]
    width = max(_cells(n) for n in names)
    for row, name in zip(table, names):
        pos = row.get("position", "?")
        played = row.get("playedGames", "-")
        pts = row.get("points", "-")
        gd = row.get("goalDifference", 0)
        gd_str = f"+{gd}" if isinstance(gd, int) and gd > 0 else str(gd)
        marker = "\u25b8" if pos == spurs_pos else " "
        lines.append(
            f"{pos:>2}{marker} {name}{' ' * (width - _cells(name))} {played:>2} {pts:>3}p {gd_str:>4}"
        )
    lines.append("```")
    return "\n".join(lines)


def format_pl_scorers(scorers: list, assists: list | None = None) -> str:
    lines: list[str] = []
    if not scorers:
        return ""
    top_goals = sorted(scorers, key=lambda s: s.get("goals") or 0, reverse=True)[:5]
    top_assists = sorted(assists or scorers, key=lambda s: s.get("assists") or 0, reverse=True)[:5]

    def _line(s: dict, key: str) -> str:
        name = ko_player_name((s.get("player") or {}).get("name", "?"))
        team = _ko_side(s.get("team"))
        val = s.get(key) or 0
        return f"{val:>2}  {name} ({team})"

    lines.append(_t("pl_top_scorers"))
    lines.extend(_line(s, "goals") for s in top_goals)
    lines.append("")
    lines.append(_t("pl_top_assists"))
    lines.extend(_line(s, "assists") for s in top_assists)
    return "\n".join(lines)


def next_fixture_line(fx: dict) -> str:
    start = fx["start_kst"]
    date_fmt = "%m/%d" if start.year == datetime.now(start.tzinfo).year else "%Y/%m/%d"
    when = start.strftime(f"{date_fmt} ({weekday_ko(start)}) %H:%M")

    summary = plain_match_title(fx["summary"])
    return f"⚽ {summary} | {when} KST"


def fd_scorers(match_detail: dict) -> tuple[list[str], list[str]] | None:
    goals = match_detail.get("goals") or []
    if not goals:
        return None
    home_id = (match_detail.get("homeTeam") or {}).get("id")
    # Without both ids a goal cannot be placed; no scorer line beats one under the wrong team.
    if home_id is None or any((g.get("team") or {}).get("id") is None for g in goals):
        return None
    home: list[str] = []
    away: list[str] = []
    for g in goals:
        scorer = ko_player_name((g.get("scorer") or {}).get("name", "?"))
        entry = f"{scorer} {g.get('minute', '?')}'"
        if g.get("type") == "OWN":
            entry += f" {_t('og_suffix')}"
        (home if (g.get("team") or {}).get("id") == home_id else away).append(entry)
    return home, away


def format_result_message(
    match: dict,
    is_home: bool,
    standings_data: tuple[list, int | None],
    next_fixture: dict | None,
) -> Card:
    home_name = _ko_side(match.get("homeTeam"))
    away_name = _ko_side(match.get("awayTeam"))
    home_score, away_score, pens = fd_score(match)
    tournament = match.get("competition", {}).get("name", "?")
    result_str = _t({"W": "win", "D": "draw", "L": "loss"}[_spurs_outcome(match) or "D"])

    goal_lines = []
    scorers = fd_scorers(match)
    if scorers:
        spurs_goals, opp_goals = scorers if is_home else scorers[::-1]
        if spurs_goals:
            goal_lines.append(f"{_t('src_spurs')}: {' · '.join(spurs_goals)}")
        if opp_goals:
            opp_name = away_name if is_home else home_name
            goal_lines.append(f"{opp_name}: {' · '.join(opp_goals)}")

    mini_table, spurs_pos = standings_data
    standings_str = format_pl_full_standings(mini_table, spurs_pos)
    if standings_str:
        standings_section = as_section(standings_str)
    elif spurs_pos is not None:
        standings_section = f"{_t('cur_rank')}: **#{spurs_pos}**"
    else:
        standings_section = ""

    return result_card(
        result_str,
        f"{home_name} {home_score or 0} - {away_score or 0} {away_name}{pens_suffix(pens)}",
        tournament,
        goal_lines,
        standings_section,
        [next_fixture_line(next_fixture)] if next_fixture else [],
    )


def result_card(
    result_icon: str | None,
    score: str,
    comp: str,
    goal_lines: list[str],
    standings: str,
    next_lines: list[str],
    accent: int = ACCENT_SPURS,
) -> Card:
    end = _t("match_end").replace("**", "")
    title = f"{end} · {result_icon}" if result_icon else end
    sections = [f"**{score}**"]
    if goal_lines:
        sections.append("\n".join([heading(_t("goals_hdr")), *goal_lines]))
    if standings:
        sections.append(standings)
    if next_lines:
        sections.append("\n".join([heading(_t("next_fixture")), *next_lines]))
    return Card(accent, title, comp, sections, summary=f"{title} · {score}")
