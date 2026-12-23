"""Regression pins for loop bodies, driven directly with upstream calls stubbed out.

- rate_alert_loop: legacy value-only keys seed instead of sending (2026-09-06)
- morning_loop: an early tick keeps the boot catch-up permit (2026-09-10)
- morning_loop: all sources down sends nothing and retries on the next tick (2026-11-08, 2026-12-18)
- booth_loop: the burst gate counts source posts, not items (2026-11-08)
"""

import asyncio
import os
import sys
from datetime import datetime, timedelta

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import KST
from tests.fakes import LoopCtx


def _Ctx():
    """Minimal stand-in for loops.context.LoopContext."""
    return LoopCtx(with_presence=True)


def _frozen_datetime(moment):
    """A datetime replacement whose now() always returns *moment*."""

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment

    return _Frozen


# ---------------------------------------------------------------------------
# morning_loop — one-shot boot catch-up past a missed window
# ---------------------------------------------------------------------------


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
        self.ctx = _Ctx()
        monkeypatch.setattr(content, "_ctx", self.ctx)
        self.monkeypatch = monkeypatch
        yield

    def _set_now(self, moment):
        self.monkeypatch.setattr(self.content, "datetime", _frozen_datetime(moment))

    def _arm(self, armed):
        self.monkeypatch.setattr(self.content, "_morning_catchup_armed", armed)

    def _run(self):
        asyncio.run(self.content.morning_loop())

    def test_a_tick_before_the_horizon_keeps_the_permit_for_a_later_one(self):
        """An early tick must not spend the one attempt a failed window needs."""
        self._arm(True)
        self._set_now(datetime(2026, 9, 10, 8, 0, 0, tzinfo=KST))
        self._run()
        assert self.content._morning_catchup_armed is True

        self._set_now(datetime(2026, 9, 10, 9, 20, 0, tzinfo=KST))
        self._run()
        assert len(self.ctx.sent) == 1
        assert self.content._morning_catchup_armed is False


class TestMorningLoopNoData:
    """Failed sources leave rows with aq/wx None; that must not send an all-dash card."""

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
            content, "datetime", _frozen_datetime(datetime(2026, 11, 8, 8, 30, 10, tzinfo=KST))
        )
        self.ctx = _Ctx()
        monkeypatch.setattr(content, "_ctx", self.ctx)
        yield

    def test_all_sources_down_sends_nothing_and_retries_on_the_next_tick(self):
        intl = [{"name": "Tokyo", "aq": None, "wx": None}]
        self.briefing = (None, intl, [{"name": "Seoul", "aq": None, "wx": None}], [])
        asyncio.run(self.content.morning_loop())
        assert self.ctx.sent == []

        # Same window, one source back: the retry must survive the in-window tick
        # (2026-12-18: the expiry check dropped it there) and send now.
        self.briefing = (None, intl, [{"name": "Seoul", "aq": None, "wx": {"tmp": 10}}], [])
        asyncio.run(self.content.morning_loop())
        assert len(self.ctx.sent) == 1


class TestMorningLoopGroupRetry:
    """A partly delivered pass retries only the failed group, never the delivered one."""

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
        ctx = _Ctx()
        monkeypatch.setattr(content, "_ctx", ctx)

        monkeypatch.setattr(
            content, "datetime", _frozen_datetime(datetime(2026, 12, 17, 8, 30, 10, tzinfo=KST))
        )
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1]]

        # Before next_at nothing happens, even inside the catch-up horizon.
        monkeypatch.setattr(
            content, "datetime", _frozen_datetime(datetime(2026, 12, 17, 8, 45, 0, tzinfo=KST))
        )
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1]]

        broken["on"] = False
        content._morning_retry["next_at"] = 0.0
        asyncio.run(content.morning_loop())
        assert [uids for uids, _m, _l in ctx.sent] == [[1], [2]]
        assert content._morning_retry == {}


class _RateAlertFixture:
    """Shared setup for rate_alert_loop tests (composition, not a Test base class)."""

    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.market as market
        import utils.market_rates as market_rates

        self.market = market
        self.bok = None

        async def _bok():
            return self.bok

        async def _fed():
            return None

        monkeypatch.setattr(market_rates, "_fetch_bok_rate_from_web", _bok)
        monkeypatch.setattr(market_rates, "_fetch_fed_rate_from_fomc", _fed)
        monkeypatch.setattr(market, "get_market_subscribers_for_time", lambda _slot: [1])
        monkeypatch.setattr(market, "_next_rate_poll", {})
        self.ctx = _Ctx()
        monkeypatch.setattr(market, "_ctx", self.ctx)
        yield

    def _today(self, days_ago: int = 0) -> str:
        return (datetime.now(KST) - timedelta(days=days_ago)).strftime("%y.%m.%d")

    def _run(self):
        self.market._next_rate_poll.clear()
        asyncio.run(self.market.rate_alert_loop())


