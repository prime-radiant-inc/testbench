Add a `subtract(intervals: list[tuple[int, int]], cut: tuple[int, int]) -> list[tuple[int, int]]` function to `intervals.py` and test it in `tests/test_intervals.py`.

Exact specification (everything needed is already settled):
- `intervals` is sorted and non-overlapping, with half-open `[start, end)` bounds where `start < end`.
- `cut = (cut_start, cut_end)`: if `cut_start >= cut_end`, return a copy of `intervals` unchanged.
- Otherwise remove the sub-range `[cut_start, cut_end)` from every interval in `intervals`, preserving sorted order:
  - Disjoint intervals remain unchanged.
  - Partial overlap trims the left or right boundary.
  - Full coverage drops the interval.
  - Strict interior cut (`start < cut_start < cut_end < end`) splits one interval into two: `(start, cut_start)` and `(cut_end, end)`.

Use strict TDD: write the failing tests in `tests/test_intervals.py` before implementing `subtract` in `intervals.py`.
