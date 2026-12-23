"""Booth free-asset alert formatter (Discord render layer)."""

from datetime import datetime

from config import KST
from utils.cards import ACCENT_BOOTH, Card, heading
from utils.i18n import t as _t

_CATCHUP_MAX_LINES = 10


def _format_kst_date(detected_at: str) -> str:
    """RFC 3339 timestamp as a KST date; no offset is read as KST (detectedAt is always +09:00)."""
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
    """DM card for one source-post group of Booth events (oldest-first, see group_events_by_source).

    Product URLs go in the content line: Discord unfurls links in content, never inside an embed."""
    if not events:
        return None

    first = events[0]
    title = first.get("title") or ""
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
    summary = f"\U0001f381 {_t('card_booth_title')}" + (f" · {title}" if title else "")
    return Card(
        ACCENT_BOOTH,
        card_title,
        subtitle,
        ["\n".join(lines)],
        summary=summary,
        links=[event["url"] for event in events],
    )


def format_booth_catchup(groups: list[list[dict]]) -> Card | None:
    """First-subscribe catch-up card: newest group in full, earlier groups title-only (oldest-first)."""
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
