from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

_MISSING = object()


class TTLKeyCache:
    __slots__ = ("_cache", "default_ttl", "_purge_at")

    def __init__(self, default_ttl: float):
        self._cache: dict[str, tuple[Any, float]] = {}
        self.default_ttl = default_ttl
        self._purge_at = 256

    def get(self, key: str, default: Any = None) -> Any:
        entry = self._cache.get(key)
        if entry is not None and time.monotonic() < entry[1]:
            return entry[0]
        self._cache.pop(key, None)
        return default

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        ttl = ttl if ttl is not None else self.default_ttl
        now = time.monotonic()
        self._cache[key] = (value, now + ttl)
        if len(self._cache) >= self._purge_at:
            self._cache = {k: e for k, e in self._cache.items() if e[1] > now}
            self._purge_at = max(256, 2 * len(self._cache))

    def invalidate(self, key: str) -> None:
        self._cache.pop(key, None)

    def clear(self) -> None:
        self._cache.clear()


class SingleFlight:
    __slots__ = ("_tasks",)

    def __init__(self):
        self._tasks: dict[Any, asyncio.Future] = {}

    async def run(self, key: Any, factory: Callable[[], Awaitable[Any]]) -> Any:
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.ensure_future(factory())
            self._tasks[key] = task

            def _done(t: asyncio.Future, key: Any = key) -> None:
                if self._tasks.get(key) is t:
                    del self._tasks[key]
                if not t.cancelled():
                    t.exception()

            task.add_done_callback(_done)
        return await asyncio.shield(task)


class TTLCache:
    __slots__ = ("_ttl", "_data", "_ts")

    def __init__(self, ttl: float):
        self._ttl = ttl
        self._data = None
        self._ts = 0.0

    def get(self):
        if self._data is not None and (time.monotonic() - self._ts) < self._ttl:
            return self._data
        return None

    def set(self, data):
        self._data = data
        self._ts = time.monotonic()

    def get_stale(self, max_age: float | None = None):
        if self._data is None:
            return None
        if max_age is not None and (time.monotonic() - self._ts) > max_age:
            return None
        return self._data

    def age(self) -> float | None:
        if self._data is None:
            return None
        return time.monotonic() - self._ts

    def expire(self):
        self._ts = min(self._ts, time.monotonic() - self._ttl)

    def clear(self):
        self._data = None
        self._ts = 0.0
