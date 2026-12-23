"""Presenter helpers for the bbup subscription panel."""

import asyncio
import logging
from typing import Any

from config import KOR_NT_ICS_URL, SPURS_ICS_URL
from utils import (
    fetch_ics_bytes_cached,
    fetch_market_data,
    fetch_spurs_recent_matches,
    find_next_event,
    format_previous_result,
    get_morning_cities,
    parse_events,
)
from utils.i18n import t as _t, weekday_ko
from utils.ics import plain_match_title

logger = logging.getLogger(__name__)


class _SendCounter:
    def __init__(self, user: Any) -> None:
        self._user = user
        self.sent = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._user, name)

    async def send(self, *args: Any, **kwargs: Any) -> Any:
        msg = await self._user.send(*args, **kwargs)
        self.sent += 1
        return msg


async def _send_card(user: Any, card: Any) -> None:
    from utils.cards import card_embed

    for content, embed in card_embed(card):
        await user.send(content=content, embed=embed)


def _next_match_text(ev: dict) -> str:
    kickoff_str = ev["start_kst"].strftime(f"%Y-%m-%d ({weekday_ko(ev['start_kst'])}) %H:%M")
    return (
        f"{_t('next_match')}\n**{plain_match_title(ev['summary'])}**\n"
        f"{_t('start_kst')}: {kickoff_str} (KST)"
    )


async def _welcome_market(user: Any) -> None:
    from utils.market_format import build_market_card

    from utils.market_presenters import fetch_market_extras

    data, treasury = await asyncio.gather(
        fetch_market_data(max_stale_s=15 * 60),
        fetch_market_extras(budget=3.0),
        return_exceptions=True,
    )
    if isinstance(data, BaseException):
        raise data
    if isinstance(treasury, BaseException):
        treasury = {}
    await _send_card(user, build_market_card(data, _t("bbdm_instant"), treasury=treasury))


async def _welcome_ark(user: Any) -> None:
    from utils.market_presenters import fetch_bbark_content

    card = await fetch_bbark_content(traded_only=True)
    await _send_card(user, card)


async def _welcome_spurs(user: Any) -> None:
    spurs_bytes, recent_matches = await asyncio.gather(
        fetch_ics_bytes_cached(SPURS_ICS_URL),
        fetch_spurs_recent_matches(1),
    )
    events = parse_events(spurs_bytes)
    spurs_ev = find_next_event(events)
    parts = []
    if recent_matches:
        parts.append(format_previous_result(recent_matches[0]))
    if spurs_ev:
        parts.append(_next_match_text(spurs_ev))
    if parts:
        await user.send("\n\n".join(parts))


async def _welcome_kor_nt(user: Any) -> None:
    kor_ev = find_next_event(parse_events(await fetch_ics_bytes_cached(KOR_NT_ICS_URL)))
    if kor_ev:
        await user.send(_next_match_text(kor_ev))


async def _welcome_f1(user: Any) -> None:
    from commands_sports import _fetch_bbf1_content

    card, _ = await _fetch_bbf1_content()
    if card:
        await _send_card(user, card)


async def _welcome_treasury(user: Any) -> None:
    from utils.cards import card_embed
    from utils.market_presenters import fetch_bbbit_content
    from utils.market_views import TreasuryMoreView

    card, has_filings = await fetch_bbbit_content()
    parts = card_embed(card)
    for idx, (content, embed) in enumerate(parts):
        if has_filings and idx == len(parts) - 1:
            more_view = TreasuryMoreView(user.id)
            more_view.message = await user.send(content=content, embed=embed, view=more_view)
        else:
            await user.send(content=content, embed=embed)


async def _welcome_bluearchive(user: Any) -> None:
    from utils.bluearchive_fetch import fetch_bluearchive_threads
    from utils.bluearchive_format import format_bluearchive_catchup

    threads = await fetch_bluearchive_threads()
    if threads:
        await _send_card(user, format_bluearchive_catchup(threads))


async def _welcome_tarkov(user: Any) -> None:
    from utils.tarkov_fetch import fetch_tarkov_news
    from utils.tarkov_format import format_tarkov_catchup

    card = format_tarkov_catchup(await fetch_tarkov_news(record=False))
    if card:
        await _send_card(user, card)


async def _welcome_epic(user: Any) -> None:
    from utils.epic_fetch import fetch_epic_free_games
    from utils.epic_format import format_epic_free

    fetched = await fetch_epic_free_games(record=False)
    card = format_epic_free(*fetched) if fetched else None
    if card:
        await _send_card(user, card)


