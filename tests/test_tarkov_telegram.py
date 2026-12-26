import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from tests.fakes import LoopCtx
from utils.tarkov_fetch import add_tarkov_subscriber
from utils.tarkov_format import telegram_skip_reason
from utils.telegram_channel import parse_telegram_posts

_NEWS = (
    'All <a href="?q=%23EscapefromTarkov">#EscapefromTarkov</a> players have been granted'
    " compensation for the duration of the maintenance period.<br/><br/>You can claim your"
    " compensation via the in-game mail."
)


def _page(*posts):
    return "<html>" + "".join(
        '<div class="tgme_widget_message_wrap js-widget_message_wrap">'
        f'<div class="tgme_widget_message" data-post="escapefromtarkovEN/{pid}">'
        f'<div class="tgme_widget_message_text js-message_text" dir="auto">{body}</div>'
        f'<time datetime="{when.isoformat()}" class="time">12:00</time></div></div>'
        for pid, body, when in posts
    )


def test_page_is_parsed_and_duplicates_of_other_alerts_are_dropped():
    now = datetime.now(timezone.utc)
    sale = 'Sale! <a href="https://www.escapefromtarkov.com/purchase">Buy</a> #EscapefromTarkov'
    posts = parse_telegram_posts(
        _page(
            (1, _NEWS, now),
            (2, "Ground Zero: a new Tactical Map in #TarkovArena" + " x" * 80, now),
            (3, sale + " x" * 80, now),
            (4, "Technical maintenance on #EscapefromTarkov servers is complete.", now),
            (5, "#EscapefromTarkov", now),
        )
    )
    assert posts[0]["key"] == "tg:1" and posts[0]["ts"] == now
    assert posts[0]["text"].endswith(
        "period.\n\nYou can claim your compensation via the in-game mail."
    )
    assert [telegram_skip_reason(p) for p in posts] == [
        None,
        "arena",
        "on the site news",
        "server status",
        "too short",
    ]


@pytest.fixture
def tarkov(monkeypatch):
    import loops.telegram as mod

    add_tarkov_subscriber(1)
    monkeypatch.setattr(mod, "_ctx", LoopCtx())
    monkeypatch.setattr(mod, "_next_due", {})
    return mod


def test_existing_posts_stay_silent_and_a_new_one_goes_out_once(tarkov, monkeypatch):
    now = datetime.now(timezone.utc)
    posts = [(1, _NEWS, now - timedelta(hours=3))]

    async def _fetch(channel, _source):
        return parse_telegram_posts(_page(*posts)) if channel == "escapefromtarkovEN" else None

    monkeypatch.setattr(tarkov, "fetch_telegram_posts", _fetch)
    asyncio.run(tarkov.telegram_channel_loop())
    assert tarkov._ctx.sent == []

    posts.append((2, _NEWS, now))
    for _ in range(3):
        tarkov._next_due.clear()
        asyncio.run(tarkov.telegram_channel_loop())
    assert [(uids, label) for uids, _card, label in tarkov._ctx.sent] == [([1], "telegram tg:2")]
