from intervals import merge


def test_merge_basic():
    assert merge([(1, 4), (4, 6), (8, 10), (9, 12)]) == [(1, 6), (8, 12)]
