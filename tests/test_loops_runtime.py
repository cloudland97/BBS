import asyncio
from datetime import datetime

import pytest

from config import KST
from tests.fakes import LoopCtx, frozen_datetime


class TestMorningLoopCatchup:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.content as content

        self.content = content
        self.subs = {"1": {"cities": ["Seoul"], "intl": []}}

        async def _briefing(cities, intl):
            return (None, [{"aq": 1}], [], None)

        monkeypatch.setattr(content, "get_all_morning_subscribers", lambda: dict(self.subs))
        monkeypatch.setattr(content, "fetch_morning_briefing", _briefing)
        monkeypatch.setattr(content, "format_morning_message", lambda *a, **kw: "briefing")
        self.ctx = LoopCtx()
        monkeypatch.setattr(content, "_ctx", self.ctx)
        self.monkeypatch = monkeypatch
        yield

    def _set_now(self, moment):
        self.monkeypatch.setattr(self.content, "datetime", frozen_datetime(moment))

    def _arm(self, armed):
        self.monkeypatch.setattr(self.content, "_morning_catchup_armed", armed)

    def _run(self):
        asyncio.run(self.content.morning_loop())

    def test_a_tick_before_the_horizon_keeps_the_permit_for_a_later_one(self):
        self._arm(True)
        self._set_now(datetime(2026, 9, 10, 8, 0, 0, tzinfo=KST))
        self._run()
        assert self.content._morning_catchup_armed is True

        self._set_now(datetime(2026, 9, 10, 9, 20, 0, tzinfo=KST))
        self._run()
        assert len(self.ctx.sent) == 1
        assert self.content._morning_catchup_armed is False


class TestMorningLoopNoData:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.content as content

        self.content = content
        self.briefing = None

        async def _briefing(cities, intl):
            return self.briefing

        monkeypatch.setattr(
            content,
            "get_all_morning_subscribers",
            lambda: {"1": {"cities": ["Seoul"], "intl": []}},
        )
        monkeypatch.setattr(content, "fetch_morning_briefing", _briefing)
        monkeypatch.setattr(content, "format_morning_message", lambda *a, **kw: "briefing")
        monkeypatch.setattr(content, "_morning_catchup_armed", False)
        monkeypatch.setattr(
            content, "datetime", frozen_datetime(datetime(2026, 11, 8, 8, 30, 10, tzinfo=KST))
        )
        self.ctx = LoopCtx()
        monkeypatch.setattr(content, "_ctx", self.ctx)
        yield

    def test_all_sources_down_sends_nothing_and_retries_on_the_next_tick(self):
        intl = [{"name": "Tokyo", "aq": None, "wx": None}]
        self.briefing = (None, intl, [{"name": "Seoul", "aq": None, "wx": None}], [])
        asyncio.run(self.content.morning_loop())
        assert self.ctx.sent == []

        self.briefing = (None, intl, [{"name": "Seoul", "aq": None, "wx": {"tmp": 10}}], [])
        asyncio.run(self.content.morning_loop())
        assert len(self.ctx.sent) == 1


class TestMorningLoopGroupRetry:
    def test_failed_group_is_retried_alone_after_next_at(self, monkeypatch):
        import loops.content as content

        broken = {"on": True}

        async def _briefing(cities, intl):
            if cities == ["Busan"] and broken["on"]:
                raise RuntimeError("upstream down")
            return (None, [], [{"name": "x", "aq": 1, "wx": None}], [])

        monkeypatch.setattr(
            content,
            "get_all_morning_subscribers",
            lambda: {
                "1": {"cities": ["Seoul"], "intl": []},
                "2": {"cities": ["Busan"], "intl": []},
            },
        )
        monkeypatch.setattr(content, "fetch_morning_briefing", _briefing)
        monkeypatch.setattr(content, "format_morning_message", lambda *a, **kw: "briefing")
        monkeypatch.setattr(content, "_morning_catchup_armed", False)
        ctx = LoopCtx()
        monkeypatch.setattr(content, "_ctx", ctx)

        monkeypatch.setattr(
            content, "datetime", frozen_datetime(datetime(2026, 12, 17, 8, 30, 10, tzinfo=KST))
        )
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1]]

        monkeypatch.setattr(
            content, "datetime", frozen_datetime(datetime(2026, 12, 17, 8, 45, 0, tzinfo=KST))
        )
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1]]

        broken["on"] = False
        content._morning_retry["next_at"] = 0.0
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1], [2]]
        assert content._morning_retry == {}


