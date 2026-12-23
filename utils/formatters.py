import re
import unicodedata
from datetime import datetime

from config import FOOTBALL_DATA_TEAM_ID

from utils.cards import ACCENT_SPURS, Card, as_section, heading
from utils.i18n import t as _t, weekday_ko

_ABBREV_UNITS = ((1_000, "K"), (1_000_000, "M"), (1_000_000_000, "B"))


def abbrev_count(n: float, prefix: str = "") -> str:
    """Abbreviate with a K/M/B suffix to one decimal, rounding (1,500 -> 1.5K); a value
    rounding into the next unit is promoted (999,950 -> 1.0M, not 1000.0K)."""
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
    """Coerce an upstream reading to a number, or None when it carries no value
    (AQICN publishes a "-" placeholder instead of omitting a field)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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
    """Korean short name of a football-data team (full name, then shortName), else its shortName."""
    from utils.fotmob import ko_team_name

    team = team or {}
    full = team.get("name") or ""
    for raw in (full, re.sub(r"^AFC\s+|\s+A?FC$", "", full), team.get("shortName")):
        if raw and ko_team_name(raw) != raw:
            return ko_team_name(raw)
    return team.get("shortName") or team.get("name") or "?"


def format_previous_result(match: dict) -> str:
    """Single match result summary for bbtt (mobile-optimized)."""
    home_name = _ko_side(match.get("homeTeam"))
    away_name = _ko_side(match.get("awayTeam"))
    score = match.get("score", {}).get("fullTime", {})
    h = score.get("home") or 0
    a = score.get("away") or 0
    tournament = match.get("competition", {}).get("name", "?")
    comp_abbr = _COMP_ABBR.get(tournament, tournament)
    date_short = (match.get("utcDate") or "")[5:10].replace("-", "/")  # MM/DD

    is_home = match.get("homeTeam", {}).get("id") == FOOTBALL_DATA_TEAM_ID
    spurs_g = h if is_home else a
    opp_g = a if is_home else h
    icon = "✅" if spurs_g > opp_g else ("🟡" if spurs_g == opp_g else "❌")

    return (
        f"{_t('prev_result')} **{comp_abbr}** \u00b7 {date_short}\n"
        f"**{home_name} {h} - {a} {away_name}** {icon}"
    )


_OUTCOME_ICON = {"W": "✅", "D": "\U0001f7e1", "L": "❌"}


def _spurs_outcome(match: dict) -> str | None:
    score = (match.get("score") or {}).get("fullTime") or {}
    h = score.get("home")
    a = score.get("away")
    if h is None or a is None:
        return None
    is_home = (match.get("homeTeam") or {}).get("id") == FOOTBALL_DATA_TEAM_ID
    spurs_g = h if is_home else a
    opp_g = a if is_home else h
    return "W" if spurs_g > opp_g else ("D" if spurs_g == opp_g else "L")


def format_recent_form(matches: list[dict]) -> str:
    """Recent N-match form — W/D/L count + emoji (oldest to newest)."""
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
    """Recent head-to-head results (max 5, newest first) with W/D/L inline in header."""
    matches = h2h_data.get("matches", [])
    if not matches:
        return ""

    recent = sorted(matches, key=lambda m: m.get("utcDate", ""), reverse=True)[:5]

    outcomes = []
    match_lines = []
    for m in recent:
        home_name = _ko_side(m.get("homeTeam"))
        away_name = _ko_side(m.get("awayTeam"))
        score = (m.get("score") or {}).get("fullTime") or {}
        h = score.get("home")
        a = score.get("away")
        date_short = (m.get("utcDate") or "")[2:10].replace("-", "/")  # YY/MM/DD: spans seasons

        outcome = _spurs_outcome(m)
        if outcome:
            outcomes.append(outcome)
            match_lines.append(
                f"{_OUTCOME_ICON[outcome]} {date_short}  {home_name} {h}-{a} {away_name}"
            )
        else:
            match_lines.append(f"\u2753 {date_short}  {home_name} vs {away_name}")

    wins, draws, losses = (outcomes.count(k) for k in "WDL")
    w, d, l = _t("wins"), _t("draws"), _t("losses")
    header = f"{_t('h2h')}  {wins}{w} {draws}{d} {losses}{l}"
    return "\n".join([header] + match_lines)


def format_opponent_brief(standing_row: dict) -> str:
    """Opponent standing on one line, rank inline."""
    team_name = _ko_side(standing_row.get("team"))
    pos = standing_row.get("position", "?")
    return f"{_t('opp_hdr')} **{team_name}** ({pos}{_t('rank_sfx')})"


def _cells(text: str) -> int:
    """Terminal display width: East Asian wide/fullwidth chars take 2 cells."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def format_pl_full_standings(table: list, spurs_pos: int | None = None) -> str:
    """Full PL standings for all teams in a code block."""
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
    """League top 5 goals and assists; assists falls back to scorers."""
    lines: list[str] = []
    if not scorers:
        return ""
    top_goals = sorted(scorers, key=lambda s: s.get("goals") or 0, reverse=True)[:5]
    top_assists = sorted(assists or scorers, key=lambda s: s.get("assists") or 0, reverse=True)[:5]

    def _line(s: dict, key: str) -> str:
        from utils.fotmob import ko_player_name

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


