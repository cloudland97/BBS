import asyncio
from datetime import datetime, timedelta, timezone

from tests.fakes import LoopCtx


def _item(key, alt_key, title, ts):
    return {"key": key, "alt_key": alt_key, "title": title, "ts": ts, "type_id": None}


def test_a_post_retitled_between_site_and_steam_is_sent_once(monkeypatch):
    import loops.tarkov as mod

    now = datetime.now(timezone.utc)
    site_ts, steam_ts = now - timedelta(minutes=61), now - timedelta(minutes=30)
    old = _item("news:1", "news:t:old", "Old", now - timedelta(days=9))
    site = _item("news:2", "news:t:christmas sale", "Christmas sale", site_ts)
    steam = _item(
        "news:t:christmas discounts!",
        "news:t:christmas discounts!",
        "Christmas discounts!",
        steam_ts,
    )
    feeds = []

    async def _news():
        return feeds.pop(0)

    monkeypatch.setattr(mod, "fetch_tarkov_news", _news)
    monkeypatch.setattr(mod, "get_tarkov_subscribers", lambda: [1])
    monkeypatch.setattr(mod, "classify_news", lambda *_a: "news")
    monkeypatch.setattr(mod, "format_tarkov_news", lambda it: it["title"])
    monkeypatch.setattr(mod, "_ctx", LoopCtx())
    monkeypatch.setattr(mod, "_site_times", [])
    monkeypatch.setattr(mod, "_steam_sent", [])

    feeds += [[old], [steam], [site, old], [steam], [site, old]]
    while feeds:
        asyncio.run(mod.tarkov_news_loop())
    assert [msg for _uids, msg, _label in mod._ctx.sent] == ["Christmas discounts!"]
