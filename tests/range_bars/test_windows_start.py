"""TASK-053 construction start and delivery windows.

The construction start is fixed once (constructor time_begin, offline table first
row, or flex start at series creation); query windows select completed bars by
available_at and never re-anchor the build. Order and left boundary of later
requests must not change published rows.
"""

import numpy as np

import _oracle
from series_helpers import assert_series

DAY = '2022-07-01'
M = np.timedelta64(1, 'm')
SYMBOL = 'btcusdt'


def at(hhmm):
    return np.datetime64(f'{DAY}T{hhmm}', 'ms')


def rows_from(prices, first='09:00'):
    first_ms = at(first)
    return [(first_ms + i * M, o, h, l, c, v) for i, (o, h, l, c, v) in enumerate(prices)]


# Deterministic swing: each candle moves ~3.0 with R=1.0 this yields several
# completed bars and multi-bar candles with shared availability stamps.
def swing_prices(n=12, base=100.0, amplitude=3.0):
    prices = []
    for i in range(n):
        low = base + (i % 3) * 0.5
        prices.append((low, low + amplitude, low, low + amplitude * 0.9, 4.0))
    return prices


def oracle_rows(rows, range_size):
    return _oracle.closed_rows(_oracle.build_timed(rows, range_size, M))


def test_time_begin_picks_first_candle_opening_at_or_after_boundary(clock, local_source, pools):
    # The source has a candle at 09:00 with off-scale prices; the constructor
    # boundary 09:00:30 must start the build at the 09:01 candle, not 09:00.
    rows = [(at('09:00'), 50.0, 50.0, 50.0, 50.0, 4.0)]
    rows += rows_from(swing_prices(), first='09:01')
    local_source([{(SYMBOL, '1m'): rows}])
    # Include the final source candle, opening at 09:12 and closing at 09:13.
    pool = pools('2022-07-01T09:00:30', '2022-07-01T09:13')
    bars = pool.range_bars(SYMBOL, range_size=1.0).OHLCV()
    expected = oracle_rows(rows[1:], 1.0)
    assert len(expected) > 0
    assert_series(bars, expected)
    # The 09:00 candle never participates: no price near 50 in any row.
    assert float(np.min(np.asarray(bars.high))) > 90.0
    assert np.asarray(bars.time)[0] >= at('09:01')


def test_flex_start_fixed_at_creation_and_query_order(clock, local_source, pools):
    # Flex: start given once at series creation; different windows in both
    # orders over two fresh pools produce identical rows on the intersection.
    rows = [(at('09:00'), 50.0, 50.0, 50.0, 50.0, 4.0)]
    rows += rows_from(swing_prices(), first='09:01')
    local_source([{(SYMBOL, '1m'): rows}])
    expected = oracle_rows(rows[1:], 1.0)
    expected_narrow = _oracle.filter_window(expected, time_begin=at('09:05'),
                                            time_end=at('09:08'))
    assert len(expected_narrow) > 0

    narrow_a = pools().range_bars(SYMBOL, range_size=1.0, start='2022-07-01T09:00:30') \
        .OHLCV(at('09:05'), at('09:08'))
    full_pool = pools().range_bars(SYMBOL, range_size=1.0, start='2022-07-01T09:00:30')
    full_a = full_pool.OHLCV(at('09:00'), at('09:30'))
    narrow_b = full_pool.OHLCV(at('09:05'), at('09:08'))

    assert_series(narrow_a, expected_narrow)
    assert_series(full_a, expected)
    assert_series(narrow_b, expected_narrow)
    # A fresh pool queried narrow-first and a pool queried full-first agree.
    np.testing.assert_array_equal(narrow_a.time, narrow_b.time)
    np.testing.assert_array_equal(narrow_a.available_at, narrow_b.available_at)


def test_left_boundary_never_reinitializes(clock, local_source, pools):
    # Requesting a later window first (cold) must still build the range from the
    # construction start: the row completed after 09:05 keeps earlier OHLCV
    # accumulation and identical values with the full-window view.
    rows = rows_from(swing_prices(), first='09:00')
    local_source([{(SYMBOL, '1m'): rows}])
    expected = oracle_rows(rows, 1.0)
    series = pools('2022-07-01T09:00', '2022-07-01T09:12') \
        .range_bars(SYMBOL, range_size=1.0)
    late_first = series.OHLCV(at('09:05'), at('09:12'))
    full = series.OHLCV(at('09:00'), at('09:12'))
    late_again = series.OHLCV(at('09:05'), at('09:12'))
    assert_series(full, expected)
    assert_series(late_first, _oracle.filter_window(expected, time_begin=at('09:05')))
    assert_series(late_again, _oracle.filter_window(expected, time_begin=at('09:05')))
    np.testing.assert_array_equal(late_first.available_at, late_again.available_at)