def format_standings_mini(table: list, spurs_pos: int) -> str:
    """Spurs +/-n mini league table \u2014 delegates to format_pl_full_standings (identical output)."""
    return format_pl_full_standings(table, spurs_pos)


def next_fixture_line(fx: dict) -> str:
    """One next-fixture line; the ICS summary's own leading emoji is dropped."""
    start = fx["start_kst"]
    date_fmt = "%m/%d" if start.year == datetime.now(start.tzinfo).year else "%Y/%m/%d"
    when = start.strftime(f"{date_fmt} ({weekday_ko(start)}) %H:%M")
    from utils.ics import plain_match_title

    summary = plain_match_title(fx["summary"])
    return f"⚽ {summary} | {when} KST"


def format_result_message(
    match: dict,
    is_home: bool,
    standings_data: tuple[list, int | None],
    next_fixtures: list,
) -> Card:
    from utils.fotmob import ko_player_name, ko_team_name

    home_name = ko_team_name(match.get("homeTeam", {}).get("name", "?"))
    away_name = ko_team_name(match.get("awayTeam", {}).get("name", "?"))
    score_node = match.get("score", {})
    score = score_node.get("fullTime", {})
    home_score = score.get("home") or 0
    away_score = score.get("away") or 0
    tournament = match.get("competition", {}).get("name", "?")
    pk_suffix = ""
    winner = None
    if score_node.get("duration") == "PENALTY_SHOOTOUT":
        # fullTime adds the shootout kicks in (measured 2026-11-08 on 524100, 524102).
        regular = score_node.get("regularTime") or {}
        extra = score_node.get("extraTime") or {}
        pens = score_node.get("penalties") or {}
        home_score = (regular.get("home") or 0) + (extra.get("home") or 0)
        away_score = (regular.get("away") or 0) + (extra.get("away") or 0)
        pens_label = _t("pens_label")
        pk_suffix = f" ({pens_label} {pens.get('home') or 0}-{pens.get('away') or 0})"
        winner = score_node.get("winner")

    spurs_score = home_score if is_home else away_score
    opp_score = away_score if is_home else home_score

    if winner in ("HOME_TEAM", "AWAY_TEAM"):
        result_str = _t("win") if (winner == "HOME_TEAM") == is_home else _t("loss")
    elif spurs_score > opp_score:
        result_str = _t("win")
    elif spurs_score == opp_score:
        result_str = _t("draw")
    else:
        result_str = _t("loss")

    goal_lines = []
    goals = match.get("goals") or []
    if goals:
        spurs_goals, opp_goals = [], []
        for g in goals:
            scorer = ko_player_name((g.get("scorer") or {}).get("name", "?"))
            minute = g.get("minute", "?")
            team_id = (g.get("team") or {}).get("id")
            entry = f"{scorer} {minute}'"
            if team_id == FOOTBALL_DATA_TEAM_ID:
                spurs_goals.append(entry)
            else:
                opp_goals.append(entry)

        if spurs_goals:
            goal_lines.append(f"{_t('src_spurs')}: {' · '.join(spurs_goals)}")
        if opp_goals:
            opp_name = away_name if is_home else home_name
            goal_lines.append(f"{opp_name}: {' · '.join(opp_goals)}")

    mini_table, spurs_pos = standings_data if standings_data else ([], None)
    standings_str = format_standings_mini(mini_table, spurs_pos) if mini_table else ""
    if standings_str:
        standings_section = as_section(standings_str)
    elif spurs_pos is not None:
        standings_section = f"{_t('cur_rank')}: **#{spurs_pos}**"
    else:
        standings_section = ""

    return result_card(
        result_str,
        f"{home_name} {home_score} - {away_score} {away_name}{pk_suffix}",
        tournament,
        goal_lines,
        standings_section,
        [next_fixture_line(fx) for fx in next_fixtures or []],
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
    """Match result DM card; the result feeds (football-data, Pulselive, ESPN) build through here."""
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
