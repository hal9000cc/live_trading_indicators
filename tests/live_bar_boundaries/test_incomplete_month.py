"""October/November inputs and manual OHLCV from TASK-014
9facb4213ddc4a612757af4e772013d077faaba0, tests/library_regressions/test_incomplete_month.py.
"""

import numpy as np
import pytest

from .helpers import result_rows


SYMBOL = "monthly-regression"
OCT_START = np.datetime64("2024-10-01", "ms")
NOV_START = np.datetime64("2024-11-01", "ms")
DAY = np.timedelta64(1, "D")

# October: first open 100, Oct 10 high 155, Oct 21 low 88, Oct 31 close 133,
# sum(10 through 40) = 775. November: first open 200, Nov 6 high 260, Nov 9 low 185,
# Nov 14 close 230, 14 * 40 + 3 * (0 + ... + 13) = 833.
OCTOBER = (OCT_START, 100, 155, 88, 133, 775)
NOVEMBER = (NOV_START, 200, 260, 185, 230, 833)


@pytest.fixture
def monthly_pool(clock, local_source, pools, evidence):
    clock.set("2024-11-15T14:30:20")
    october = [
        (OCT_START + i * DAY, 100 + i, 155 if i == 9 else 105 + i,
         88 if i == 20 else 97 + i, 133 if i == 30 else 101 + i, 10 + i)
        for i in range(31)
    ]
    november = [
        (NOV_START + i * DAY, 200 + 2 * i, 260 if i == 5 else 206 + 2 * i,
         185 if i == 8 else 196 + 2 * i, 230 if i == 13 else 203 + 2 * i, 40 + 3 * i)
        for i in range(14)
    ]
    local_source({(SYMBOL, "1d"): october + november})

    def get_months(include_incomplete):
        evidence("expected_months", [OCTOBER, NOVEMBER] if include_incomplete else [OCTOBER])
        actual = pools(OCT_START, with_incomplete_bar=include_incomplete).OHLCV(SYMBOL, "1M")
        evidence("public_months", result_rows(actual))
        return actual

    return get_months


def test_closed_only_month_axis(monthly_pool):
    np.testing.assert_array_equal(monthly_pool(False).time, [OCT_START])


def test_month_axis_includes_first_of_november(monthly_pool):
    np.testing.assert_array_equal(monthly_pool(True).time, [OCT_START, NOV_START])


def test_partial_november_has_manual_ohlcv(monthly_pool):
    # Compare the second month's OHLCV even if the separate axis test finds a wrong label.
    november_values = [row[1:] for row in result_rows(monthly_pool(True))[1:]]
    assert november_values == [NOVEMBER[1:]]


def test_completed_october_has_manual_ohlcv(monthly_pool):
    october = [row for row in result_rows(monthly_pool(False)) if row[0] == OCT_START]
    assert october == [OCTOBER]


def test_october_unchanged_when_including_november(monthly_pool):
    closed = [row for row in result_rows(monthly_pool(False)) if row[0] == OCT_START]
    including_partial = [row for row in result_rows(monthly_pool(True)) if row[0] == OCT_START]
    assert len(closed) == 1
    assert including_partial == closed