def test_day_and_hour_windows_agree(clock, local_source, pools):
    # The bar started in the 11:58 candle and confirmed at 12:03 must appear in
    # both the day query and the query from 12:00 with identical full OHLCV.
    prices = [(100.0, 100.0, 100.0, 100.0, 1.0),   # 11:55 opens bar A
              (100.0, 100.0, 100.0, 100.0, 1.0),   # 11:56
              (100.0, 100.0, 100.0, 100.0, 1.0),   # 11:57
              (100.0, 100.0, 99.0, 99.0, 1.0),     # 11:58 closes A, opens B
              (99.0, 99.0, 99.0, 99.0, 1.0),       # 11:59
              (99.0, 99.0, 99.0, 99.0, 1.0),       # 12:00
              (99.0, 99.0, 99.0, 99.0, 1.0),       # 12:01
              (99.51, 99.51, 99.51, 99.51, 1.0),   # 12:02 closes B at 12:03
              (99.51, 99.51, 99.51, 99.51, 1.0)]   # 12:03
    rows = rows_from(prices, first='11:55')
    local_source([{(SYMBOL, '1m'): rows}])
    series = pools('2022-07-01', '2022-07-02').range_bars(SYMBOL, range_size=0.5)
    day = series.OHLCV(np.datetime64(f'{DAY}', 'ms'), at('23:59'))
    hour = series.OHLCV(at('12:00'), at('13:00'))
    expected = oracle_rows(rows, 0.5)
    assert_series(day, expected)
    bar_b = expected[-1]
    assert bar_b[0] == at('11:58') and bar_b[6] == at('12:03')
    assert_series(hour, [bar_b])
    # Every closed row on the intersection matches in formation order.
    day_rows = [(r[0], r[6]) for r in expected if at('12:00') <= r[6] <= at('13:00')]
    np.testing.assert_array_equal(np.asarray(hour.available_at),
                                  np.asarray([r[1] for r in day_rows]))


def test_prefix_stability(clock, local_source, pools):
    # A prefix window is exactly the prefix of the full published rows.
    rows = rows_from(swing_prices(), first='09:00')
    local_source([{(SYMBOL, '1m'): rows}])
    series = pools('2022-07-01T09:00', '2022-07-01T09:12') \
        .range_bars(SYMBOL, range_size=1.0)
    full = series.OHLCV(at('09:00'), at('09:12'))
    prefix = series.OHLCV(at('09:00'), at('09:06'))
    expected = oracle_rows(rows, 1.0)
    n_prefix = len([row for row in expected if row[6] <= at('09:06')])
    assert 0 < n_prefix < len(expected)
    assert len(prefix) == n_prefix
    np.testing.assert_array_equal(prefix.time, np.asarray(full.time)[:n_prefix])
    np.testing.assert_array_equal(prefix.available_at,
                                  np.asarray(full.available_at)[:n_prefix])
    np.testing.assert_allclose(np.asarray(prefix.close),
                               np.asarray(full.close)[:n_prefix], rtol=0, atol=1e-12)


def test_offline_table_matches_exchange_modes(clock, local_source, pools, offline_pools):
    # An offline table starting with the 09:01 candle produces the same series
    # as the exchange modes anchored at 09:00:30 (first open >= boundary).
    exchange_rows = [(at('09:00'), 50.0, 50.0, 50.0, 50.0, 4.0)]
    exchange_rows += rows_from(swing_prices(), first='09:01')
    local_source([{(SYMBOL, '1m'): exchange_rows}])
    # The last offline input candle closes at 09:13; compare the same closed history.
    exchange_bars = pools('2022-07-01T09:00:30', '2022-07-01T09:13') \
        .range_bars(SYMBOL, range_size=1.0).OHLCV()
    flex_bars = pools().range_bars(SYMBOL, range_size=1.0, start='2022-07-01T09:00:30') \
        .OHLCV(at('09:00'), at('09:30'))
    offline_bars = offline_pools(exchange_rows[1:]).range_bars(SYMBOL, range_size=1.0).OHLCV()
    expected = oracle_rows(exchange_rows[1:], 1.0)
    assert_series(exchange_bars, expected)
    assert_series(flex_bars, expected)
    assert_series(offline_bars, expected)
