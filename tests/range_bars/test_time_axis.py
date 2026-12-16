"""TASK-053 public time series: time, available_at, boundaries, duplicates, windows.

Expectations are hand-derived from the agreed rules: time[i] is the open of the
source candle where the bar started; available_at[i] is the close of the source
candle whose processing completed the bar; completed bars are selected by
available_at; duplicates are preserved in formation order.
"""

import numpy as np

from live_trading_indicators import Timeframe

import _oracle
from series_helpers import assert_axis, assert_series

DAY = '2022-07-01'
SYMBOL = 'btcusdt'
M = np.timedelta64(1, 'm')


def at(hhmm, seconds=0, ms=0):
    return (np.datetime64(f'{DAY}T{hhmm}', 'ms') + seconds * np.timedelta64(1, 's')
            + ms * np.timedelta64(1, 'ms'))


def rows_from(prices, first='09:00'):
    first_ms = np.datetime64(f'{DAY}T{first}', 'ms')
    return [(first_ms + i * M, o, h, l, c, v) for i, (o, h, l, c, v) in enumerate(prices)]


def oracle_rows(rows, range_size):
    return _oracle.closed_rows(_oracle.build_timed(rows, range_size, M))


# Scenario: one all-100.2 candle at 09:55, then the wide candle at 09:56
# (100.2, 102.3, 99.9, 101.0) completes exactly two range bars with the 09:57:00
# availability. Hand-computed with R=1.0:
#   bar1: opened 09:55 at 100.2, closed upward over [99.9, 100.9]
#   bar2: opened inside the 09:56 candle at 102.3, closed downward over [101.3, 102.3]
WIDE_PRICES = [(100.2, 100.2, 100.2, 100.2, 0.0),
               (100.2, 102.3, 99.9, 101.0, 0.0)]


def two_bars_wide_candle(first='09:55'):
    return rows_from(WIDE_PRICES, first=first)


def test_series_types_lengths_and_alignment(offline_pools):
    rows = two_bars_wide_candle()
    bars = offline_pools(rows).range_bars(SYMBOL, range_size=1.0).OHLCV()
    assert_axis(bars)
    assert len(bars) == 2
    assert set(bars.data_keys()) >= {'time', 'available_at'}
    # time is the open of the source candle that started each bar.
    np.testing.assert_array_equal(bars.time, [at('09:55'), at('09:56')])
    # Both bars were completed while processing the 09:56 candle: one stamp.
    np.testing.assert_array_equal(bars.available_at, [at('09:57'), at('09:57')])
    assert_series(bars, oracle_rows(rows, 1.0))


def test_completed_pair_invisible_until_source_candle_close(offline_pools):
    rows = two_bars_wide_candle()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    # At 09:56:59.999 neither bar is available yet.
    assert_series(series.OHLCV(at('09:00'), at('09:56', 59, 999)), [])
    # At 09:57:00 both appear at once, with one stamp and in formation order.
    both = series.OHLCV(at('09:00'), at('09:57'))
    assert_series(both, [
        (at('09:55'), 100.2, 100.9, 99.9, 100.9, 0.0, at('09:57')),
        (at('09:56'), 102.3, 102.3, 101.3, 101.3, 0.0, at('09:57')),
    ])
    assert both.available_at[0] == both.available_at[1]


def test_five_minute_source_boundary(offline_pools):
    # Same shape on a 5m source: the pair is completed by the candle opening
    # 09:55 and closing 10:00; it becomes available exactly at 10:00:00.
    first = np.datetime64(f'{DAY}T09:50', 'ms')
    rows = [(first, 100.2, 100.2, 100.2, 100.2, 0.0),
            (first + np.timedelta64(5, 'm'), 100.2, 102.3, 99.9, 101.0, 0.0)]
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0, timeframe_low='5m')
    assert_series(series.OHLCV(at('09:00'), at('09:59', 59, 999)), [])
    both = series.OHLCV(at('09:00'), at('10:00'))
    assert len(both) == 2
    np.testing.assert_array_equal(both.available_at, [at('10:00'), at('10:00')])
    np.testing.assert_array_equal(both.time, [first, first + np.timedelta64(5, 'm')])
    assert_axis(both)


