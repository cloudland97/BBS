from __future__ import annotations

import asyncio
import time
from collections import deque


class AsyncRateLimiter:
    __slots__ = ("_interval", "_lock", "_next_at")

    def __init__(self, rate: int, per: float = 1.0):
        if rate <= 0 or per <= 0:
            raise ValueError("rate and per must be positive")
        self._interval = per / rate
        self._lock: asyncio.Lock | None = None
        self._next_at = 0.0

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def acquire(self) -> None:
        async with self._get_lock():
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = self._next_at
            self._next_at = now + self._interval


class WindowRateLimiter:
    __slots__ = ("_rate", "_per", "_lock", "_starts", "_waiting")

    def __init__(self, rate: int, per: float):
        if rate <= 0 or per <= 0:
            raise ValueError("rate and per must be positive")
        self._rate = rate
        self._per = per
        self._lock: asyncio.Lock | None = None
        self._starts: deque[float] = deque()
        self._waiting = 0

    async def acquire(self) -> None:
        if self._lock is None:
            self._lock = asyncio.Lock()
        self._waiting += 1
        try:
            async with self._lock:
                while True:
                    now = time.monotonic()
                    while self._starts and now - self._starts[0] >= self._per:
                        self._starts.popleft()
                    if len(self._starts) < self._rate:
                        break
                    await asyncio.sleep(self._starts[0] + self._per - now)
                self._starts.append(now)
        finally:
            self._waiting -= 1

    def delay(self, n: int = 1) -> float:
        """Seconds until n more calls could start, behind the callers already in line. Callers
        refuse work on this figure: counting only started calls lets the line grow without end."""
        now = time.monotonic()
        live = [s for s in self._starts if now - s < self._per]
        short = n + self._waiting - (self._rate - len(live))
        if short <= 0:
            return 0.0
        # The k-th call in line starts when the k-th live start expires; past a full window
        # of them, one more period each time round.
        rounds, index = divmod(short - 1, self._rate)
        if index >= len(live):
            return self._per * rounds
        return max(0.0, live[index] + self._per * (rounds + 1) - now)