def test_a_legacy_only_database_seeds_instead_of_sending(monkeypatch):
    import loops.market as market
    import utils.market_rates as market_rates
    from utils.db_storage import mark_notification_sent

    for state_key in ("rate_bok_2.75", "rate_bok_3.0"):
        mark_notification_sent("market", state_key)

    async def _bok():
        return (3.00, 2.75, datetime.now(KST).strftime("%y.%m.%d"))

    async def _fed():
        return None

    monkeypatch.setattr(market_rates, "_fetch_bok_rate_from_web", _bok)
    monkeypatch.setattr(market_rates, "_fetch_fed_rate_from_fomc", _fed)
    monkeypatch.setattr(market, "get_market_subscribers_for_time", lambda _slot: [1])
    monkeypatch.setattr(market, "_next_rate_poll", {})
    ctx = LoopCtx()
    monkeypatch.setattr(market, "_ctx", ctx)
    asyncio.run(market.rate_alert_loop())
    assert ctx.sent == []


def _database_fails_once_after_a_send(ctx, monkeypatch, *modules):
    from utils.db_storage import mark_notification_sent

    failed = []

    def _mark(category, key):
        if ctx.sent and not failed:
            failed.append(key)
            raise RuntimeError("database is locked")
        return mark_notification_sent(category, key)

    for module in modules:
        monkeypatch.setattr(module, "mark_notification_sent", _mark)


class TestBoothBurst:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.booth as booth
        from utils.db_storage import mark_notification_sent

        self.booth = booth
        self.events = []
        self.failures = []

        async def _events():
            return list(self.events)

        mark_notification_sent("booth", "seed")
        monkeypatch.setattr(booth, "fetch_booth_events", _events)
        monkeypatch.setattr(booth, "get_booth_subscribers", lambda: [1])
        monkeypatch.setattr(booth, "format_booth_alert", lambda g: f"{len(g)} items")
        monkeypatch.setattr(booth, "notify_reseed", lambda src, _d: self.failures.append(src))
        self.ctx = LoopCtx()
        monkeypatch.setattr(booth, "_ctx", self.ctx)
        yield

    def test_eleven_posts_reseed_without_dms(self):
        from utils.db_storage import _load_category

        self.events = [{"eventId": f"e{i}", "sourcePageId": f"p{i}"} for i in range(11)]
        asyncio.run(self.booth.booth_loop())
        assert self.ctx.sent == []
        assert self.failures == ["Booth feed"]
        assert {f"e{i}" for i in range(11)} <= set(_load_category("booth"))

    def test_nineteen_items_in_one_post_go_out_once_even_if_the_database_fails(self, monkeypatch):
        import utils.failure_alert as failure_alert

        _database_fails_once_after_a_send(self.ctx, monkeypatch, self.booth)
        self.events = [
            {"eventId": f"e{i}", "sourcePageId": "p1", "boothId": str(i)} for i in range(19)
        ]
        asyncio.run(self.booth.booth_loop())
        assert failure_alert._alerted == {"Loop booth_loop"}
        self.events.append({"eventId": "e19", "sourcePageId": "p2", "boothId": "0"})
        asyncio.run(self.booth.booth_loop())
        assert [m for _u, m, _l in self.ctx.sent] == ["19 items"]
        assert self.failures == []


