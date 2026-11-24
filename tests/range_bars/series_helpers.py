"""Series-level helpers for TASK-053 tests (assertions over public outputs)."""

import numpy as np

FIELDS = ('open', 'high', 'low', 'close', 'volume')
TIME_FIELDS = ('time', 'available_at')


def to_ms(values):
    return np.asarray(values, dtype='datetime64[ms]')


def series_tuples(bars):
    """Public output rows as plain tuples (time, o, h, l, c, v, available_at)."""
    n = len(bars)
    return [(bars.time[i], bars.open[i], bars.high[i], bars.low[i], bars.close[i],
             bars.volume[i], bars.available_at[i]) for i in range(n)]


def assert_series(bars, expected_rows, atol=1e-9):
    """Strict row-by-row comparison against oracle tuples.

    expected_rows: (time, open, high, low, close, volume, available_at).
    Empty comparisons are explicit: pass [] to require an empty result.
    """
    assert len(bars) == len(expected_rows), (
        f'row count: actual={len(bars)} expected={len(expected_rows)}\n'
        f'actual={series_tuples(bars)}\nexpected={list(expected_rows)}')
    if not expected_rows:
        return
    actual_time = np.asarray(bars.time)
    np.testing.assert_array_equal(actual_time, to_ms([row[0] for row in expected_rows]),
                                  err_msg='field=time')
    for index, name in enumerate(FIELDS, start=1):
        actual = np.asarray(getattr(bars, name), dtype='float64')
        expected = np.asarray([row[index] for row in expected_rows], dtype='float64')
        assert np.allclose(actual, expected, rtol=0, atol=atol), (
            f'field={name}: actual={actual} expected={expected}')
    available = np.asarray(bars.available_at)
    np.testing.assert_array_equal(available, to_ms([row[6] for row in expected_rows]),
                                  err_msg='field=available_at')


def assert_axis(bars):
    """Common structural invariants of a Range Bars OHLCV output."""
    n = len(bars)
    assert bars.time.dtype == np.dtype('datetime64[ms]')
    assert bars.available_at.dtype == np.dtype('datetime64[ms]')
    assert len(bars.available_at) == n
    assert len(bars) == n
    for field in FIELDS:
        values = np.asarray(getattr(bars, field))
        assert values.dtype == np.dtype('float64')
        assert values.shape == (n,)
    if n:
        keys = set(bars.data_keys())
        assert {'time', *FIELDS, 'available_at'} <= keys
        # available_at is monotonic: bars are delivered in formation order.
        assert np.all(np.diff(bars.available_at) >= np.timedelta64(0, 'ms'))


def range_invariants(bars, range_size, atol=1e-6):
    """Every completed row respects the agreed geometry."""
    for row in range(len(bars)):
        high = float(bars.high[row])
        low = float(bars.low[row])
        open_ = float(bars.open[row])
        close = float(bars.close[row])
        assert high - low <= range_size + atol, f'row {row}: width {high - low}'
        assert low - atol <= open_ <= high + atol, f'row {row}: open outside range'
        assert low - atol <= close <= high + atol, f'row {row}: close outside range'
        assert float(bars.volume[row]) >= 0.0, f'row {row}: negative volume'