class TestRateAlertEcosFallback(_RateAlertFixture):
    """ECOS fallback path: it reports the current value as both sides of the pair."""

    def test_a_legacy_value_only_key_seeds_rather_than_sends(self):
        """The legacy value is readable, so it supplies the missing previous
        value - but a value-only key is not history, so the first observation is
        recorded silently instead of announced (2026-09-06 live regression)."""
        from utils.db_storage import _load_category, mark_notification_sent

        mark_notification_sent("market", "rate_bok_3.00")
        date_str = self._today()
        self.bok = (2.75, 2.75, date_str)
        self._run()
        assert self.ctx.sent == []
        assert f"rate_bok_3.00_2.75_{date_str}" in _load_category("market")


class TestRateAlertLegacyOnlyDatabase(_RateAlertFixture):
    """Live regression 2026-09-06: a restart announced a months-old BOK move to
    three subscribers. The database held only legacy value-only keys
    (rate_bok_2.5 / 2.75 / 3.0), which the prefix check counted as history, so
    the loop believed it was reporting a change it had watched happen."""

    def _legacy_keys(self):
        from utils.db_storage import mark_notification_sent

        for state_key in ("rate_bok_2.5", "rate_bok_2.75", "rate_bok_3.0", "rate_fed_3.75"):
            mark_notification_sent("market", state_key)

    def test_a_legacy_only_database_seeds_instead_of_sending(self):
        self._legacy_keys()
        self.bok = (3.00, 2.75, self._today())
        self._run()
        assert self.ctx.sent == []


class TestBoothBurst:
    """One dcinside post carries 13-19 items (logs 2026-11-03 items=19); the burst gate counts posts."""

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
        monkeypatch.setattr(booth, "record_failure", lambda src, **kw: self.failures.append(src))
        self.ctx = _Ctx()
        monkeypatch.setattr(booth, "_ctx", self.ctx)
        yield

    def test_nineteen_items_in_one_post_are_sent(self):
        self.events = [{"eventId": f"e{i}", "sourcePageId": "p1"} for i in range(19)]
        asyncio.run(self.booth.booth_loop())
        assert [m for _u, m, _l in self.ctx.sent] == ["19 items"]
        assert self.failures == []

    def test_eleven_posts_reseed_without_dms(self):
        from utils.db_storage import _load_category

        self.events = [{"eventId": f"e{i}", "sourcePageId": f"p{i}"} for i in range(11)]
        asyncio.run(self.booth.booth_loop())
        assert self.ctx.sent == []
        assert self.failures == ["Booth feed"]
        assert {f"e{i}" for i in range(11)} <= set(_load_category("booth"))


class TestKospiCloseCatchup:
    """2026-11-24: Discord was down at 15:35, three zero-delivery sends burned the window."""

    @pytest.fixture(autouse=True)
    def _stub(self, monkeypatch):
        import loops.market as market
        import utils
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
        self.ctx = _Ctx()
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
        monkeypatch.setattr(utils, "fetch_yf_history", _none)

    def _tick(self, hour, minute):
        moment = datetime(2026, 11, 24, hour, minute, 0, tzinfo=KST)
        self.now = moment.timestamp()
        self.monkeypatch.setattr(self.market, "datetime", _frozen_datetime(moment))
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

    def test_nothing_is_sent_after_the_catchup_horizon(self):
        self._tick(18, 1)
        assert self.ctx.sent == []

    def test_a_close_sent_on_time_is_not_resent_by_catchup(self):
        self._tick(15, 35)
        self._tick(16, 40)
        assert len(self.ctx.sent) == 1

    def test_zero_delivery_give_up_leaves_the_close_to_catchup(self):
        """The socket can drop after the check: three 0-user sends must not keep the key."""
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
        moment = datetime(2026, 11, 24, hour, minute, second, tzinfo=KST)
        self.now = moment.timestamp()
        self.monkeypatch.setattr(self.market, "datetime", _frozen_datetime(moment))
        asyncio.run(self.market.market_loop())


def _load_market():
    from utils.db_storage import _load_category

    return _load_category("market")
