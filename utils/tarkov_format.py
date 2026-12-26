import logging
import re
from datetime import datetime, timedelta, timezone

import discord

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

_NEWS_TAG = "tarkov_tag_news"
_TELEGRAM_TEXT_MAX = 1200
_CODE_REWARD_MAX = 150
_CODE_MODE_COUNT = 3
# Arena is still versioned 0.x; the main game left 0.x at release.
_ARENA_RE = re.compile(
    r"#TarkovArena|Tarkov: Arena|\bMINICUP\b|\bGROUP [A-Z]\b|SniperPoint|\bupdate 0\.\d", re.I
)
_SERVER_WORK_RE = re.compile(
    r"technical update|maintenance on|technical maintenance|installation of (?:patch|update)", re.I
)
_RELEASE_RE = re.compile(
    r"With the release of (?:update|patch) \d[^\n]{0,80}\bseason\b[^\n]{0,40}\b(?:begins|has begun)\b",
    re.I,
)
_SITE_NEWS_LINKS = (
    "escapefromtarkov.com/news/",
    "escapefromtarkov.com/purchase",
    "store.steampowered.com/",
    "gift-card.tarkov.com",
)

_CLOCK_RE = re.compile(
    r"\b(\d{1,2}):(\d{2})(?:\s*(?:-|–|—|to)\s*(\d{1,2}):(\d{2}))?"
    r"\s*(MSK|UTC|GMT)(?:\s?([+-]\d{1,2})(?![\d:]))?(?![A-Za-z0-9]|[+-]\d)"
)
_ZONE_OFFSET_H = {"MSK": 3, "UTC": 0, "GMT": 0}

_warned_naive_time = False


def classify_news(title: str, type_id: int | None) -> str | None:
    if _SURVEY_RE.search(title):
        return None
    if type_id == 2 or _PATCH_RE.search(title):
        return "tarkov_tag_patch"
    if _SALE_RE.search(title):
        return "tarkov_tag_sale"
    for pattern, key in _TAG_RES:
        if pattern.search(title):
            return key
    return _NEWS_TAG


def _kst(ts: datetime) -> str:
    return ts.astimezone(KST).strftime("%m/%d %H:%M KST")


def format_tarkov_news(item: dict) -> Card | None:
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


def telegram_skip_reason(post: dict) -> str | None:
    """Tuned on the 100 posts of 2026-11-05..12-22; a rule that misses lets a duplicate through, not a loss."""
    text = post["text"]
    if _ARENA_RE.search(text) and "#escapefromtarkov" not in text.lower():
        return "arena"
    if any(part in link for link in post["links"] for part in _SITE_NEWS_LINKS):
        return "on the site news"
    if _RELEASE_RE.match(text):
        return "patch notes intro"
    planned = "planning to" in text.lower()
    if len(text) < 250 and _SERVER_WORK_RE.search(text) and not planned:
        return "server status"
    if _SURVEY_RE.search(text[:120]) or text.startswith("In this video"):
        return "promo"
    if len(re.sub(r"#\w+|https?://\S+", "", text).strip()) < 90 and not planned:
        return "too short"
    return None


def format_tarkov_telegram(post: dict) -> Card:
    text = post["text"]
    title = _t("tarkov_news_title").format(tag=_t(classify_news(text[:200], None) or _NEWS_TAG))
    first_line = text.partition("\n")[0]
    if len(text) > _TELEGRAM_TEXT_MAX:
        text = text[: _TELEGRAM_TEXT_MAX - 1].rstrip() + "…"
    link = f"-# \U0001f517 [{_t('tarkov_telegram_link')}]({post['url']})"
    return Card(
        ACCENT_PANEL,
        title,
        _kst(post["ts"]),
        [f"{text}\n{link}"],
        summary=f"{title} · {first_line[:120]}",
    )


def _code_reward(entry: dict, notes: dict[str, str]) -> str:
    text = re.sub(r"https?://\S+", "", notes.get(entry["note_key"] or "", ""))
    text = " ".join(text.split())
    if len(text) > _CODE_REWARD_MAX:
        text = text[: _CODE_REWARD_MAX - 1].rstrip() + "…"
    if not text:
        return ""
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def format_tarkov_code(entry: dict, notes: dict[str, str]) -> Card:
    code, modes = entry["code"], entry["modes"]
    reward = _code_reward(entry, notes)
    title = _t("tarkov_code_title")
    lines = [f"```\n{code}\n```"]
    if len(modes) == _CODE_MODE_COUNT:
        lines.append(_t("tarkov_code_all_modes"))
    elif modes:
        names = " · ".join(_t("tarkov_code_mode_" + m) for m in modes)
        lines.append(_t("tarkov_code_only").format(modes=names))
    else:
        lines.append(_t("tarkov_code_mode_unknown"))
    if reward:
        lines.append(_t("tarkov_code_reward").format(reward=reward))
    else:
        lines.append(_t("tarkov_code_reward_unknown"))
    lines.append(_t("tarkov_code_hint"))
    lines.append(f"-# \U0001f517 [{_t('tarkov_code_link')}](https://tarkovcodes.pages.dev/#{code})")
    return Card(
        ACCENT_PANEL,
        title,
        "",
        ["\n".join(lines)],
        summary=f"{title} · {code}" + (f" · {reward}" if reward else ""),
    )


def format_tarkov_catchup(items: list[dict]) -> Card | None:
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
