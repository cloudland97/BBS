"""Presenter helpers for utility commands."""

from utils import (
    fetch_morning_briefing,
    format_morning_message,
    get_morning_cities,
    get_morning_intl,
)
from utils.cards import Card
from utils.i18n import t as _t

_CATEGORY_CMDS: dict[str, list[tuple[str, str]]] = {
    "sports": [
        ("bbs_btn_spurs", "bbtt"),
        ("bbs_btn_f1", "bbf1"),
        ("bbs_btn_pubg", "bbpg"),
    ],
    "market": [
        ("bbs_btn_market", "bbmk"),
        ("bbs_btn_ark", "bbark"),
        ("bbs_btn_tsy", "bbmstr"),
    ],
    "daily": [("bbs_btn_morning", "bbday")],
}

_CATEGORY_CONTENT_KEYS: dict[str, list[str]] = {
    "sports": ["bbs_line_spurs", "bbs_line_f1", "bbs_line_pubg"],
    "market": ["bbs_line_market", "bbs_line_ark", "bbs_line_tsy"],
    "daily": ["bbs_line_morning"],
}


def get_category_commands() -> dict[str, list[tuple[str, str]]]:
    return _CATEGORY_CMDS


def build_bbs_content(category: str = "daily") -> str:
    """Return the /bbs panel body for one category."""
    return "\n".join(_t(k) for k in _CATEGORY_CONTENT_KEYS[category])


async def fetch_bbday_content(
    uid: int, title_key: str = "card_morning_title", *, special_timeout: float | None = None
) -> Card:
    """Fetch and build the morning briefing card for one user."""
    cities = get_morning_cities(uid) or None
    special, intl_results, city_rows, foreign_holidays = await fetch_morning_briefing(
        cities, get_morning_intl(uid), special_timeout=special_timeout, budget=4.0
    )
    return format_morning_message(
        special, intl_results, city_rows, foreign_holidays=foreign_holidays, title_key=title_key
    )