class TestKospiCloseCatchup:
    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.market as market
        import utils.market_presenters as presenters

        self.market = market
        self.monkeypatch = monkeypatch
        self.now = 0.0
        monkeypatch.setattr("loops.context._monotonic", lambda: self.now)

        async def _none(*_a, **_kw):
            return None

        class _Ws:
            open = True

        self.ws = _Ws()
        self.ctx = LoopCtx()
        self.ctx.bot = type("_Bot", (), {})()
        self.ctx.bot.ws = self.ws
        monkeypatch.setattr(market, "_ctx", self.ctx)
        monkeypatch.setattr(market, "_catchup_attempts", {})
        monkeypatch.setattr(market, "_catchup_next_try", {})
        monkeypatch.setattr(market, "refresh_krx_holidays", _none)
        monkeypatch.setattr(market, "is_krx_trading_day", lambda _d: True)
        monkeypatch.setattr(market, "is_nasdaq_trading_day", lambda _d: False)
        monkeypatch.setattr(market, "fetch_market_data", _none)
        monkeypatch.setattr(presenters, "fetch_market_extras", _none)
        monkeypatch.setattr(market, "get_market_subscribers_for_time", lambda _slot: [1])
        monkeypatch.setattr(market, "build_market_card", lambda *a, **kw: "close card")
        monkeypatch.setattr(market, "fetch_yf_history", _none)

    def _tick(self, hour, minute):
        moment = datetime(2026, 11, 24, hour, minute, 0, tzinfo=KST)
        self.now = moment.timestamp()
        self.monkeypatch.setattr(self.market, "datetime", frozen_datetime(moment))
        asyncio.run(self.market.market_loop())

    def test_an_outage_at_the_close_is_served_once_discord_is_back(self):
        from utils.db_storage import _load_category

        self.ws.open = False
        self._tick(15, 35)
        assert self.ctx.sent == []
        assert "2026-11-24:15:35" not in _load_category("market")

        self.ws.open = True
        self._tick(16, 40)
        assert len(self.ctx.sent) == 1
        assert "2026-11-24:15:35" in _load_category("market")

        self._tick(16, 41)
        assert len(self.ctx.sent) == 1

    def test_a_database_error_after_the_send_does_not_send_it_twice(self):
        import loops.context as context

        _database_fails_once_after_a_send(self.ctx, self.monkeypatch, context, self.market)
        for hour, minute in ((15, 35), (15, 36), (16, 40)):
            self._tick(hour, minute)
        assert len(self.ctx.sent) == 1

    def test_a_kill_while_the_quotes_load_does_not_lose_the_alert(self):
        async def _killed(**_kw):
            raise asyncio.CancelledError

        with self.monkeypatch.context() as patched:
            patched.setattr(self.market, "fetch_market_data", _killed)
            with pytest.raises(asyncio.CancelledError):
                self._tick(15, 35)
        self._tick(15, 36)
        assert len(self.ctx.sent) == 1

    def test_nothing_is_sent_after_the_catchup_horizon(self):
        self._tick(18, 1)
        assert self.ctx.sent == []

    def test_zero_delivery_give_up_leaves_the_close_to_catchup(self):
        sent_ok = []

        async def _zero(uids, msg, label, source=None):
            if sent_ok:
                return len(uids)
            self.ws.open = False
            return 0

        self.ctx.send_dms = _zero
        for second in (0, 30):
            self.ws.open = True
            self._tick_at(15, 35, second)
        self.ws.open = True
        self._tick_at(15, 36, 0)
        assert "2026-11-24:15:35" not in _load_market()

        sent_ok.append(True)
        self.ws.open = True
        self._tick(16, 40)
        assert "2026-11-24:15:35" in _load_market()

    def test_everyone_blocked_with_discord_up_keeps_the_key(self):
        async def _zero(uids, msg, label, source=None):
            return 0

        self.ctx.send_dms = _zero
        self.monkeypatch.setattr(self.market, "_ZERO_DELIVERY_GIVE_UP_S", 60)
        for second in (0, 30):
            self._tick_at(15, 35, second)
        self._tick_at(15, 36, 0)
        assert "2026-11-24:15:35" in _load_market()

    def test_catchup_retries_are_spaced_not_every_tick(self):
        calls = []

        async def _boom(*_a, **_kw):
            calls.append(1)
            raise RuntimeError("upstream down")

        self.monkeypatch.setattr(self.market, "fetch_market_data", _boom)
        self._tick(16, 40)
        self._tick(16, 41)
        assert len(calls) == 1

    def _tick_at(self, hour, minute, second):
        self._tick_moment(datetime(2026, 11, 24, hour, minute, second, tzinfo=KST))

    def _tick_moment(self, moment):
        self.now = moment.timestamp()
        self.monkeypatch.setattr(self.market, "datetime", frozen_datetime(moment))
        asyncio.run(self.market.market_loop())

    def test_kospi_alerts_follow_the_late_sessions(self):
        sent_at = []
        for day in ((2027, 1, 4), (2027, 1, 5), (2027, 11, 18)):
            for hm in ((9, 0), (10, 0), (15, 35), (16, 35)):
                before = len(self.ctx.sent)
                self._tick_moment(datetime(*day, *hm, tzinfo=KST))
                if len(self.ctx.sent) > before:
                    sent_at.append((day[1:], hm))
        assert sent_at == [
            ((1, 4), (10, 0)),
            ((1, 4), (15, 35)),
            ((1, 5), (9, 0)),
            ((1, 5), (15, 35)),
            ((11, 18), (10, 0)),
            ((11, 18), (16, 35)),
        ]


def _load_market():
    from utils.db_storage import _load_category

    return _load_category("market")
