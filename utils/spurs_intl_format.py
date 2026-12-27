from utils.cards import ACCENT_SPURS, Card
from utils.espn import ko_competition
from utils.i18n import t as _t_i18n
from utils.names_ko import ko_player_name, ko_team_name


def _player_line(p: dict) -> str:
    line = _t_i18n("spurs_intl_player").format(name=ko_player_name(p["name"]), minutes=p["minutes"])
    if p["goals"] > 0:
        line += f" ⚽{p['goals']}"
    if p["assists"] > 0:
        line += f" 🅰️{p['assists']}"
    return line


def _match_line(m: dict) -> str:
    teams = (
        f"{ko_team_name(m['home'])} {m['home_score']}-{m['away_score']} {ko_team_name(m['away'])}"
    )
    league = ko_competition(m["league"])
    return f"{teams} · {league}" if league else teams


def intl_match_section(m: dict) -> str:
    return "\n".join([_match_line(m), *map(_player_line, m["players"])])


def build_intl_card(sections: list[str]) -> Card:
    title = _t_i18n("spurs_intl_title")
    lines = " / ".join(s.partition("\n")[0] for s in sections)
    return Card(ACCENT_SPURS, title, sections=sections, summary=f"{title} {lines}")
