"""Tests for the consecutive-failure Telegram escalation helper."""

import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils import failure_alert as fa


@pytest.fixture(autouse=True)
def _isolate_state(tmp_path, monkeypatch):
    """Keep the on-disk counters out of the repo's data/ directory."""
    monkeypatch.setattr(fa, "_STATE_PATH", str(tmp_path / "failure_alert_state.json"))
    monkeypatch.setattr(fa, "_loaded", False)
    # Each clock read advances 10 s so back-to-back calls are not collapsed as one burst.
    ticks = iter(range(0, 10**6, 10))
    monkeypatch.setattr(fa, "_monotonic", lambda: float(next(ticks)))
    wall = iter(range(0, 10**6, 10))
    monkeypatch.setattr(fa, "_now", lambda: float(next(wall)))
    fa._last_failure_at.clear()
    fa._streaks.clear()
    fa._alerted.clear()
    yield
    fa._streaks.clear()
    fa._alerted.clear()


class TestFailureAlert:
    def setup_method(self):
        fa._streaks.clear()
        fa._alerted.clear()

    def _capture(self, monkeypatch):
        sent = []

        async def fake_notify(text):
            sent.append(text)
            return True

        monkeypatch.setattr(fa, "_notify", fake_notify)
        return sent

    def test_alerts_once_at_threshold(self, monkeypatch):
        async def _run():
            sent = self._capture(monkeypatch)
            fa.record_failure("src", after_s=20)
            fa.record_failure("src", after_s=20)
            await asyncio.sleep(0)
            assert sent == []  # below threshold: silent

            fa.record_failure("src", after_s=20)
            await asyncio.sleep(0)
            assert len(sent) == 1
            assert "src" in sent[0] and "3" in sent[0]

            # further failures stay silent - one alert per outage
            fa.record_failure("src", after_s=20)
            fa.record_failure("src", after_s=20)
            await asyncio.sleep(0)
            assert len(sent) == 1

        asyncio.run(_run())

    def test_reminds_once_a_day_while_still_failing(self, monkeypatch):
        clock = {"t": 0.0}
        monkeypatch.setattr(fa, "_now", lambda: clock["t"])
        fa._undelivered.discard("src")

        async def _run():
            sent = self._capture(monkeypatch)
            # Hourly failures, like a poller: alert at T, nothing until T+24h, then one reminder.
            counts = {}
            for hour in range(26):
                clock["t"] = hour * 3600.0
                fa.record_failure("src", after_s=0)
                await asyncio.sleep(0)
                counts[hour] = len(sent)
            assert counts[0] == 1
            assert counts[23] == 1
            assert counts[24] == 2
            assert counts[25] == 2
            assert "src" in sent[1] and sent[1] != sent[0]

        asyncio.run(_run())

    def test_daily_source_still_gets_reminded(self, monkeypatch):
        # A once-a-day failure outlives the 6h stale-streak reset; the reminder must survive it.
        clock = {"t": 0.0}
        monkeypatch.setattr(fa, "_now", lambda: clock["t"])
        fa._undelivered.discard("daily")

        async def _run():
            sent = self._capture(monkeypatch)
            for t in (0.0, 86400.0 - 60, 2 * 86400.0 - 60):
                clock["t"] = t
                fa.record_failure("daily", after_s=0)
                await asyncio.sleep(0)
            assert len(sent) == 3

        asyncio.run(_run())

    def _give_up(self, monkeypatch, outcome):
        """Fail 'src' until its alert is given up while Telegram is down; returns sent texts."""
        sent = []

        async def fake_notify(text):
            sent.append(text)
            return outcome["ok"]

        monkeypatch.setattr(fa, "_notify", fake_notify)

        async def _run():
            for _ in range(fa._ALERT_SEND_ATTEMPTS):
                fa.record_failure("src", after_s=0)
                for _ in range(3):
                    await asyncio.sleep(0)

        asyncio.run(_run())
        assert "src" in fa._undelivered and "src" in fa._alerted
        return sent

    def test_recovery_of_an_undelivered_alert_sends_nothing(self, monkeypatch):
        outcome = {"ok": False}
        sent = self._give_up(monkeypatch, outcome)
        attempts = len(sent)
        outcome["ok"] = True

        async def _run():
            fa.record_success("src")
            for _ in range(3):
                await asyncio.sleep(0)

        asyncio.run(_run())
        assert len(sent) == attempts
        assert "src" not in fa._alerted and "src" not in fa._undelivered

    def test_undelivered_alert_is_resent_once_telegram_works(self, monkeypatch):
        outcome = {"ok": False}
        sent = self._give_up(monkeypatch, outcome)
        monkeypatch.setattr(fa, "_UNDELIVERED_RETRY_S", 0.0)
        outcome["ok"] = True

        async def _run():
            fa.record_failure("src", after_s=0)
            for _ in range(3):
                await asyncio.sleep(0)
            assert "src" not in fa._undelivered
            # Delivered now, so the operator gets the recovery notice too.
            fa.record_success("src")
            for _ in range(3):
                await asyncio.sleep(0)

        before = len(sent)
        asyncio.run(_run())
        assert len(sent) == before + 2
        assert "src" in sent[-2] and "src" in sent[-1]
        assert sent[-2] != sent[-1]


class TestBoothFeedStall:
    """The booth feed answers 200 with an empty list on a quiet day, so the
    fetch-failure alert cannot see a dead collector: booth alerts went silent
    from 2026-09-16 while every request still succeeded."""

    def _capture(self, monkeypatch):
        sent = []

        async def fake_notify(text):
            sent.append(text)
            return True

        monkeypatch.setattr(fa, "_notify", fake_notify)
        return sent

    def _set_last_event(self, monkeypatch, hours_ago):
        from utils import booth_fetch

        last = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        monkeypatch.setattr(booth_fetch, "latest_notification_time", lambda _c: last)

    def test_long_silence_alerts(self, monkeypatch):
        async def _run():
            from utils import booth_fetch

            sent = self._capture(monkeypatch)
            self._set_last_event(monkeypatch, 60)
            booth_fetch._check_feed_stall([])
            await asyncio.sleep(0)
            assert len(sent) == 1
            assert "Booth signal feed (no events)" in sent[0]

            # still empty on the next tick: one alert per outage, not per poll
            booth_fetch._check_feed_stall([])
            await asyncio.sleep(0)
            assert len(sent) == 1

        asyncio.run(_run())


class TestStatePersistence:
    """LIVE-4: while the bot restarted every few minutes the in-memory streak
    never reached the threshold, so a source that failed 79 times running
    produced no alert at all."""

    def _reload(self):
        """Simulate a restart: drop the in-memory counters, keep the file."""
        fa._streaks.clear()
        fa._alerted.clear()
        fa._loaded = False

    def test_streak_survives_a_restart(self, monkeypatch):
        async def _run():
            sent = []

            async def fake_notify(text):
                sent.append(text)
                return True

            monkeypatch.setattr(fa, "_notify", fake_notify)

            fa.record_failure("src", after_s=20)
            fa.record_failure("src", after_s=20)
            self._reload()
            fa.record_failure("src", after_s=20)
            await asyncio.sleep(0)
            assert len(sent) == 1

        asyncio.run(_run())
