"""Half-open integer interval helpers."""


def merge(intervals: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Merge overlapping or adjacent `[start, end)` intervals in sorted order."""
    valid = sorted((s, e) for s, e in intervals if s < e)
    merged: list[tuple[int, int]] = []
    for start, end in valid:
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
    return merged
