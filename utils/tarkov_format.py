"""Escape from Tarkov news and server-status cards (Discord render layer)."""

import logging
import re
from datetime import datetime, timedelta, timezone

from config import KST
from utils.cards import ACCENT_PANEL, Card, heading
from utils.i18n import t as _t

logger = logging.getLogger(__name__)

_SURVEY_RE = re.compile(r"\b(survey|questionnaire)\b|опрос", re.I)
_PATCH_RE = re.compile(r"\bpatch\b", re.I)
_SALE_RE = re.compile(r"\b(sale|sales|discount|discounts)\b|%\s*off\b", re.I)
_TAG_RES = (
    (re.compile(r"\bwipe\b", re.I), "tarkov_tag_wipe"),
    (re.compile(r"\b(drops|twitch)\b", re.I), "tarkov_tag_drops"),
    (re.compile(r"\bevent\b", re.I), "tarkov_tag_event"),
)

# Clock times in status text; MSK is a fixed UTC+3 and the only zone named here besides UTC/GMT.
_CLOCK_RE = re.compile(
    r"\b(\d{1,2}):(\d{2})(?:\s*(?:-|–|—|to)\s*(\d{1,2}):(\d{2}))?"
    r"\s*(MSK|UTC|GMT)(?:\s?([+-]\d{1,2})(?![\d:]))?(?![A-Za-z0-9]|[+-]\d)"
)
_ZONE_OFFSET_H = {"MSK": 3, "UTC": 0, "GMT": 0}

_warned_naive_time = False


def classify_news(title: str, type_id: int | None) -> str | None:
    """i18n tag key for a news post, or None when it is a survey (skipped)."""
    if _SURVEY_RE.search(title):
        return None
    if type_id == 2 or _PATCH_RE.search(title):
        return "tarkov_tag_patch"
    if _SALE_RE.search(title):
        return "tarkov_tag_sale"
    for pattern, key in _TAG_RES:
        if pattern.search(title):
            return key
    return "tarkov_tag_news"


def _kst(ts: datetime) -> str:
    return ts.astimezone(KST).strftime("%m/%d %H:%M KST")


def format_tarkov_news(item: dict) -> Card | None:
    """DM card for a news item; None for surveys."""
    tag_key = classify_news(item["title"], item.get("type_id"))
    if tag_key is None:
        return None
    title = _t("tarkov_news_title").format(tag=_t(tag_key))
    section = f"**{item['title']}**"
    if item.get("text"):
        section += f"\n{item['text']}"
    if item.get("url"):
        section += f"\n-# \U0001f517 [{_t('tarkov_link')}]({item['url']})"
    return Card(
        ACCENT_PANEL,
        title,
        _kst(item["ts"]),
        [section],
        summary=f"{title} · {item['title']}",
    )


def format_tarkov_catchup(items: list[dict]) -> Card | None:
    """First-subscribe card: newest non-survey post in full, up to five more title-only."""
    shown = [it for it in items if classify_news(it["title"], it.get("type_id"))]
    if not shown:
        return None
    card = format_tarkov_news(shown[0])
    rest = shown[1:6]
    if card and rest:
        lines = [heading(_t("tarkov_catchup_title"))]
        lines += [f"{it['ts'].astimezone(KST).strftime('%m/%d')} {it['title']}" for it in rest]
        card.sections.append("\n".join(lines))
    return card


def parse_status_time(value: object) -> datetime | None:
    """Aware datetime from an ISO string or epoch milliseconds; a value without offset counts as UTC."""
    global _warned_naive_time
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value / 1000, timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        if not _warned_naive_time:
            _warned_naive_time = True
            logger.warning("tarkov status time %r has no offset; assuming UTC", value)
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def add_kst_clock_times(text: str, anchor: datetime) -> str:
    """Append the KST equivalent after each 'HH:MM[-HH:MM] MSK/UTC/GMT[+N]'; the date comes from `anchor`."""
    anchor_day = anchor.astimezone(KST).date()

    def repl(m: re.Match) -> str:
        h1, m1, h2, m2, zone_name, offset = m.groups()
        pairs = [(int(h1), int(m1))] + ([(int(h2), int(m2))] if h2 else [])
        if any(h > 23 or mi > 59 for h, mi in pairs):
            return m.group(0)
        zone = timezone(timedelta(hours=_ZONE_OFFSET_H[zone_name] + int(offset or 0)))
        base = anchor.astimezone(zone)
        parts = []
        prev = None
        for h, mi in pairs:
            local = base.replace(hour=h, minute=mi, second=0, microsecond=0)
            if prev is not None and local < prev:
                local += timedelta(days=1)
            prev = local
            kst = local.astimezone(KST)
            fmt = "%H:%M" if kst.date() == anchor_day else "%m/%d %H:%M"
            parts.append(kst.strftime(fmt))
        return f"{m.group(0)} ({'-'.join(parts)} KST)"

    return _CLOCK_RE.sub(repl, text)


def format_tarkov_status(msg: dict, mode: str = "start", solved_at: datetime | None = None) -> Card:
    """Status card: mode 'start', 'solved' (follow-up) or 'both' (start + end line, `solved_at` set).
    An unparseable start time is shown as the raw string."""
    start = parse_status_time(msg.get("time"))
    anchor = start or solved_at or datetime.now(timezone.utc)
    title = _t("tarkov_status_title")
    msg_type = int(msg.get("type") or 0)
    if msg_type >= 1:
        type_key = f"tarkov_status_{min(msg_type, 3)}"
        title += f" · {_t(type_key)}"
    content = add_kst_clock_times(str(msg.get("content") or "").strip(), anchor)
    lines = []
    if mode in ("start", "both"):
        lines.append(
            _t("tarkov_status_start").format(time=_kst(start) if start else msg.get("time"))
        )
    if mode in ("solved", "both") and solved_at:
        lines.append(_t("tarkov_status_solved").format(time=_kst(solved_at)))
    subtitle = " · ".join(lines)
    return Card(
        ACCENT_PANEL,
        title,
        subtitle,
        [content] if content else [],
        summary=f"{title} · {subtitle}",
    )
