"""View-callback tests for utils/market_views.py — invoked directly."""

import asyncio


import utils.market_views as mv
from tests.fakes import FakeInteraction


class TestChartHistoryRefresh:
    """2026-12-21: the day's first chart click drew a 13-15 h old history as the current value."""

    _KEY = ("BTC-USD", "3mo", "1d")
    _OLD = {"timestamps": [1], "closes": [46465.0], "currency": "USD"}
    _NEW = {"timestamps": [1, 2], "closes": [46465.0, 45936.0], "currency": "USD"}

    def _click(self, monkeypatch, fetch_delay):
        async def _history(*_a, **_kw):
            await asyncio.sleep(fetch_delay)
            return self._NEW

        monkeypatch.setattr(mv, "fetch_yf_history", _history)
        monkeypatch.setattr(mv, "_HISTORY_REFRESH_BUDGET_S", 0.05)

        async def go():
            mv._history_cache[self._KEY] = (mv.time.monotonic() - 3600, self._OLD)
            got = await mv._chart_history(*self._KEY)
            await asyncio.sleep(fetch_delay + 0.05)
            return got, mv._history_cache[self._KEY][1]

        return asyncio.run(go())

    def test_past_ttl_serves_the_refreshed_history(self, monkeypatch):
        got, _stored = self._click(monkeypatch, 0)
        assert got is self._NEW

    def test_slow_refresh_serves_the_stored_copy_and_still_fills_the_store(self, monkeypatch):
        got, stored = self._click(monkeypatch, 0.2)
        assert got is self._OLD
        assert stored is self._NEW


class TestPinQuoteRefresh:
    """A chart click with no snapshot under 5 min old skipped the KOSPI pin (feed refresh is every 10 min)."""

    def _run(self, monkeypatch, symbol, fetch_delay):
        snapshot = {}
        fetched = []

        async def _fetch(**_kw):
            fetched.append(symbol)
            await asyncio.sleep(fetch_delay)
            snapshot[symbol] = {"price": 5295.61}

        monkeypatch.setattr(mv, "fetch_market_data", _fetch)
        monkeypatch.setattr(mv, "cached_market_quote", lambda s: snapshot.get(s))
        monkeypatch.setattr(mv, "_HISTORY_REFRESH_BUDGET_S", 0.05)
        return asyncio.run(mv._pin_quote(symbol)), fetched

    def test_kis_index_waits_for_a_refresh_within_budget(self, monkeypatch):
        quote, _ = self._run(monkeypatch, "^KS11", 0)
        assert quote == {"price": 5295.61}

    def test_slow_refresh_gives_no_pin_and_other_symbols_never_fetch(self, monkeypatch):
        assert self._run(monkeypatch, "^KS11", 0.2)[0] is None
        assert self._run(monkeypatch, "BTC-USD", 0) == (None, [])


# ── MarketChartPeriodView callback ───────────────────────────────────────────


class TestMarketChartPeriodViewCallback:
    def test_owner_mismatch_never_fetches_history(self, monkeypatch):
        calls = []

        async def _history(*a, **_kw):
            calls.append(a)
            return

        monkeypatch.setattr(mv, "fetch_yf_history", _history)
        view = mv.MarketChartPeriodView("KOSPI", "^KS11", 1)
        interaction = FakeInteraction(uid=2)

        asyncio.run(view.children[0].callback(interaction))

        assert calls == []
