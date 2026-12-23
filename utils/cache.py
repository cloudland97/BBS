"""Simple TTL cache for single-value caches and key-value maps."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

_MISSING = object()


class TTLKeyCache:
    """Key-value TTL cache."""

    __slots__ = ("_cache", "default_ttl", "_purge_at")

    def __init__(self, default_ttl: float):
        self._cache: dict[str, tuple[Any, float]] = {}  # key -> (data, expires_at)
        self.default_ttl = default_ttl
        self._purge_at = 256

    def get(self, key: str, default: Any = None) -> Any:
        """Return cached value if valid, else default."""
        entry = self._cache.get(key)
        if entry is not None and time.monotonic() < entry[1]:
            return entry[0]
        self._cache.pop(key, None)
        return default

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        ttl = ttl if ttl is not None else self.default_ttl
        now = time.monotonic()
        self._cache[key] = (value, now + ttl)
        # Expired entries leave only on a read of the same key, so per-user keys would pile up.
        if len(self._cache) >= self._purge_at:
            self._cache = {k: e for k, e in self._cache.items() if e[1] > now}
            self._purge_at = max(256, 2 * len(self._cache))

    def invalidate(self, key: str) -> None:
        self._cache.pop(key, None)

    def clear(self) -> None:
        self._cache.clear()


class SingleFlight:
    """Share one in-flight awaitable per key among concurrent callers."""

    __slots__ = ("_tasks",)

    def __init__(self):
        self._tasks: dict[Any, asyncio.Future] = {}

    async def run(self, key: Any, factory: Callable[[], Awaitable[Any]]) -> Any:
        """Await the in-flight work for key, starting it if absent. Caller cancellation leaves the work running."""
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._tasks[key] = task

            def _done(t: asyncio.Future, key: Any = key) -> None:
                if self._tasks.get(key) is t:
                    del self._tasks[key]
                if not t.cancelled():
                    t.exception()  # mark retrieved; waiters re-raise it

            task.add_done_callback(_done)
        return await asyncio.shield(task)


class TTLCache:
    """Single-value cache with time-to-live. Safe only within a single async event loop (no locks)."""

    __slots__ = ("_ttl", "_data", "_ts")

    def __init__(self, ttl: float):
        self._ttl = ttl
        self._data = None
        self._ts = 0.0

    def get(self):
        """Return cached data if still valid, else None."""
        if self._data is not None and (time.monotonic() - self._ts) < self._ttl:
            return self._data
        return None

    def set(self, data):
        """Store data with current timestamp."""
        self._data = data
        self._ts = time.monotonic()

    def get_stale(self, max_age: float | None = None):
        """Cached data regardless of TTL expiry, or None if never set.

        max_age bounds staleness; without it a dead upstream pins the last good value forever."""
        if self._data is None:
            return None
        if max_age is not None and (time.monotonic() - self._ts) > max_age:
            return None
        return self._data

    def age(self) -> float | None:
        """Seconds since the cached value was stored, or None if never set."""
        if self._data is None:
            return None
        return time.monotonic() - self._ts

    def clear(self):
        """Invalidate the cache."""
        self._data = None
        self._ts = 0.0
