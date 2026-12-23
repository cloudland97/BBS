"""Tottenham MatchCentre message formatters."""

import logging

from utils.cards import ACCENT_SPURS, Card, as_section
from utils.fotmob import ko_player_name, ko_team_name
from utils.formatters import next_fixture_line, result_card
from utils.i18n import t as _t

logger = logging.getLogger(__name__)


def _fmt_player(p: dict) -> str:
    icons = ""
    if p["is_captain"]:
        icons += "©"
    if p["goals"] > 0:
        icons += "⚽" * p["goals"]
    if p["yellow"] > 0:
        icons += "🟨"
    if p["red"] > 0:
        icons += "🟥"
    if p["subbed_off"]:
        icons += "↓"
    if p["subbed_on"]:
        icons += "↑"
    suffix = f" {icons}" if icons else ""
    num = int(p["number"]) if str(p["number"]).isdigit() else 0
    name = ko_player_name(p["name"])
    # Escaped dot: Discord reads "31. X" lines as an ordered list and renumbers them 31, 32, ...
    return f"{num}\\. {name}{suffix}"


def _lineup_block(xi: list[dict], bench: list[dict], team: str, formation: str) -> str:
    lines = [f"**{team}** ({formation})" if formation else f"**{team}**"]
    lines += [_fmt_player(p) for p in xi]
    if bench:
        bench_str = ", ".join(
            f"{p['number']}.{ko_player_name(p['name'])}{'↑' if p['subbed_on'] else ''}"
            for p in bench
        )
        lines.append(f"{_t('bench')}: {bench_str}")
    return "\n".join(lines)


def _lineup_blocks(data: dict) -> list[str]:
    home = ko_team_name(data["home_team"])
    away = ko_team_name(data["away_team"])
    home_ours = "ottenham" in data["home_team"]
    away_ours = "ottenham" in data["away_team"]
    blocks = [
        _lineup_block(data["home_xi"], data["home_bench"], home, data["home_formation"]),
        _lineup_block(data["away_xi"], data["away_bench"], away, data["away_formation"]),
    ]
    if away_ours and not home_ours:
        blocks.reverse()
    return blocks


def _comp_round(data: dict) -> str:
    return f"{data['competition']} R{data['round']}" if data["round"] else data["competition"]


def format_matchcentre_lineup_message(data: dict) -> str:
    header = f"{_t('lineup')} · {_comp_round(data)}"
    return "\n\n".join([header, *_lineup_blocks(data)])


def matchcentre_lineup_card(data: dict, absentees: str | None = None) -> Card:
    """Lineup DM card: one section per team, Spurs first, then the absentee block if given."""
    title = _t("lineup").replace("**", "")
    sections = [as_section("\U0001f455 " + b) for b in _lineup_blocks(data)]
    if absentees:
        sections.append(as_section(absentees))
    return Card(
        accent=ACCENT_SPURS,
        title=title,
        subtitle=_comp_round(data),
        sections=sections,
        summary=f"{title} · {data['home_team']} vs {data['away_team']}",
    )


def format_matchcentre_result_message(
    result: dict,
    standings_str: str = "",
    next_fixture: dict | None = None,
) -> Card:
    home = ko_team_name(result["home_team"])
    away = ko_team_name(result["away_team"])
    hs = result["home_score"]
    as_ = result["away_score"]
    is_home = result["is_home_tot"]
    comp = result.get("competition", "")

    home_pens = result.get("home_pens")
    away_pens = result.get("away_pens")

    score_known = hs >= 0 and as_ >= 0
    score_str = f"{hs} - {as_}" if score_known else "? - ?"
    if (home_pens is None) != (away_pens is None):
        # Measured: the feed sends both keys or neither. One alone would silently
        # drop back to the level score and announce a decided tie as a draw.
        logger.warning("pulselive result: half a shootout tally (%s-%s)", home_pens, away_pens)
    if home_pens is not None and away_pens is not None:
        # The 90/120min score stays level after a shootout, so the tally is what
        # decides the tie and the level score alone would announce a draw.
        score_str += f" ({_t('pens_label')} {home_pens}-{away_pens})"
        hs, as_ = home_pens, away_pens
        score_known = True
    spurs_g = hs if is_home else as_
    opp_g = as_ if is_home else hs
    result_icon = (
        (_t("win") if spurs_g > opp_g else (_t("draw") if spurs_g == opp_g else _t("loss")))
        if score_known
        else None
    )

    home_sc = result.get("home_scorers", [])
    away_sc = result.get("away_scorers", [])
    goal_lines = []
    home_label = _t("src_spurs") if is_home else home
    away_label = away if is_home else _t("src_spurs")
    if home_sc:
        goal_lines.append(f"{home_label}: {' · '.join(home_sc)}")
    if away_sc:
        goal_lines.append(f"{away_label}: {' · '.join(away_sc)}")

    return result_card(
        result_icon,
        f"{home} {score_str} {away}",
        comp,
        goal_lines,
        as_section(standings_str) if standings_str else "",
        [next_fixture_line(next_fixture)] if next_fixture else [],
    )


def format_fotmob_result_card(
    result: dict, team_id: int, accent: int, next_fixture: dict | None
) -> Card:
    """Result DM from a parse_espn_result summary alone (no football-data / Pulselive)."""
    hs, as_, pens = result["hs"], result["as"], result["pens"]
    score_str = f"{hs} - {as_}"
    ours_home = result["home_id"] == team_id
    ours, opp = (hs, as_) if ours_home else (as_, hs)
    if pens:
        score_str += f" ({_t('pens_label')} {pens[0]}-{pens[1]})"
        ours, opp = pens if ours_home else pens[::-1]
    icon = _t("win") if ours > opp else (_t("draw") if ours == opp else _t("loss"))

    goal_lines = []
    for is_home in (ours_home, not ours_home):
        entries = [
            f"{g['name']} {g['minute']}'" + (f" {_t('og_suffix')}" if g["own"] else "")
            for g in result["goals"]
            if g["home"] == is_home
        ]
        if entries:
            goal_lines.append(
                f"{ko_team_name(result['home' if is_home else 'away'])}: {' · '.join(entries)}"
            )

    return result_card(
        icon,
        f"{ko_team_name(result['home'])} {score_str} {ko_team_name(result['away'])}",
        result["comp"],
        goal_lines,
        "",
        [next_fixture_line(next_fixture)] if next_fixture else [],
        accent,
    )
