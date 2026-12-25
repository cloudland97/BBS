import asyncio

from tests.fakes import LoopCtx


class _Resp:
    def __init__(self, data):
        self._data = data

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_a):
        return False

    def raise_for_status(self):
        pass

    async def json(self, content_type=None):
        return self._data


class _Session:
    def __init__(self, data):
        self._data = data

    def get(self, *_a, **_kw):
        return _Resp(self._data)


def _kind_for(monkeypatch, data, item="9408592"):
    from utils import booth_fetch

    booth_fetch._kind_cache.clear()
    monkeypatch.setattr(booth_fetch, "get_session", lambda: _Session(data))
    return asyncio.run(booth_fetch.fetch_item_kind(f"https://booth.pm/ko/items/{item}"))


def test_category_json_maps_to_kind(monkeypatch):
    def cat(name):
        return {"category": {"id": 1, "name": name, "parent": {"name": "3D Models"}}}

    assert _kind_for(monkeypatch, cat("3D Textures")) == "char"
    assert _kind_for(monkeypatch, cat("3D Clothing")) == "char"
    assert _kind_for(monkeypatch, cat("3D Environments / World")) == "world"
    assert _kind_for(monkeypatch, cat("3D Props")) == "world"
    assert _kind_for(monkeypatch, cat("3D Tools & Systems")) is None

    from utils import failure_alert

    assert "Booth item category" not in failure_alert._streaks
    assert _kind_for(monkeypatch, {"unexpected": 1}) is None
    assert "Booth item category" in failure_alert._streaks


def test_released_audience_retry_never_resends_the_other(monkeypatch):
    import loops.booth as booth
    from utils.booth_fetch import add_booth_subscriber, set_booth_kind
    from utils.db_storage import _load_category, mark_notification_sent

    add_booth_subscriber(1)
    set_booth_kind(1, "char")
    add_booth_subscriber(2)
    set_booth_kind(2, "world")
    mark_notification_sent("booth", "seed")

    events = [
        {"eventId": "e1", "sourcePageId": "p1", "url": "u/1"},
        {"eventId": "e2", "sourcePageId": "p1", "url": "u/2"},
    ]

    async def _events():
        return list(events)

    async def _classify(evs):
        return {"e1": "char", "e2": "world"}

    ctx = LoopCtx(with_presence=True)
    fail_world = {"on": True}
    real_send = ctx.send_dms

    async def _send(uids, msg, label, source=None):
        if fail_world["on"] and uids == [2]:
            return 0
        return await real_send(uids, msg, label, source=source)

    ctx.send_dms = _send
    monkeypatch.setattr(booth, "fetch_booth_events", _events)
    monkeypatch.setattr(booth, "classify_events", _classify)
    monkeypatch.setattr(booth, "format_booth_alert", lambda evs: [e["eventId"] for e in evs])
    monkeypatch.setattr(booth, "_ctx", ctx)

    asyncio.run(booth.booth_loop())
    assert [(u, m) for u, m, _l in ctx.sent] == [([1], ["e1"])]
    assert "e1" not in _load_category("booth")

    fail_world["on"] = False
    asyncio.run(booth.booth_loop())
    assert [(u, m) for u, m, _l in ctx.sent] == [([1], ["e1"]), ([2], ["e2"])]
    assert {"e1", "e2"} <= set(_load_category("booth"))


def test_item_in_a_second_post_is_not_sent_again(monkeypatch):
    import loops.booth as booth
    from utils.booth_fetch import add_booth_subscriber
    from utils.db_storage import _load_category, mark_notification_sent

    add_booth_subscriber(1)
    mark_notification_sent("booth", "seed")
    events = [{"eventId": "e1", "sourcePageId": "p1", "boothId": "9410244", "url": "u/9410244"}]

    async def _events():
        return list(events)

    ctx = LoopCtx(with_presence=True)
    monkeypatch.setattr(booth, "fetch_booth_events", _events)
    monkeypatch.setattr(booth, "format_booth_alert", lambda evs: [e["eventId"] for e in evs])
    monkeypatch.setattr(booth, "_ctx", ctx)

    asyncio.run(booth.booth_loop())
    events += [
        {"eventId": "e2", "sourcePageId": "p2", "boothId": "9410244", "url": "u/9410244"},
        {"eventId": "e3", "sourcePageId": "p2", "boothId": "9424414", "url": "u/9424414"},
    ]
    asyncio.run(booth.booth_loop())

    assert [m for _u, m, _l in ctx.sent] == [["e1"], ["e3"]]
    assert "e2" in _load_category("booth")
