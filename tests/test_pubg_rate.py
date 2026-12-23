"""PUBG key rate-limit contract: 429 handling, match_ids parsing, window delay (2026-12-17)."""

import asyncio
import time

from utils import pubg_fetch
from utils.rate_limit import WindowRateLimiter


class _Resp:
    def __init__(self, status, payload=None, headers=None):
        self.status = status
        self._payload = payload or {}
        self.headers = headers or {}

    async def json(self):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    def __init__(self, resp):
        self._resp = resp

    def get(self, *a, **kw):
        return self._resp


def test_429_blocks_calls_without_counting_as_outage(monkeypatch):
    failures = []
    monkeypatch.setattr(pubg_fetch, "record_failure", lambda *a, **kw: failures.append(a))
    resp = _Resp(429, headers={"X-RateLimit-Reset": str(time.time() + 30)})
    monkeypatch.setattr(pubg_fetch, "_get_session", lambda: _Session(resp))

    result = asyncio.run(pubg_fetch.fetch_pubg_player("someone", "key"))

    assert result is pubg_fetch.PUBG_API_ERROR
    assert failures == []
    assert 25 <= pubg_fetch.pubg_wait_seconds() <= 31


def test_player_lookup_returns_match_ids(monkeypatch):
    payload = {
        "data": [
            {
                "id": "account.1",
                "attributes": {"name": "Someone"},
                "relationships": {"matches": {"data": [{"id": "m1"}, {"id": "m2"}]}},
            }
        ]
    }
    monkeypatch.setattr(pubg_fetch, "_get_session", lambda: _Session(_Resp(200, payload)))

    player = asyncio.run(pubg_fetch.fetch_pubg_player("someone", "key"))

    assert player["match_ids"] == ["m1", "m2"]


def test_window_delay_reports_time_until_slot_frees():
    limiter = WindowRateLimiter(rate=2, per=60.0)

    async def _fill():
        await limiter.acquire()
        await limiter.acquire()

    asyncio.run(_fill())

    assert 58 < limiter.delay(1) <= 60
    assert 58 < limiter.delay(5) <= 60  # n is capped at the rate
    assert WindowRateLimiter(rate=2, per=60.0).delay(2) == 0.0
