import re

from utils.cards import Card
from utils.f1_format import _f1_match, f1_gp_name
from utils.i18n import t as _t
from utils.i18n import weekday_ko
from utils.ics import _MATCH_SPLIT, plain_match_title


def venue_line(match: str, location: str) -> str:
    if not location:
        return ""
    parts = [p.strip() for p in location.split(",") if p.strip()]
    venue = parts[0] if len(parts) == 1 else f"{parts[0]}, {parts[-1]}"
    sides = _MATCH_SPLIT.split(match)
    if len(sides) != 2:
        return f"\U0001f3df {venue}"
    home = re.sub(r"^\W+", "", sides[0]).strip()
    return f"\U0001f3df {venue} · " + _t("venue_home").format(team=home)


def notify_card(prefix: str, title: str, ev, sections: list[str], accent: int) -> Card:
    start = ev["start_kst"]
    when = start.strftime(f"%m/%d ({weekday_ko(start)}) %H:%M")
    match = re.sub(r"^\W+", "", ev["summary"])
    if title and _f1_match(match):
        match = f1_gp_name(match).removeprefix("F1 ").strip()
    elif not title:
        match = plain_match_title(match)
    head = f"**{title}**\n{match}" if title else f"**{match}**"
    if not title and (venue := venue_line(match, ev.get("location", ""))):
        head += f"\n{venue}"
    return Card(
        accent=accent,
        title=prefix,
        subtitle=f"{_t('kickoff')} {when} KST",
        sections=[head, *sections],
        summary=" · ".join([prefix, *([title] if title else []), match, when]),
    )
