import re
from datetime import datetime

from config import KST
from utils.cards import ACCENT_BOOTH, Card, heading
from utils.i18n import t as _t

_CATCHUP_MAX_LINES = 10
# The feed is asked for 100 events, so this never cuts a real post. Items past it are marked sent
# with the rest and never delivered: it only stops a feed gone wrong from sending every
# subscriber a hundred DMs of links (about 55 fit in one).
_MAX_LINKS = 100


def _format_kst_date(detected_at: str) -> str:
    if not detected_at:
        return ""
    try:
        dt = datetime.fromisoformat(detected_at)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=KST)
        return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return ""


def format_booth_alert(events: list[dict]) -> Card | None:
    if not events:
        return None

    first = events[0]
    title = first.get("title") or ""
    # Reposts carry only the source post number as a title.
    if re.fullmatch(r"DCInside #\d+", title):
        title = ""
    date_str = _format_kst_date(first.get("detectedAt") or "")
    if date_str:
        card_title = (
            f"\U0001f381 {int(date_str[5:7])}.{int(date_str[8:10])} {_t('card_booth_title')}"
        )
        subtitle = f"{_t('booth_alert_date')} {date_str[11:]} KST"
    else:
        card_title = f"\U0001f381 {_t('booth_alert_title')}"
        subtitle = ""

    lines = [f"**{title}**"] if title else []
    lines.append("-# " + _t("card_booth_items").format(n=len(events)))
    if len(events) > _MAX_LINKS:
        lines.append(f"+{len(events) - _MAX_LINKS}")
    summary = f"\U0001f381 {_t('card_booth_title')}" + (f" · {title}" if title else "")
    return Card(
        ACCENT_BOOTH,
        card_title,
        subtitle,
        ["\n".join(lines)],
        summary=summary,
        links=[event["url"] for event in events[:_MAX_LINKS]],
    )


def format_booth_catchup(groups: list[list[dict]]) -> Card | None:
    if not groups:
        return None

    card = format_booth_alert(groups[-1])

    rest = groups[:-1]
    if rest:
        lines = [heading(_t("booth_catchup_more"))]
        newest = list(reversed(rest))
        for group in newest[:_CATCHUP_MAX_LINES]:
            first = group[0]
            date_str = _format_kst_date(first.get("detectedAt") or "")
            date_prefix = f"{int(date_str[5:7])}.{int(date_str[8:10])} " if date_str else ""
            lines.append(
                f"\U0001f381 {date_prefix}{first.get('title') or ''} · {_t('booth_catchup_count').format(n=len(group))}"
            )
        if len(newest) > _CATCHUP_MAX_LINES:
            lines.append(f"+{len(newest) - _CATCHUP_MAX_LINES}")
        card.sections.append("\n".join(lines))

    return card
