from billing.prorate import prorate_cents


def test_prorate_rounds_exact_fraction():
    # 1000 * 10 / 30 = 333.33 -> 333 (buggy floor-first gives 330)
    assert prorate_cents(1000, 10, 30) == 333
