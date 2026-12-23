"""Declarative registry of every DM subscription a user can hold.

Add a new subscription kind here: the /bbdm panel, Unsubscribe All and the mute reaction read it.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from utils import (
    add_ark_subscriber,
    add_bluearchive_subscriber,
    add_bongnews_subscriber,
    add_booth_subscriber,
    add_market_subscriber,
    add_subscriber,
    add_treasury_subscriber,
    get_market_subscriber_mode,
    get_morning_cities,
    get_subscriber_mode,
    is_ark_subscriber,
    is_bluearchive_subscriber,
    is_bongnews_subscriber,
    is_booth_subscriber,
    is_morning_subscriber,
    is_pubg_subscriber,
    is_treasury_subscriber,
    remove_ark_subscriber,
    remove_bluearchive_subscriber,
    remove_bongnews_subscriber,
    remove_booth_subscriber,
    remove_market_subscriber,
    remove_morning_city,
    remove_subscriber,
    remove_treasury_subscriber,
)
from utils import subscribe_presenters as _w
from utils.database import record_subscription_event
from utils.db_storage import add_kor_nt_subscriber, is_kor_nt_subscriber, remove_kor_nt_subscriber
from utils.epic_fetch import add_epic_subscriber, is_epic_subscriber, remove_epic_subscriber
from utils.tarkov_fetch import add_tarkov_subscriber, is_tarkov_subscriber, remove_tarkov_subscriber

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Subscription:
    key: str  # panel key; the toggle button's custom_id is f"sub_{key}"
    source: str  # subscription_events source and welcome category
    is_on: Callable[[int], bool]
    turn_off: Callable[[int], None]  # what one panel click does when the category is on
    remove_all: Callable[[int], None]  # unconditional remover used by Unsubscribe All
    turn_on: Callable[[int], None] | None = None  # None: the view runs its own flow
    button: tuple[str, str, int] | None = None  # (emoji, label i18n key, panel row)
    welcome: Callable[[Any], Awaitable[None]] | None = None


def _remove_morning(uid: int) -> None:
    for city in list(get_morning_cities(uid) or []):
        remove_morning_city(uid, city)


def _remove_pubg(uid: int) -> None:
    from utils.pubg import remove_pubg_subscription

    remove_pubg_subscription(uid)


def _simple(key, add_fn, remove_fn, is_on_fn, button, welcome) -> Subscription:
    return Subscription(key, key, is_on_fn, remove_fn, remove_fn, add_fn, button, welcome)


def _pair(key, this, other, source, row_fns, button, welcome) -> Subscription:
    """Half of a row two panel keys share through its mode column ("all" means both are on)."""
    get_mode, add_fn, remove_fn = row_fns

    def is_on(uid: int) -> bool:
        return get_mode(uid) in ("all", this)

    def turn_on(uid: int) -> None:
        add_fn(uid, "all" if get_mode(uid) == other else this)

    def turn_off(uid: int) -> None:
        if get_mode(uid) == "all":
            add_fn(uid, other)
        else:
            remove_fn(uid)

    return Subscription(key, source, is_on, turn_off, remove_fn, turn_on, button, welcome)


_SPORTS_ROW = (get_subscriber_mode, add_subscriber, remove_subscriber)
_MARKET_ROW = (get_market_subscriber_mode, add_market_subscriber, remove_market_subscriber)

REGISTRY: tuple[Subscription, ...] = (
    Subscription(
        "morning",
        "morning",
        is_morning_subscriber,
        _remove_morning,
        _remove_morning,
        button=("\U0001f305", "sub_btn_morning", 0),
        welcome=_w._welcome_morning,
    ),
    _simple(
        "bongnews",
        add_bongnews_subscriber,
        remove_bongnews_subscriber,
        is_bongnews_subscriber,
        ("📰", "sub_btn_bongnews", 0),
        _w._welcome_bongnews,
    ),
    _pair("f1", "f1", "spurs", "f1", _SPORTS_ROW, ("🏎", "sub_btn_f1", 1), _w._welcome_f1),
    _pair(
        "spurs", "spurs", "f1", "spurs", _SPORTS_ROW, ("⚽", "sub_btn_spurs", 1), _w._welcome_spurs
    ),
    _simple(
        "kor_nt",
        add_kor_nt_subscriber,
        remove_kor_nt_subscriber,
        is_kor_nt_subscriber,
        ("\U0001f1f0\U0001f1f7", "sub_btn_kor_nt", 1),
        _w._welcome_kor_nt,
    ),
    _pair(
        "market_kr",
        "kr",
        "us",
        "market",
        _MARKET_ROW,
        ("\U0001f1f0\U0001f1f7", "sub_btn_market_kr", 2),
        _w._welcome_market,
    ),
    _pair(
        "market_us",
        "us",
        "kr",
        "market",
        _MARKET_ROW,
        ("\U0001f1fa\U0001f1f8", "sub_btn_market_us", 2),
        _w._welcome_market,
    ),
    _simple(
        "ark",
        add_ark_subscriber,
        remove_ark_subscriber,
        is_ark_subscriber,
        ("🌳", "sub_btn_ark", 2),
        _w._welcome_ark,
    ),
    _simple(
        "treasury",
        add_treasury_subscriber,
        remove_treasury_subscriber,
        is_treasury_subscriber,
        ("₿", "sub_btn_treasury", 2),
        _w._welcome_treasury,
    ),
    _simple(
        "bluearchive",
        add_bluearchive_subscriber,
        remove_bluearchive_subscriber,
        is_bluearchive_subscriber,
        ("🌸", "sub_btn_bluearchive", 3),
        _w._welcome_bluearchive,
    ),
    _simple(
        "booth",
        add_booth_subscriber,
        remove_booth_subscriber,
        is_booth_subscriber,
        ("🎁", "sub_btn_booth", 3),
        _w._welcome_booth,
    ),
    _simple(
        "tarkov",
        add_tarkov_subscriber,
        remove_tarkov_subscriber,
        is_tarkov_subscriber,
        ("🎯", "sub_btn_tarkov", 3),
        _w._welcome_tarkov,
    ),
    _simple(
        "epic",
        add_epic_subscriber,
        remove_epic_subscriber,
        is_epic_subscriber,
        ("🕹️", "sub_btn_epic", 3),
        _w._welcome_epic,
    ),
    Subscription("pubg", "pubg", is_pubg_subscriber, _remove_pubg, _remove_pubg),
)

_BY_KEY = {sub.key: sub for sub in REGISTRY}


def get(key: str) -> Subscription:
    """Registry entry for a panel key; KeyError if unknown."""
    return _BY_KEY[key]


def is_on(uid: int, key: str) -> bool:
    """Blocking single-category probe for a panel key; False for button-less or unknown keys."""
    sub = _BY_KEY.get(key)
    return bool(sub.is_on(uid)) if sub is not None and sub.button is not None else False


def turn_off_subscription(uid: int, key: str) -> bool:
    """Switch one subscription off exactly as the /bbdm panel does; True if it was on.
    key is a panel key, or a source name ("market") which removes every key of that source.
    """
    sub = _BY_KEY.get(key)
    group = [sub] if sub is not None else [s for s in REGISTRY if s.source == key]
    # An unknown key raises StopIteration here; dm_mute reports it as a failed mute.
    head = next(iter(group))
    if not any(s.is_on(uid) for s in group):
        return False
    if sub is not None:
        sub.turn_off(uid)
    else:
        head.remove_all(uid)
    try:
        record_subscription_event(uid, head.source, "unsubscribe")
    except Exception as e:
        logger.warning(
            "unsubscribe event not recorded (%s %s): %s %s", uid, head.source, type(e).__name__, e
        )
    return True


def unsubscribe_all(uid: int) -> list[str]:
    """Remove every subscription row of uid; returns the sources that were on, once each."""
    active = list(dict.fromkeys(sub.source for sub in REGISTRY if sub.is_on(uid)))
    # Removers are unconditional so a row the is_on probe misreads is still dropped.
    for remove in dict.fromkeys(sub.remove_all for sub in REGISTRY):
        remove(uid)
    return active
