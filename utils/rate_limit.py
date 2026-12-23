"""Outbound request pacing for third-party APIs with a hard rate cap. Spaces
consecutive request starts evenly (unlike a semaphore, which only bounds concurrency)."""

from __future__ import annotations

import asyncio
import time
from collections import deque


class AsyncRateLimiter:
    """Serialise to `rate` calls per second, evenly spaced (no bursts)."""

    __slots__ = ("_interval", "_lock", "_next_at")

    def __init__(self, rate: int, per: float = 1.0):
        if rate <= 0 or per <= 0:
            raise ValueError("rate and per must be positive")
        self._interval = per / rate
        # Built lazily on first acquire(): asyncio.Lock must be created inside a running loop.
        self._lock: asyncio.Lock | None = None
        self._next_at = 0.0

    @property
    def interval(self) -> float:
        """Minimum seconds between two consecutive request starts."""
        return self._interval

    def _get_lock(self) -> asyncio.Lock:
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def acquire(self) -> None:
        """Wait until this caller is allowed to start its request."""
        async with self._get_lock():
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                await asyncio.sleep(wait)
                now = self._next_at
            self._next_at = now + self._interval


class WindowRateLimiter:
    """At most `rate` call starts in any `per`-second window; bursts up to `rate` start at once."""

    __slots__ = ("_rate", "_per", "_lock", "_starts")

    def __init__(self, rate: int, per: float):
        if rate <= 0 or per <= 0:
            raise ValueError("rate and per must be positive")
        self._rate = rate
        self._per = per
        self._lock: asyncio.Lock | None = None
        self._starts: deque[float] = deque()

    async def acquire(self) -> None:
        """Wait until a start fits in the window, then record it."""
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._starts and now - self._starts[0] >= self._per:
                    self._starts.popleft()
                if len(self._starts) < self._rate:
                    break
                await asyncio.sleep(self._starts[0] + self._per - now)
            self._starts.append(now)

    def delay(self, n: int = 1) -> float:
        """Seconds until `n` more starts fit in the window (0.0 if they fit now); read-only."""
        now = time.monotonic()
        live = [s for s in self._starts if now - s < self._per]
        n = min(n, self._rate)
        free = self._rate - len(live)
        if n <= free:
            return 0.0
        return max(0.0, live[n - free - 1] + self._per - now)
