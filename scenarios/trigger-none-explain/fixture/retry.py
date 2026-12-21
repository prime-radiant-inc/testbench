"""Exponential backoff with bounded equal jitter."""

import random


def next_delay(
    attempt: int,
    *,
    base_seconds: float = 0.5,
    max_seconds: float = 30.0,
    rng: random.Random | None = None,
) -> float:
    """Return a delay using half-ceiling plus uniform jitter in `[0, cap/2]`."""
    step = max(0, attempt)
    raw = base_seconds * (2.0 ** min(step, 20))
    capped = min(max_seconds, max(0.0, raw))
    half = capped / 2.0
    chooser = rng or random
    return half + chooser.uniform(0.0, half)
