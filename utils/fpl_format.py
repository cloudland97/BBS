"""Absentee (injured / doubtful / suspended) lines for the Spurs lineup DM, from FPL data."""

import re
from datetime import date, datetime

from config import KST
from utils.fotmob import _name_key, ko_player_name, ko_team_name
from utils.i18n import t as _t

_MIN_OVERLAP = 5
_MAX_PER_TEAM = 8
_ABSENT_STATUSES = ("i", "d", "s")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_BACK_RE = re.compile(r"(?:Expected back|[Ss]uspended until) (\d{1,2}) ([A-Z][a-z]{2})")
# Checked in order; first hit wins.
_REASONS = (
    (re.compile(r"\bhamstring"), "inj_hamstring"),
    (re.compile(r"\bachilles"), "inj_achilles"),
    (re.compile(r"\badductor"), "inj_adductor"),
    (re.compile(r"\bconcussion"), "inj_concussion"),
    (re.compile(r"\bshoulder"), "inj_shoulder"),
    (re.compile(r"muscular|muscle"), "inj_muscular"),
    (re.compile(r"\bknee"), "inj_knee"),
    (re.compile(r"\bankle"), "inj_ankle"),
    (re.compile(r"\bcalf"), "inj_calf"),
    (re.compile(r"\bgroin"), "inj_groin"),
    (re.compile(r"\bthigh"), "inj_thigh"),
    (re.compile(r"\bquad"), "inj_quad"),
    (re.compile(r"\bheel"), "inj_heel"),
    (re.compile(r"\btoe"), "inj_toe"),
    (re.compile(r"\bfoot"), "inj_foot"),
    (re.compile(r"\bhip"), "inj_hip"),
    (re.compile(r"\bback"), "inj_back"),
    (re.compile(r"\bhead"), "inj_head"),
    (re.compile(r"\bleg"), "inj_leg"),
    (re.compile(r"\bill"), "inj_illness"),
    (re.compile(r"\bfatigue"), "inj_fatigue"),
    (re.compile(r"\bknock"), "inj_knock"),
    (re.compile(r"\bpersonal"), "inj_personal"),
)


def _surname(name: str) -> str:
    tokens = _name_key(name).split()
    return tokens[-1] if tokens else ""


def _player_keys(p: dict) -> set[str]:
    keys = {_surname(f"{p['first_name']} {p['second_name']}"), _surname(p["web_name"])}
    keys.discard("")
    return keys


def _in_lineup(p: dict, lineup_tokens: list[set[str]]) -> bool:
    # Surname anywhere in the name (surname-first "Yang Min-Hyeok" too) plus a matching
    # given-name initial, so "James Maddison" playing never hides an injured "Reece James".
    keys = _player_keys(p)
    given = _name_key(p["first_name"])[:1]
    for toks in lineup_tokens:
        if not keys & toks:
            continue
        rest = toks - keys
        if not rest or not given or any(t[0] == given for t in rest):
            return True
    return False


def team_absentees(fpl: dict, lineup_names: list[str]) -> list[dict]:
    """Unavailable players of the FPL team that best matches one side's lineup names.
    [] when no team overlaps by at least 5 names and clearly beats the runner-up."""
    lineup = {k for k in (_surname(n) for n in lineup_names) if k}
    lineup_tokens = [set(_name_key(n).split()) for n in lineup_names]
    by_team: dict[int, list[dict]] = {}
    for p in fpl["players"]:
        by_team.setdefault(p["team"], []).append(p)
    scores = []
    for team_id, players in by_team.items():
        keys = set().union(*(_player_keys(p) for p in players))
        scores.append((len(lineup & keys), team_id))
    scores.sort(reverse=True)
    if not scores or scores[0][0] < _MIN_OVERLAP:
        return []
    if len(scores) > 1 and scores[1][0] >= scores[0][0]:
        return []
    out = [
        p
        for p in by_team[scores[0][1]]
        if p["status"] in _ABSENT_STATUSES and not _in_lineup(p, lineup_tokens)
    ]
    out.sort(key=lambda p: (p["status"] == "d", p["news_added"] or ""))
    return out[:_MAX_PER_TEAM]


def fpl_season_start(today: date) -> date:
    """1 August of the season that contains today."""
    return date(today.year if today.month >= 8 else today.year - 1, 8, 1)


def _ko_name(p: dict) -> str:
    full = f"{p['first_name']} {p['second_name']}"
    ko = ko_player_name(full)
    if ko != full:
        return ko
    ko = ko_player_name(p["web_name"])
    return ko if ko != p["web_name"] else p["web_name"]


def _reason(p: dict) -> str:
    if p["status"] == "s":
        return _t("absent_suspended")
    # Only the part before " - " names the injury; "Expected back ..." alone must not read as "back".
    text = p["news"].split(" - ")[0].lower() if " - " in p["news"] else ""
    for pattern, key in _REASONS:
        if pattern.search(text):
            return _t(key)
    return _t("absent_injury")


def _since_date(news_added: str | None) -> date | None:
    if not news_added:
        return None
    try:
        added = datetime.fromisoformat(news_added.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return added.astimezone(KST).date() if added.tzinfo else added.date()


def format_absentee(p: dict, season_start: date) -> str:
    """'{Korean name} ({reason} · {chance} · {since} · {expected back})'."""
    parts = [_reason(p)]
    if p["status"] == "d" and isinstance(p["chance"], int) and p["chance"] < 100:
        parts.append(_t("absent_doubtful").format(pct=p["chance"]))
    since = _since_date(p["news_added"])
    if since is not None:
        if since <= season_start:
            parts.append(_t("absent_preseason"))
        else:
            parts.append(_t("absent_since").format(date=f"{since.month}/{since.day}"))
    back = _BACK_RE.search(p["news"])
    if back and back.group(2) in _MONTHS:
        month = _MONTHS.index(back.group(2)) + 1
        parts.append(_t("absent_back").format(date=f"{month}/{int(back.group(1))}"))
    return f"{_ko_name(p)} ({' · '.join(parts)})"


def absentees_section(fpl: dict | None, data: dict) -> str | None:
    """Absentee block for the lineup card, Spurs side first; None when nothing to show."""
    if fpl is None:
        return None
    season_start = fpl_season_start(datetime.now(KST).date())
    sides = [
        (data["home_team"], data["home_xi"] + data["home_bench"]),
        (data["away_team"], data["away_xi"] + data["away_bench"]),
    ]
    if "ottenham" in data["away_team"] and "ottenham" not in data["home_team"]:
        sides.reverse()
    lines = []
    for team, players in sides:
        absent = team_absentees(fpl, [p["name"] for p in players])
        if absent:
            names = ", ".join(format_absentee(p, season_start) for p in absent)
            lines.append(f"**{ko_team_name(team)}**: {names}")
    if not lines:
        return None
    return "\n".join([_t("lineup_absent"), *lines])
