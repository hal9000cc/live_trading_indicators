"""Range Bars retain real calendar pivots from the source OHLCV."""

import numpy as np

from series_helpers import assert_axis


SYMBOL = 'btcusdt'
STEP = np.timedelta64(5, 'm')
PIVOT_DAY = np.datetime64('2022-07-01', 'D')
RESULT_DAY = PIVOT_DAY + np.timedelta64(1, 'D')
# Traditional levels for the previous day's H=120, L=90, C=108.
LEVELS = {
    'p': 106.0, 'r1': 122.0, 'r2': 136.0, 'r3': 152.0, 'r4': 168.0, 'r5': 184.0,
    's1': 92.0, 's2': 76.0, 's3': 62.0, 's4': 48.0, 's5': 34.0,
}


def calendar_tape():
    first = PIVOT_DAY.astype('datetime64[ms]')
    midnight = RESULT_DAY.astype('datetime64[ms]')
    # A whole day with distinct contributors to daily high, low and close.
    candles = [(first + i * STEP, 100.0, 110.0, 95.0, 100.0, 4.0) for i in range(288)]
    candles[12] = (candles[12][0], 100.0, 120.0, 95.0, 100.0, 4.0)
    candles[95] = (candles[95][0], 100.0, 110.0, 90.0, 100.0, 4.0)
    candles[-1] = (candles[-1][0], 100.0, 110.0, 95.0, 108.0, 4.0)
    # Different prices in the new day make a current-day or Range-bar basis detectable.
    candles.extend((midnight + i * STEP, 200.0, 220.0, 195.0, 208.0, 4.0)
                   for i in range(4))
    return candles


def assert_daily_pivot_levels(pivots, bars):
    assert_axis(bars)
    np.testing.assert_array_equal(pivots.time, bars.time)
    days = np.asarray(bars.time).astype('datetime64[D]')
    warmup = days == PIVOT_DAY
    computed = days == RESULT_DAY
    assert warmup.any() and computed.sum() > 1
    assert np.all(warmup | computed)
    for field, value in LEVELS.items():
        actual = np.asarray(getattr(pivots, field))
        assert actual.dtype == np.dtype('float64')
        assert actual.shape == days.shape
        assert np.isnan(actual[warmup]).all(), field
        np.testing.assert_allclose(actual[computed], value, rtol=0, atol=1e-9, err_msg=field)


def test_default_pivots_use_previous_utc_day_of_offline_ohlcv(offline_pools):
    pool = offline_pools(calendar_tape())
    series = pool.range_bars(SYMBOL, range_size=2.0, timeframe_low='5m')
    assert_daily_pivot_levels(series.PivotPoints(), series.OHLCV())
