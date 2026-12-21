from cache import TTLCache


def test_eviction_does_not_drop_active_key():
    now = 0.0
    cache = TTLCache(max_size=2, ttl=10.0, clock=lambda: now)
    cache.set("a", 1)
    now = 4.0
    cache.set("b", 2)
    now = 11.0  # "a" has expired, "b" is still active (expires at 14.0)
    cache.set("c", 3)
    cache.set("c", 30)  # updating existing key should not evict "b"
    assert cache.get("b") == 2
    assert cache.get("c") == 30
