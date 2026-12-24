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
    if not games:
        return None
    title = _t("epic_title")
    same_end = len({g["end"] for g in games}) == 1
    sections = []
    for g in games:
        section = f"**{g['title']}**"
        if not same_end:
            section += f"\n{_t('epic_until').format(time=_kst(g['end']))}"
        if g["description"] and g["description"] != g["title"]:
            section += f"\n{_short(g['description'])}"
        if g["url"]:
            section += f"\n-# \U0001f517 [{_t('epic_link')}]({g['url']})"
        sections.append(section)
    if upcoming:
        by_start: dict = {}
        for g in sorted(upcoming, key=lambda g: g["start"]):
            by_start.setdefault(g["start"], []).append(g["title"])
        sections.append(
            "\n".join(
                _t("epic_next").format(titles=" · ".join(titles), time=_kst(start))
                for start, titles in by_start.items()
            )
        )
    return Card(
        ACCENT_PANEL,
        title,
        _t("epic_until").format(time=_kst(games[0]["end"])) if same_end else "",
        sections,
        summary=f"{title} · {' · '.join(g['title'] for g in games)}",
    )
