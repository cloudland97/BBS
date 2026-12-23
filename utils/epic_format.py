"""Epic Games Store free-game card (Discord render layer)."""

from config import KST
from utils.cards import ACCENT_PANEL, Card
from utils.i18n import t as _t

_DESC_MAX = 120


def _kst(ts) -> str:
    return ts.astimezone(KST).strftime("%m/%d %H:%M")


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _DESC_MAX else text[: _DESC_MAX - 1].rstrip() + "…"


def format_epic_reminder(games: list[dict]) -> Card | None:
    """Card listing free games ending soon; None when `games` is empty."""
    if not games:
        return None
    sections = []
    for g in games:
        section = f"**{g['title']}**\n{_t('epic_reminder_line').format(time=_kst(g['end']))}"
        if g["url"]:
            section += f"\n-# \U0001f517 [{_t('epic_link')}]({g['url']})"
        sections.append(section)
    return Card(
        ACCENT_PANEL,
        _t("epic_reminder_title"),
        "",
        sections,
        summary=_t("epic_reminder_summary").format(n=len(games)),
    )


def format_epic_free(games: list[dict], upcoming: list[dict] | None = None) -> Card | None:
    """One section per free game, plus a trailing 'next free' section; None when `games` is empty."""
    if not games:
        return None
    title = _t("epic_title")
    sections = []
    for g in games:
        section = f"**{g['title']}**"
        if g["description"]:
            section += f"\n{_short(g['description'])}"
        if g["url"]:
            section += f"\n-# \U0001f517 [{_t('epic_link')}]({g['url']})"
        sections.append(section)
    if upcoming:
        sections.append(
            _t("epic_next").format(
                titles=" · ".join(g["title"] for g in upcoming),
                time=_kst(min(g["start"] for g in upcoming)),
            )
        )
    return Card(
        ACCENT_PANEL,
        title,
        _t("epic_until").format(time=_kst(min(g["end"] for g in games))),
        sections,
        summary=f"{title} · {' · '.join(g['title'] for g in games)}",
    )
