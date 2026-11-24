"""TASK-053 live delivery with and without the current bar.

The live clock controls which source candles are closed. Completed bars update
only at source candle closes; with_incomplete_bar adds exactly one trailing
current row while a source candle is forming.
"""

import numpy as np

from series_helpers import assert_series

DAY = '2022-07-01'
M = np.timedelta64(1, 'm')
SYMBOL = 'btcusdt'

# R=1.0 scenario reused across the live checks:
#   09:55 flat 100.2            -> current bar opens at 100.2 (available 09:56)
#   09:56 (100.2,102.3,99.9,101.0) -> closes two bars at 09:57, opens 101.0
#   09:57 flat 101.0            -> still one current bar, close unchanged
#   09:58 flat 102.01           -> strict exit closes the 101.0 bar at 102.00,
#                                  opens the current bar at 102.01 (09:59)
PRICES = [(100.2, 100.2, 100.2, 100.2, 0.0),
          (100.2, 102.3, 99.9, 101.0, 0.0),
          (101.0, 101.0, 101.0, 101.0, 0.0),
          (102.01, 102.01, 102.01, 102.01, 0.0)]


def at(hhmm, seconds=0):
    return np.datetime64(f'{DAY}T{hhmm}', 'ms') + seconds * np.timedelta64(1, 's')


def live_rows_data():
    first = at('09:55')
    return [(first + i * M, o, h, l, c, v) for i, (o, h, l, c, v) in enumerate(PRICES)]


def make_pool(pools, with_incomplete):
    return pools('2022-07-01T09:55', None, with_incomplete_bar=with_incomplete) \
        .range_bars(SYMBOL, range_size=1.0)


def test_nothing_available_before_first_source_close(clock, local_source, pools):
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    clock.set(f'{DAY}T09:55:30')
    for flag in (False, True):
        bars = make_pool(pools, flag).OHLCV()
        assert len(bars) == 0, f'with_incomplete_bar={flag} leaked an unaccounted candle'


def test_exact_touch_visible_only_as_current(clock, local_source, pools):
    # Clock at the close of the 09:56 candle: two bars are completed, the third
    # is current. A separate touch-only history keeps a full-width bar current
    # without publishing it as completed.
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    clock.set(f'{DAY}T09:57:00')
    closed = make_pool(pools, False).OHLCV()
    with_current = make_pool(pools, True).OHLCV()
    assert len(closed) == 2
    assert len(with_current) == 3
    # Identical completed prefix in both modes.
    np.testing.assert_array_equal(with_current.time[:2], closed.time)
    np.testing.assert_array_equal(np.asarray(with_current.close)[:2],
                                  np.asarray(closed.close))
    # The current row is the bar opened at 101.0 by the downward exit.
    assert with_current.time[2] == at('09:56')
    assert with_current.available_at[2] == at('09:57')
    assert float(with_current.open[2]) == 101.0
    assert float(with_current.high[2]) == 101.0 and float(with_current.low[2]) == 101.0


def test_current_updates_only_on_source_close(clock, local_source, pools):
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    series = make_pool(pools, True)
    clock.set(f'{DAY}T09:57:30')
    first = series.OHLCV()
    again = series.OHLCV()
    clock.set(f'{DAY}T09:57:59')
    third = series.OHLCV()
    assert len(first) == len(again) == len(third) == 3
    for other in (again, third):
        np.testing.assert_array_equal(other.time, first.time)
        np.testing.assert_array_equal(other.available_at, first.available_at)
        np.testing.assert_allclose(np.asarray(other.close), np.asarray(first.close),
                                   rtol=0, atol=1e-12)
        np.testing.assert_allclose(np.asarray(other.volume), np.asarray(first.volume),
                                   rtol=0, atol=1e-12)
    # Nothing about the forming 09:57 candle leaked before its close.
    np.testing.assert_array_equal(first.available_at,
                                  [at('09:57'), at('09:57'), at('09:57')])


def test_strict_exit_publishes_old_bar_once_and_opens_current(clock, local_source, pools):
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    series_false = make_pool(pools, False)
    series_true = make_pool(pools, True)
    clock.set(f'{DAY}T09:59:00')
    closed = series_false.OHLCV()
    # The 09:58 candle closed one more bar (strict exit 102.01 > 101 + 1).
    assert len(closed) == 3
    np.testing.assert_array_equal(np.asarray(closed.volume), [0.0, 0.0, 0.0])
    np.testing.assert_array_equal(closed.available_at,
                                  [at('09:57'), at('09:57'), at('09:59')])
    assert closed.time[2] == at('09:56')
    assert float(closed.close[2]) == 102.0
    assert float(closed.high[2]) == 102.0
    assert float(closed.low[2]) == 101.0
    with_current = series_true.OHLCV()
    assert len(with_current) == 4
    # The old bar appears exactly once among the completed rows after the exit.
    closes = [float(value) for value in np.asarray(with_current.close)[:3]]
    assert closes == [100.9, 101.3, 102.0]
    # The trailing current row is the fresh bar opened at 102.01.
    assert float(with_current.open[3]) == 102.01
    assert with_current.time[3] == at('09:58')
    assert with_current.available_at[3] == at('09:59')
    # Repeated reads keep the published bar single and values stable.
    again = series_true.OHLCV()
    assert len(again) == 4
    np.testing.assert_array_equal(again.available_at, with_current.available_at)


def test_current_time_kept_and_availability_follows_closes(clock, local_source, pools):
    # The current bar opened inside the 09:56 candle keeps time=09:56 while the
    # 09:57 candle only refreshes close/available_at.
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    series = make_pool(pools, True)
    clock.set(f'{DAY}T09:58:00')
    bars = series.OHLCV()
    assert len(bars) == 3  # two completed plus the carried current bar
    assert bars.time[2] == at('09:56')
    assert bars.available_at[2] == at('09:58')
    assert float(bars.open[2]) == 101.0
    clock.set(f'{DAY}T09:59:30')
    bars_after = series.OHLCV()
    # After the exit the old current became completed once; the new current is
    # the 102.01 bar.
    assert len(bars_after) == 4
    assert float(bars_after.close[2]) == 102.0
    assert bars_after.time[2] == at('09:56')
    assert bars_after.available_at[2] == at('09:59')


def test_false_and_true_agree_after_history_end(clock, local_source, pools):
    # With the clock past the last source candle, both modes show the same
    # completed sequence; True appends the still-open last bar exactly once.
    local_source([{(SYMBOL, '1m'): live_rows_data()}])
    clock.set(f'{DAY}T10:30:00')
    closed = make_pool(pools, False).OHLCV()
    with_current = make_pool(pools, True).OHLCV()
    assert len(with_current) == len(closed) + 1
    assert_series(closed, [
        (at('09:55'), 100.2, 100.9, 99.9, 100.9, 0.0, at('09:57')),
        (at('09:56'), 102.3, 102.3, 101.3, 101.3, 0.0, at('09:57')),
        (at('09:56'), 101.0, 102.0, 101.0, 102.0, 0.0, at('09:59')),
    ])
    assert len(with_current) == 4
    assert float(with_current.open[3]) == 102.01
    assert with_current.available_at[3] == at('09:59')
