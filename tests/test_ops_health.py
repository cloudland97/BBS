import asyncio
from datetime import datetime, timedelta

import pytest

from config import KST
from utils import ops_health

NOW = datetime(2026, 9, 7, 12, 0, tzinfo=KST)


def _line(stamp: str, seconds: int = 5) -> str:
    return f"[{stamp}] bot exited after {seconds}s - backing off 300s"


class TestCheckRestartStorm:
    @pytest.fixture(autouse=True)
    def _capture(self, monkeypatch, tmp_path):
        self.sent = []

        async def _fake_notify(text):
            self.sent.append(text)

        monkeypatch.setattr(ops_health, "_notify", _fake_notify)
        self.log = tmp_path / "startup_error.txt"
        yield

    def _write(self, count, base=datetime(2026, 9, 7, 11, 0)):
        lines = [
            _line((base + timedelta(minutes=i * 5)).strftime("%Y-%m-%d %H:%M:%S.00"))
            for i in range(count)
        ]
        self.log.write_text("\n".join(lines), encoding="utf-8")

    def test_crossing_the_threshold_alerts_once(self):
        self._write(5)
        asyncio.run(ops_health.check_restart_storm(self.log, now=NOW))
        assert len(self.sent) == 1
        assert "5" in self.sent[0]


class TestCheckMissedWindows:
    @pytest.fixture(autouse=True)
    def _capture(self, monkeypatch):
        self.sent = []

        async def _fake_notify(text):
            self.sent.append(text)

        async def _no_refresh(_year):
            return None

        monkeypatch.setattr(ops_health, "_notify", _fake_notify)
        monkeypatch.setattr(ops_health, "refresh_krx_holidays", _no_refresh)
        monkeypatch.setattr(ops_health, "scheduled_windows", self._windows)
        yield

    def _windows(self, now, **_kwargs):
        return [("morning 08:30", "morning_daily", "2026-09-07", "08:30")]

    def test_an_unmarked_past_window_is_reported(self):
        missed = asyncio.run(ops_health.check_missed_windows(now=NOW))
        assert missed == ["morning 08:30"]
        assert len(self.sent) == 1
        assert "morning 08:30" in self.sent[0]
