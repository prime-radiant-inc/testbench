import pytest

from testbench.stats import fisher_p, rank_p


def test_rank_p_of_two_fives():
    assert rank_p([1, 2, 3, 4, 5], [6, 7, 8, 9, 10]) == pytest.approx(2 / 252)
    assert rank_p([6, 7, 8, 9, 10], [1, 2, 3, 4, 5]) == pytest.approx(2 / 252)
    assert rank_p([1, 2, 3, 4, 6], [5, 7, 8, 9, 10]) == pytest.approx(4 / 252)    # U = 1
    assert rank_p([1, 2, 3, 5, 7], [4, 6, 8, 9, 10]) == pytest.approx(14 / 252)   # U = 3


def test_rank_p_of_two_tens_turns_at_u_23():
    ten = list(range(11, 21))
    assert rank_p([1, 2, 3, 4, 5, 6, 7, 20.5, 20.6, 13.5], ten) < 0.05     # U = 23
    assert rank_p([1, 2, 3, 4, 5, 6, 7, 20.5, 20.6, 14.5], ten) >= 0.05    # U = 24


def test_a_tie_between_the_sides_moves_u_toward_the_middle():
    # One tie gives U = 0.5, taken as 1, not 0: the chance of U = 1 or less, either way round.
    assert rank_p([1, 2, 3, 4, 5], [5, 6, 7, 8, 9]) == pytest.approx(4 / 252)
    assert rank_p([5, 6, 7, 8, 9], [1, 2, 3, 4, 5]) == pytest.approx(4 / 252)


def test_rank_p_with_ties_and_empty_sides():
    assert rank_p([3, 3, 3, 3, 3], [3, 3, 3, 3, 3]) == 1.0
    assert rank_p([], [1, 2, 3]) == 1.0


def test_fisher_p():
    assert fisher_p(0, 5, 5, 5) == pytest.approx(2 / 252)
    assert fisher_p(1, 5, 5, 5) == pytest.approx(12 / 252)
    assert fisher_p(2, 5, 5, 5) == pytest.approx(42 / 252)
    assert fisher_p(3, 5, 3, 5) == 1.0
    assert fisher_p(0, 0, 3, 5) == 1.0
