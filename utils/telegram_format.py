import re
from datetime import datetime

import discord

from config import KST
from utils.cards import ACCENT_MARKET, ACCENT_SPURS, Card
from utils.i18n import t as _t

_ROMANO_SIGNATURE_RE = re.compile(r"\s*— Fabrizio Romano \(@.*$", re.S)
_URL_RE = re.compile(r"https?://\S+")
_SPURS_RE = re.compile(r"\btottenham\b|\bspurs\b|#thfc\b", re.I)
_DEAL_RE = re.compile(
    r"here we go|\b(?:deals?|sign(?:s|ed|ing)?|contracts?|loan|bids?|clause|fee|medical|transfer|"
    r"appoint(?:s|ed|ment)?|talks|negotiations?|proposals?|personal terms|release|sack(?:s|ed)?|"
    r"agree(?:d|ment)?|join(?:s|ed|ing)?|targeting|targeted|interested)\b|"
    r"\bto (?:tottenham|spurs),",
    re.I,
)
_TRANSFER_TEXT_MAX = 1200

_BOM = chr(0xFEFF)
_DASH_LINE_RE = re.compile(r"[-–—]+")
_ITEM_NUMBER_RE = re.compile(r"\d+\.")
_OUTLOOK_RE = re.compile(r"^오늘[^\n]*(?:국내|코스피|국장)", re.M)
# The comma keeps out the same author's after-close note, whose first line starts the same way.
# Some recaps have another headline (2026-12-02) and are known only by the closing figures.
_US_BRIEF_RE = re.compile(
    r"\d{1,2}/\d{1,2}\s*미 증시,|\d{1,2}/\d{1,2}\s.*\(다우 [+-][\d.]+%, 나스닥 [+-][\d.]+%", re.S
)
_LEAD_MAX = 600
_OUTLOOK_MAX = 400


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _subtitle(by_key: str, ts: datetime) -> str:
    return f"{_t(by_key)} · {ts.astimezone(KST).strftime('%m/%d %H:%M KST')}"


def _link_line(label_key: str, url: str) -> str:
    return f"\n-# 🔗 [{_t(label_key)}]({url})"


def clean_transfer_text(text: str) -> str:
    return _URL_RE.sub("", _ROMANO_SIGNATURE_RE.sub("", text)).strip()


def is_spurs_transfer(text: str) -> bool:
    return bool(not text.startswith("RT @") and _SPURS_RE.search(text) and _DEAL_RE.search(text))


def format_spurs_transfer(post: dict) -> Card:
    text = discord.utils.escape_mentions(clean_transfer_text(post["text"]))
    title = _t("spurs_transfer_title")
    return Card(
        ACCENT_SPURS,
        title,
        _subtitle("spurs_transfer_by", post["ts"]),
        [_clip(text, _TRANSFER_TEXT_MAX) + _link_line("spurs_transfer_link", post["url"])],
        summary=f"{title} · {text.partition(chr(10))[0][:120]}",
    )


def clean_brief_text(text: str) -> str:
    lines = [line.rstrip() for line in text.strip(_BOM + " \t\n").split("\n")]
    kept = [line for line in lines if not _DASH_LINE_RE.fullmatch(line)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def is_kr_brief(text: str) -> bool:
    return text.startswith("[")


def is_us_brief(text: str) -> bool:
    return _US_BRIEF_RE.match(text) is not None


def _lead(paragraphs: list[str], limit: int) -> str:
    if not paragraphs:
        return ""
    taken = [_clip(paragraphs[0], limit)]
    for paragraph in paragraphs[1:]:
        if len("\n\n".join([*taken, paragraph])) > limit:
            break
        taken.append(paragraph)
    while len(taken) > 1 and _ITEM_NUMBER_RE.fullmatch(taken[-1]):
        taken.pop()
    return "\n\n".join(taken)


def _brief_card(post: dict, title_key: str, by_key: str, *, with_outlook: bool) -> Card:
    text = discord.utils.escape_mentions(clean_brief_text(post["text"]))
    first_line, _, body = text.partition("\n")
    headline = first_line.removeprefix("[").removesuffix("]").strip()
    paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
    # The analyst's own writing: at most 3/4 of a post is quoted, however short it is.
    lead = _lead(paragraphs, min(_LEAD_MAX, len(body) // 2))
    outlook = next((p for p in paragraphs if with_outlook and _OUTLOOK_RE.search(p)), "")
    sections = [f"**{headline}**" + (f"\n{lead}" if lead else "")]
    if outlook and outlook not in lead:
        sections.append("\n" + _clip(outlook, min(_OUTLOOK_MAX, len(body) // 4)))
    sections[-1] += _link_line("kr_brief_link", post["url"])
    title = _t(title_key)
    return Card(
        ACCENT_MARKET,
        title,
        _subtitle(by_key, post["ts"]),
        sections,
        summary=f"{title} · {headline}",
    )


def format_kr_brief(post: dict) -> Card:
    return _brief_card(post, "kr_brief_title", "kr_brief_by", with_outlook=True)


def format_us_brief(post: dict) -> Card:
    return _brief_card(post, "us_brief_title", "us_brief_by", with_outlook=False)
