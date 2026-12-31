import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import discord
import pytest

from tests.fakes import LoopCtx
from utils import subscriptions
from utils.db_storage import (
    add_subscriber,
    get_spurs_transfer_uids,
    get_subscriber_mode,
    set_spurs_transfer,
)
from utils.market_fetch import (
    add_market_subscriber,
    get_market_subscriber_mode,
    is_kr_brief_on,
)
from utils.subscriptions import turn_off_subscription
from utils.telegram_format import clean_transfer_text, is_spurs_transfer

_DEAL = "🚨⚪️ Tottenham agree deal to sign the winger, here we go!"
_SIGNATURE = "\n — Fabrizio Romano (@FabrizioRomano)\n Dec 24, 2026"


def _post(pid, text, ts):
    return {
        "key": f"tg:{pid}",
        "text": text + _SIGNATURE,
        "links": [],
        "url": f"https://t.me/FabrizioRomanoTG/{pid}",
        "ts": ts,
    }


@pytest.fixture
def loop(monkeypatch):
    import loops.telegram as mod

    escape = SimpleNamespace(escape_mentions=lambda text: text)
    monkeypatch.setattr(discord, "utils", escape, raising=False)
    monkeypatch.setattr(mod, "_ctx", LoopCtx())
    monkeypatch.setattr(mod, "_next_due", {})
    return mod


def test_muting_the_extra_keeps_the_parent_and_survives_an_f1_toggle():
    add_subscriber(1, "spurs")
    assert turn_off_subscription(1, "spurs_transfer") is True
    assert get_subscriber_mode(1) == "spurs"

    subscriptions.get("f1").turn_on(1)
    assert get_subscriber_mode(1) == "all"
    subscriptions.get("f1").turn_off(1)
    assert get_subscriber_mode(1) == "spurs"
    assert get_spurs_transfer_uids() == []


def test_each_channel_sends_only_its_own_new_posts_once_to_users_who_kept_it(loop, monkeypatch):
    add_market_subscriber(1, "kr")
    add_market_subscriber(2, "us")
    add_market_subscriber(3, "all")
    assert turn_off_subscription(3, "us_brief") is True
    assert get_market_subscriber_mode(3) == "all"
    assert is_kr_brief_on(3) is True
    add_subscriber(4, "spurs")
    add_subscriber(5, "all")
    set_spurs_transfer(5, False)
    add_subscriber(6, "f1")

    now = datetime.now(timezone.utc)
    earlier = now - timedelta(hours=1)
    posts = [
        _post(1, _DEAL + " Old one.", earlier),
        _post(2, "12/14 미 증시, 금리 인하 기대로 상승\n\n본문", earlier),
    ]

    async def _same_page_everywhere(_channel, _source):
        return list(posts)

    monkeypatch.setattr(loop, "fetch_telegram_posts", _same_page_everywhere)
    asyncio.run(loop.telegram_channel_loop())
    posts += [
        _post(3, _DEAL, now),
        _post(4, "[12/15, 장 시작 전 생각]\n\n본문", now),
        _post(5, "12/15 미 증시, 반도체 중심 상승\n\n본문", now),
        _post(6, "12/15 미 증시 마감 후: 실적", now),
    ]
    for _ in range(3):
        loop._next_due.clear()
        asyncio.run(loop.telegram_channel_loop())
    assert [(uids, label) for uids, _card, label in loop._ctx.sent] == [
        ([4], "telegram romano:3"),
        ([1, 3], "telegram kiwoom:4"),
        ([2], "telegram seo:5"),
    ]


@pytest.mark.parametrize(
    ("text", "relevant"),
    [
        (_DEAL, True),
        ("Piero Ausilio to Tottenham, soon. #thfc", True),
        ("FT: Liverpool-Tottenham 2-1.", False),
        ("RT @SomeoneElse: " + _DEAL, False),
        ("🚨 Chelsea agree deal to sign the winger, here we go!", False),
    ],
)
def test_only_spurs_deal_posts_are_relevant(text, relevant):
    assert is_spurs_transfer(clean_transfer_text(text + _SIGNATURE)) is relevant