def test_bar_started_before_window_is_returned_whole(offline_pools):
    # The bar started in the source minute 11:58 and confirmed in 12:03: a query
    # from 12:00 must include it with the full OHLCV and one availability stamp.
    prices = [(100.0, 100.0, 100.0, 100.0, 0.0),   # 11:55 opens bar A at 100
              (100.0, 100.0, 100.0, 100.0, 0.0),   # 11:56
              (100.0, 100.0, 100.0, 100.0, 0.0),   # 11:57
              (100.0, 100.0, 99.0, 99.0, 0.0),     # 11:58 closes A, opens bar B at 99
              (99.0, 99.0, 99.0, 99.0, 0.0),       # 11:59
              (99.0, 99.0, 99.0, 99.0, 0.0),       # 12:00
              (99.0, 99.0, 99.0, 99.0, 0.0),       # 12:01
              (99.51, 99.51, 99.51, 99.51, 0.0),   # 12:02 closes B upward at 99.5
              (99.51, 99.51, 99.51, 99.51, 0.0)]   # 12:03 current bar
    rows = rows_from(prices, first='11:55')
    series = offline_pools(rows).range_bars(SYMBOL, range_size=0.5)

    bar_b = (at('11:58'), 99.0, 99.5, 99.0, 99.5, 0.0, at('12:03'))
    full = series.OHLCV()
    assert len(full) == 2
    last = series_tuples_last(full)
    assert last == bar_b, f'bar B rows differ: {last}'

    hour = series.OHLCV(at('12:00'), at('13:00'))
    assert_series(hour, [bar_b])
    # Selection is by available_at, not by time: the row with time=11:58 shows up
    # in a window that starts at 12:00, and a window ending 12:02:59.999 excludes
    # it while still returning bar A (available 11:59).
    only_a = series.OHLCV(at('11:55'), at('12:02', 59, 999))
    assert len(only_a) == 1
    np.testing.assert_array_equal(only_a.time, [at('11:55')])
    np.testing.assert_array_equal(only_a.available_at, [at('11:59')])


def series_tuples_last(bars):
    from series_helpers import series_tuples
    rows = series_tuples(bars)
    return rows[-1]


def test_multiple_rows_same_available_at_preserved(offline_pools):
    # Two bars sharing one available_at must survive any slice as two ordered rows.
    rows = two_bars_wide_candle()
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    for window in ((at('09:00'), at('10:00')), (at('09:55'), at('09:57')),
                   (at('09:57'), at('09:57'))):
        bars = series.OHLCV(*window)
        assert len(bars) == 2, f'window {window} lost duplicate-stamp rows'
        np.testing.assert_array_equal(bars.available_at, [at('09:57'), at('09:57')])
        assert bars.time[0] < bars.time[1] or bars.time[0] == bars.time[1]
        # Formation order: the bar closed upward first.
        assert float(bars.close[0]) == 100.9
        assert float(bars.close[1]) == 101.3


def test_available_at_never_exposes_future(offline_pools):
    # For every row, available_at is the right boundary of a source candle; a
    # query ending mid-candle must not expose candles processed after it.
    prices = [(100.0, 101.6, 100.0, 101.6, 4.0),    # 09:00 closes a bar at 101.0
              (101.6, 101.6, 99.9, 99.9, 4.0),      # 09:01 closes downward at 100.6
              (99.9, 101.0, 99.9, 101.0, 4.0)]      # 09:02
    rows = rows_from(prices, first='09:00')
    series = offline_pools(rows).range_bars(SYMBOL, range_size=1.0)
    full = series.OHLCV()
    assert len(full) >= 1
    # Cutting the window inside the 09:02 candle hides the bars it would complete.
    inside = series.OHLCV(at('09:00'), at('09:02', 30))
    before = series.OHLCV(at('09:00'), at('09:02'))
    assert len(inside) == len(before)
    assert len(inside) < len(full) or float(np.sum(full.volume)) == 0.0
    assert_series(inside, _oracle.filter_window(oracle_rows(rows, 1.0),
                                                time_end=at('09:02')))


def test_regular_dependency_stops_before_bar_opening_at_horizon(clock, local_source, pools):
    clock.set('2022-07-02T00:00')
    times = [at('00:00'), at('00:05'), at('00:10')]
    rows = [(time, price, price, price, price, 1.0) for time, price in zip(times, (100.0, 101.0, 102.0))]
    local_source([{(SYMBOL, '5m'): rows}])
    pool = pools(times[0], times[-1])
    series = pool.range_bars(SYMBOL, range_size=1.0)

    regular = series.OHLCV.full_data(SYMBOL, Timeframe.t5m)
    assert regular.time.dtype == np.dtype('datetime64[ms]')
    np.testing.assert_array_equal(regular.time, times[:2])
    np.testing.assert_array_equal(regular.close, [100.0, 101.0])
