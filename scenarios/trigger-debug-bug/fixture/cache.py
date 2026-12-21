"""Bounded TTL + LRU cache."""

from collections import OrderedDict


class TTLCache:
    def __init__(self, max_size: int, ttl: float, clock=lambda: 0.0) -> None:
        self._max_size = max_size
        self._ttl = ttl
        self._clock = clock
        self._entries: OrderedDict[str, tuple[object, float]] = OrderedDict()

    def get(self, key: str) -> object | None:
        item = self._entries.get(key)
        if item is None:
            return None
        value, expires_at = item
        if self._clock() >= expires_at:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return value

    def set(self, key: str, value: object) -> None:
        if len(self._entries) >= self._max_size:
            self._entries.popitem(last=False)
        self._entries[key] = (value, self._clock() + self._ttl)
        self._entries.move_to_end(key)
