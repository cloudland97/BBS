import re
from datetime import datetime

from config import KST
from utils.cards import ACCENT_BLUEARCHIVE, Card, heading
from utils.i18n import t as _t

_CATEGORY_RE = re.compile(r"^\s*\[([^\]]+)\]\s*")

_OFFLINE_MARKERS = ("오프라인", "프로모", "마라톤")


def _extract_category(title: str) -> tuple[str, str]:
    match = _CATEGORY_RE.match(title)
    if not match:
        return "", title.strip()
    category = match.group(1).strip()
    body = title[match.end() :].strip()
    return category, body


def _is_offline_event(title: str) -> bool:
    return any(marker in title for marker in _OFFLINE_MARKERS)


# Nexon's forum API publishes createDate in unix SECONDS (10 digits), not
# milliseconds. A 13-digit value is still normalized, so a unit change
# upstream degrades gracefully rather than showing 1970 on every card.
_MS_TIMESTAMP_MIN = 10**12


def _to_unix_seconds(create_date: int) -> int:
    return create_date // 1000 if create_date >= _MS_TIMESTAMP_MIN else create_date


def _format_kst_date(create_date: int) -> str:
    if not create_date:
        return ""
    try:
        return datetime.fromtimestamp(_to_unix_seconds(create_date), KST).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OverflowError, OSError):
        return ""


def format_bluearchive_alert(thread: dict) -> Card:
    title = thread.get("title") or ""
    url = thread.get("url") or ""
    create_date = int(thread.get("create_date") or 0)

    category, body = _extract_category(title)
    is_offline = _is_offline_event(title)
    marker = "\U0001f534" if is_offline else "\U0001f338"

    date_str = _format_kst_date(create_date)
    if date_str:
        card_title = f"{marker} {int(date_str[5:7])}.{int(date_str[8:10])} {_t('card_ba_title')}"
    else:
        card_title = f"{marker} {_t('ba_alert_title')}"
    subtitle = " · ".join(p for p in (category, f"{date_str[11:]} KST" if date_str else "") if p)

    section = f"**{body or title}**" if (body or title) else ""
    if url:
        section += f"\n-# \U0001f517 [{_t('ba_alert_link')}]({url})"

    return Card(
        ACCENT_BLUEARCHIVE,
        card_title,
        subtitle,
        [section],
        summary=f"{marker} {_t('card_ba_title')}"
        + (f" · {body or title}" if body or title else ""),
    )


def format_bluearchive_catchup(threads: list[dict]) -> Card | None:
    if not threads:
        return None

    card = format_bluearchive_alert(threads[0])

    rest = threads[1:6]
    if rest:
        lines = [heading(_t("ba_catchup_more"))]
        for thread in rest:
            title = thread.get("title") or ""
            _, body = _extract_category(title)
            marker = "\U0001f534" if _is_offline_event(title) else "\U0001f338"
            date_str = _format_kst_date(int(thread.get("create_date") or 0))
            date_prefix = f"{int(date_str[5:7])}.{int(date_str[8:10])} " if date_str else ""
            lines.append(f"{marker} {date_prefix}{body or title}")
        card.sections.append("\n".join(lines))

    return card
