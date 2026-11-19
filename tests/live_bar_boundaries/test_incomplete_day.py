import numpy as np
import pytest

from live_trading_indicators import OHLCV_day, Timeframe

from .helpers import FIELDS, HOUR, assert_supplied_rows, columns, price_row, result_rows, utc


DATE = np.datetime64("2024-01-10", "D")
MIDNIGHT = utc(DATE)


@pytest.mark.parametrize("duplicate", [False, True], ids=["unique-input", "repeated-source-label"])
def test_incomplete_day_aligns_late_open_and_preserves_real_rows(duplicate, evidence):
    expected = [
        price_row(MIDNIGHT + 4 * HOUR, 310, 51),
        price_row(MIDNIGHT + 5 * HOUR, 250, 0),
        price_row(MIDNIGHT + 7 * HOUR, 190, 61),
    ]
    supplied = expected[:2] + expected[1:] if duplicate else expected
    day = OHLCV_day({
        "symbol": "late-opening-day",
        "timeframe": Timeframe.t1h,
        "source": "local-day-diagnostic",
        "is_incomplete_day": True,
        **dict(zip(FIELDS, columns(supplied))),
    })
    before = result_rows(day)
    assert before == supplied
    evidence("day_before_fix", before)

    day.fix_errors(DATE)
    after = result_rows(day)
    evidence("day_after_fix", after)
    assert_supplied_rows(after, expected)
    np.testing.assert_array_equal(day.time, MIDNIGHT + np.arange(8) * HOUR)
    day.check_day_data(day.symbol, day.timeframe, DATE)
    day.restore_bar_data()
    assert_supplied_rows(result_rows(day), expected)
    # 06:00 can use 05:00's close even though that bar's volume was zero.
    gap_close = expected[1][4]
    assert day.close[6] == gap_close
    np.testing.assert_array_equal([day.open[6], day.high[6], day.low[6], day.volume[6]],
                                  [gap_close, gap_close, gap_close, 0])
    for field in ("open", "high", "low", "close"):
        assert np.isnan(day.data[field][:4]).all()
