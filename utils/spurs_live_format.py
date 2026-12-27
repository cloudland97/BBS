import logging

from utils.cards import ACCENT_SPURS, Card
from utils.i18n import t as _t_i18n
from utils.ics import ko_match_title
from utils.names_ko import ko_team_name
from utils.pulselive_lineup import _TOTTENHAM, envelope_score

logger = logging.getLogger(__name__)


def _score_line(
    envelope: dict | None, live_event: dict, feed_goals: dict[str, int] | None = None
) -> tuple[str, dict[str, int] | None]:
    if not envelope:
        logger.warning("live_score_loop: envelope unavailable, naming the fixture from ICS")
        return ko_match_title(live_event["summary"]), None
    home_team = envelope.get("homeTeam") or {}
    away_team = envelope.get("awayTeam") or {}
    hs = envelope_score(home_team)
    as_ = envelope_score(away_team)
    if hs < 0 or as_ < 0:
        score_str, scores = "? - ?", None
    else:
        tot_home = home_team.get("name", "") == _TOTTENHAM
        if feed_goals:
            home_side, away_side = ("tot", "opp") if tot_home else ("opp", "tot")
            hs = max(hs, feed_goals.get(home_side, 0))
            as_ = max(as_, feed_goals.get(away_side, 0))
        score_str = f"{hs} - {as_}"
        scores = {"tot": hs, "opp": as_} if tot_home else {"tot": as_, "opp": hs}
    home_name = ko_team_name(home_team.get("name", ""))
    away_name = ko_team_name(away_team.get("name", ""))
    return f"{home_name} {score_str} {away_name}", scores


def _goal_header(side: str, detail: str) -> str:
    # An Own row sits under the team it benefits and names the opposing scorer.
    is_tot = side == "tot"
    detail_lower = (detail or "").lower()
    if detail_lower == "own":
        return _t_i18n("own_goal") if is_tot else _t_i18n("own_goal_against")
    if detail_lower == "penalty":
        return _t_i18n("penalty") if is_tot else _t_i18n("concede_penalty")
    return _t_i18n("goal") if is_tot else _t_i18n("concede")


def _player_minute_line(player: str, minute: str) -> str:
    return f"{player} {minute}'" if player else f"{minute}'"


def _live_card(header: str, body: list[str], tail: str) -> Card:
    title = header.replace("**", "")
    sections = ["\n".join(body)] if body else []
    return Card(ACCENT_SPURS, title, sections=sections, summary=f"{title} {tail}".strip())


def _live_line(header: str, tail: str) -> str:
    return f"{header.replace('**', '')} {tail}".strip()


def _format_live_event(event: dict, score_line: str, own_label: str = "") -> tuple[str, str]:
    player = event["player"]
    minute = event["minute"]
    team = (
        (own_label or _t_i18n("src_spurs"))
        if event["side"] == "tot"
        else ko_team_name(event.get("team", ""))
    )

    if event["kind"] == "goal":
        who = _player_minute_line(player, minute)
        tail = f"{score_line} · {who}" if score_line else f"· {who}"
        if event["assist"]:
            tail += f" · {_t_i18n('assist')}: {event['assist']}"
        header = _goal_header(event["side"], event["detail"])
        return _live_line(header, tail), "goal_alert"

    if event["kind"] == "card":
        card_type = (event["detail"] or "").lower()
        is_red = card_type in ("straightred", "secondyellow")
        if card_type == "secondyellow":
            header = _t_i18n("second_yellow")
        else:
            header = _t_i18n("red_card") if is_red else _t_i18n("yellow_card")
        who = _player_minute_line(player, minute)
        head = f"{header} · {team}" if team else header
        return _live_line(head, f"· {who}"), "red_card" if is_red else "yellow_card"

    return _format_sub_group([event], own_label)


def _format_sub_group(subs: list[dict], own_label: str = "") -> tuple[str, str]:
    first = subs[0]
    team = (
        (own_label or _t_i18n("src_spurs"))
        if first["side"] == "tot"
        else ko_team_name(first.get("team", ""))
    )
    head = f"{_t_i18n('sub_alert')} · {team}" if team else _t_i18n("sub_alert")
    head = f"{head} {first['minute']}'"
    lines = []
    for e in subs:
        moves = [f"↑ {e['player']}"] if e["player"] else []
        if e["detail"]:
            moves.append(f"↓ {e['detail']}")
        if moves:
            lines.append("  ".join(moves))
    tail = f"· {' / '.join(lines)}" if lines else ""
    return _live_line(head, tail), "sub_alert"


def _format_goal_cancelled(score_line: str) -> tuple[Card, str]:
    note = _t_i18n("goal_cancelled_note")
    return _live_card(_t_i18n("goal_cancelled"), [f"**{score_line}**", note], score_line), (
        "goal_cancelled"
    )