async def _welcome_booth(user: Any) -> None:
    from utils.booth_fetch import fetch_booth_events, group_events_by_source
    from utils.booth_format import format_booth_catchup
    from utils.cards import card_messages

    events = await fetch_booth_events()
    card = format_booth_catchup(group_events_by_source(events)) if events else None
    if card:
        for kwargs in card_messages(card):
            await user.send(**kwargs)


async def _welcome_morning(user: Any) -> None:
    from datetime import datetime

    from config import KST, MORNING_ALERT_HOUR, MORNING_ALERT_MINUTE
    from utils.util_presenters import fetch_bbday_content

    now = datetime.now(KST)
    # Before today's briefing the loop sends it anyway; a card now would arrive twice.
    if (now.hour, now.minute) < (MORNING_ALERT_HOUR, MORNING_ALERT_MINUTE):
        await user.send(
            _t("morning_welcome_later").format(
                time=f"{MORNING_ALERT_HOUR:02d}:{MORNING_ALERT_MINUTE:02d}"
            )
        )
    else:
        await _send_card(user, await fetch_bbday_content(user.id))


async def _welcome_bongnews(user: Any) -> None:
    from config import BONGNEWS_LATEST_PATH

    text = (await asyncio.to_thread(BONGNEWS_LATEST_PATH.read_text, encoding="utf-8")).strip()
    if text:
        await user.send(f"\U0001f4f0 {text}")


async def send_subscribe_dm(user: Any, category: str) -> None:
    """Send an instant welcome DM when a user first subscribes to a category."""
    # Deferred: utils.subscriptions imports this module for the welcome functions.
    from utils.subscriptions import REGISTRY

    logger.info("Sending subscribe welcome DM (category=%s, uid=%s)", category, user.id)
    user = _SendCounter(user)
    try:
        welcome = next((s.welcome for s in REGISTRY if s.source == category and s.welcome), None)
        if welcome is not None:
            await welcome(user)
        if user.sent:
            logger.info("Subscribe welcome DM sent (category=%s, uid=%s)", category, user.id)
        else:
            logger.info(
                "Subscribe welcome DM skipped, nothing to send (category=%s, uid=%s)",
                category,
                user.id,
            )
    except Exception as e:
        logger.warning(
            "Subscribe welcome DM failed (category=%s, uid=%s): %s %s",
            category,
            user.id,
            type(e).__name__,
            e,
        )


def describe_quiet(setting: tuple[int, int, str]) -> dict[str, str]:
    """Display strings (days, start, end) for a quiet-hours setting."""
    start, end, days = setting
    if len(days) == 7:
        day_text = _t("quiet_every_day")
    elif days == "01234":
        day_text = _t("quiet_weekdays")
    elif days == "56":
        day_text = _t("quiet_weekend")
    else:
        names = _t("quiet_days").split(",")
        day_text = "·".join(names[int(d)] for d in sorted(days))
    return {
        "days": day_text,
        "start": f"{start // 60:02d}:{start % 60:02d}",
        "end": f"{end // 60:02d}:{end % 60:02d}",
    }


def build_subscribe_panel_sections(uid: int) -> list[str]:
    """bbup card texts: the header, then one section per toggle button row, in row order.
    A section adds one -# line only for what a button's on/off state cannot show."""
    from utils.pubg import get_pubg_subscriptions

    cities = get_morning_cities(uid)
    pubg_nicks = [s.get("nickname", "?") for s in get_pubg_subscriptions(uid)]
    city_note = f"🌅 {', '.join(cities[:3])}{' …' if len(cities) > 3 else ''}" if cities else ""
    pubg_note = f"🎮 {', '.join(pubg_nicks)}" if pubg_nicks else ""

    sections = [
        ("📰", "panel_sec1", city_note),
        ("⚽", "panel_sec_sports", ""),
        ("📈", "panel_sec2", ""),
        ("🎮", "panel_sec_game", pubg_note),
    ]
    head = "## " + _t("toggle_title").replace("**", "") + "\n-# " + _t("toggle_subtitle")
    from utils.delivery import get_quiet_hours

    quiet = get_quiet_hours(uid)
    if quiet:
        head += "\n-# " + _t("quiet_panel_line").format(**describe_quiet(quiet))
    return [head] + [
        f"### {emoji} {_t(key)}" + (f"\n-# {note}" if note else "") for emoji, key, note in sections
    ]
