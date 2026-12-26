import logging
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from utils import subscribe_presenters as _w
from utils.ark_fetch import add_ark_subscriber, is_ark_subscriber, remove_ark_subscriber
from utils.bluearchive_fetch import (
    add_bluearchive_subscriber,
    is_bluearchive_subscriber,
    remove_bluearchive_subscriber,
)
from utils.bongnews import (
    add_bongnews_subscriber,
    is_bongnews_subscriber,
    remove_bongnews_subscriber,
)
from utils.booth_fetch import add_booth_subscriber, is_booth_subscriber, remove_booth_subscriber
from utils.database import record_subscription_event
from utils.db_storage import (
    add_kor_nt_subscriber,
    add_subscriber,
    get_subscriber_mode,
    is_kor_nt_subscriber,
    is_spurs_transfer_on,
    remove_kor_nt_subscriber,
    remove_subscriber,
    set_spurs_transfer,
)
from utils.epic_fetch import add_epic_subscriber, is_epic_subscriber, remove_epic_subscriber
from utils.market_fetch import (
    add_market_subscriber,
    get_market_subscriber_mode,
    is_kr_brief_on,
    is_us_brief_on,
    remove_market_subscriber,
    set_kr_brief,
    set_us_brief,
)
from utils.morning_subscribers import (
    get_morning_cities,
    is_morning_subscriber,
    remove_morning_city,
)
from utils.pubg_fetch import is_pubg_subscriber
from utils.tarkov_fetch import add_tarkov_subscriber, is_tarkov_subscriber, remove_tarkov_subscriber
from utils.treasury_edgar_fetch import (
    add_treasury_subscriber,
    is_treasury_subscriber,
    remove_treasury_subscriber,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Subscription:
    key: str
    source: str
    is_on: Callable[[int], bool]
    turn_off: Callable[[int], None]
    remove_all: Callable[[int], None]
    turn_on: Callable[[int], None] | None = None
    button: tuple[str, str, int] | None = None
    welcome: Callable[[Any], Awaitable[None]] | None = None
    parent: str | None = None


def _remove_morning(uid: int) -> None:
    for city in list(get_morning_cities(uid) or []):
        remove_morning_city(uid, city)


def _remove_pubg(uid: int) -> None:
    from utils.pubg import remove_pubg_subscription

    remove_pubg_subscription(uid)


def _simple(key, add_fn, remove_fn, is_on_fn, button, welcome) -> Subscription:
    return Subscription(key, key, is_on_fn, remove_fn, remove_fn, add_fn, button, welcome)


# Two subscriptions share one mode column, so an unlocked read-then-write loses one of them.
_pair_lock = threading.Lock()


def _pair(key, this, other, source, row_fns, button, welcome) -> Subscription:
    get_mode, add_fn, remove_fn = row_fns

    def is_on(uid: int) -> bool:
        return get_mode(uid) in ("all", this)

    def turn_on(uid: int) -> None:
        with _pair_lock:
            add_fn(uid, this if get_mode(uid) in (None, this) else "all")

    def turn_off(uid: int) -> None:
        with _pair_lock:
            mode = get_mode(uid)
            if mode == "all":
                add_fn(uid, other)
            elif mode == this:
                remove_fn(uid)

    def remove_all(uid: int) -> None:
        with _pair_lock:
            remove_fn(uid)

    return Subscription(key, source, is_on, turn_off, remove_all, turn_on, button, welcome)


def _extra(key, parent, is_on_fn, set_fn, button) -> Subscription:
    def turn_on(uid: int) -> None:
        set_fn(uid, True)

    def turn_off(uid: int) -> None:
        set_fn(uid, False)

    return Subscription(
        key, key, is_on_fn, turn_off, turn_off, turn_on=turn_on, button=button, parent=parent
    )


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
    _extra(
        "spurs_transfer",
        "spurs",
        is_spurs_transfer_on,
        set_spurs_transfer,
        ("🔁", "sub_btn_spurs_transfer", 1),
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
    _extra("kr_brief", "market_kr", is_kr_brief_on, set_kr_brief, ("📝", "sub_btn_kr_brief", 2)),
    _extra("us_brief", "market_us", is_us_brief_on, set_us_brief, ("🗽", "sub_btn_us_brief", 2)),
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
    return _BY_KEY[key]


def is_on(uid: int, key: str) -> bool:
    sub = _BY_KEY.get(key)
    return bool(sub.is_on(uid)) if sub is not None and sub.button is not None else False


def turn_off_subscription(uid: int, key: str) -> bool:
    sub = _BY_KEY[key]
    if not sub.is_on(uid):
        return False
    sub.turn_off(uid)
    try:
        record_subscription_event(uid, sub.source, "unsubscribe")
    except Exception as e:
        logger.warning(
            "unsubscribe event not recorded (%s %s): %s %s", uid, sub.source, type(e).__name__, e
        )
    return True


def _keys_on(uid: int) -> list[str]:
    keys = []
    for sub in REGISTRY:
        if sub.parent is not None:
            continue
        try:
            on = sub.is_on(uid)
        except Exception as e:
            logger.warning("subscription check failed (%s): %s %s", sub.key, type(e).__name__, e)
            on = True
        if on:
            keys.append(sub.key)
    return keys


def unsubscribe_all(uid: int) -> tuple[list[str], list[str]]:
    """Return (sources turned off, keys still on or unreadable); one failed removal never stops the rest."""
    before = _keys_on(uid)
    for key in before:
        try:
            _BY_KEY[key].remove_all(uid)
        except Exception as e:
            logger.warning("unsubscribe failed (%s): %s %s", key, type(e).__name__, e)
    left = _keys_on(uid)
    off = dict.fromkeys(_BY_KEY[k].source for k in before if k not in left)
    return list(off), left
