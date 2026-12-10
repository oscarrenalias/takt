from invoicekit.tax import tax_for


def test_basic():
    assert tax_for(10000, 0.1) == 1000


def test_half_up_rounds_exact_half_up():
    # 5 * 0.1 = 0.5 -> 1 (banker's rounding would give 0)
    assert tax_for(5, 0.1) == 1
    # 25 * 0.1 = 2.5 -> 3 (banker's rounding would give 2)
    assert tax_for(25, 0.1) == 3


def test_rounds_down_below_half():
    assert tax_for(24, 0.1) == 2


def test_zero():
    assert tax_for(0, 0.2) == 0
    assert tax_for(1000, 0) == 0
