"""Exact two-sided tests of whether two arms differ, worked out by counting, not approximated."""

import math
from collections.abc import Sequence
from functools import cache


@cache
def _arrangements(n: int, m: int) -> tuple[int, ...]:
    """How many of the orderings of n values from one side and m from the other, all distinct,
    give each Mann-Whitney U from 0 to n*m."""
    if n == 0 or m == 0:
        return (1,)
    counts = [0] * (n * m + 1)
    # The largest value is from the first side, and beats all m of the other, or it is not.
    for u, count in enumerate(_arrangements(n - 1, m)):
        counts[u + m] += count
    for u, count in enumerate(_arrangements(n, m - 1)):
        counts[u] += count
    return tuple(counts)


def rank_p(a: Sequence[float], b: Sequence[float]) -> float:
    """The two-sided chance, under no difference, of a Mann-Whitney U at least as lopsided as
    this one; 1.0 when either side is empty.

    U counts, over every pairing of a value from `a` with one from `b`, how often the first is
    larger, a tie counting half. A U that ties leave between two whole numbers is moved toward
    the middle. The count of arrangements assumes no ties, so with many tied values the chance
    of a false `clear` can be a little above one in twenty."""
    if not a or not b:
        return 1.0
    u = sum(1.0 if x > y else 0.5 if x == y else 0.0 for x in a for y in b)
    pairs = len(a) * len(b)
    if 2 * u < pairs:
        u = math.ceil(u)
    elif 2 * u > pairs:
        u = math.floor(u)
    lopsided = abs(2 * u - pairs)
    counts = _arrangements(len(a), len(b))
    as_lopsided = sum(count for k, count in enumerate(counts) if abs(2 * k - pairs) >= lopsided)
    return as_lopsided / math.comb(len(a) + len(b), len(a))


def fisher_p(yes_a: int, n_a: int, yes_b: int, n_b: int) -> float:
    """The two-sided chance from Fisher's exact test: the total chance of every table with these
    margins that is no more likely than the one seen; 1.0 when either `n` is zero."""
    if n_a == 0 or n_b == 0:
        return 1.0
    yes = yes_a + yes_b
    # Each table's weight is its chance times comb(n_a + n_b, yes), a whole number, so two
    # equally likely tables always compare equal.
    weights = [math.comb(n_a, x) * math.comb(n_b, yes - x)
               for x in range(max(0, yes - n_b), min(n_a, yes) + 1)]
    seen = math.comb(n_a, yes_a) * math.comb(n_b, yes_b)
    return sum(w for w in weights if w <= seen) / math.comb(n_a + n_b, yes)
