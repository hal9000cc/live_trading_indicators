"""TASK-053 contract rules on price transitions, candle traversal, and volume.

Exact expectations come from the approved spec's hand examples and from the pure
Python oracle (_oracle.py). Tests use offline frames or the public LocalSource
path, with the default timeframe 1m.
"""

import numpy as np
import pytest

import _oracle
from series_helpers import assert_series


DAY = '2022-07-01'
SYMBOL = 'btcusdt'


def flat(price, volume=0.0):
    return (price, price, price, price, volume)


def rows(times_prices, first_open=None, timeframe='1m'):
    """(time_offset_minutes, o, h, l, c, v) rows into datetime64 ms rows."""
    step = np.timedelta64(1 if timeframe == '1m' else 5, 'm')
    first = np.datetime64(first_open or f'{DAY}T09:00', 'ms')
    return [(first + int(offset) * step, o, h, l, c, v) for offset, o, h, l, c, v in times_prices]


def oracle_rows(offline_rows, range_size):
    step = np.timedelta64(1, 'm')
    oracle = _oracle.build_timed(offline_rows, range_size, step)
    return _oracle.closed_rows(oracle)


def test_touch_keeps_current_and_strict_exit_closes_once(offline_pools):
    # Spec example: range_size=2.5, low bound 100.00: touching 102.50 keeps the
    # current bar; 102.51 closes it at 102.50 and opens the next at 102.51.
    touching = rows([(0, *flat(100.0, 0.0)), (1, *flat(102.50, 0.0))])
    pool = offline_pools(touching)
    series = pool.range_bars(SYMBOL, range_size=2.5)
    # The touched bar is still current: nothing completed, nothing delivered.
    assert_series(series.OHLCV(), [])

    exit_rows = touching + rows([(2, *flat(102.51, 0.0))])
    pool2 = offline_pools(exit_rows)
    series2 = pool2.range_bars(SYMBOL, range_size=2.5)
    bars = series2.OHLCV()
    first_open = np.datetime64(f'{DAY}T09:00', 'ms')
    assert_series(bars, [
        # open 100, touched 102.50 (width exactly R), closed by 102.51: the bar
        # occupies [100, 102.5] and closes on the boundary 102.50.
        (first_open, 100.0, 102.50, 100.0, 102.50, 0.0, np.datetime64(f'{DAY}T09:03', 'ms')),
    ])
    # 102.51 opened the next bar but did not complete it: exactly one row.
    assert len(bars) == 1


def test_flat_touch_inside_wide_candle_keeps_bar(offline_pools):
    # Width exactly R reached inside a candle, then the candle stays on the
    # boundary: the bar must remain current (strict exit required).
    data = rows([(0, *flat(100.0, 0.0)), (1, 100.0, 102.5, 100.0, 102.5, 0.0)])
    pool = offline_pools(data)
    series = pool.range_bars(SYMBOL, range_size=2.5)
    assert_series(series.OHLCV(), [])


def test_extremum_traversal_three_opens(clock, local_source, pools, tmp_path):
    # Spec example: low=98, high=106, close=104 and three opens.
    # open=100 -> 100,98,106,104; open=105 -> 105,106,98,104; equidistant
    # open=102 -> 102,98,106,104 (tie goes to low).
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    close_time = np.datetime64(f'{DAY}T09:01', 'ms')
    cases = {
        # path 100 -> 98 (width exactly 2, current) -> 106 closes the bar over
        # [98,100] at 100 -> 104 stays in the new bar. One closed row.
        100.0: [(first, 100.0, 100.0, 98.0, 100.0, 0.0, close_time)],
        # path 105 -> 106 -> 98 closes [104,106] at 104 -> 104 > 98+2 closes
        # [98,100] at 100 -> new current bar at 104. Two closed rows.
        105.0: [(first, 105.0, 106.0, 104.0, 104.0, 0.0, close_time),
                (first, 98.0, 100.0, 98.0, 100.0, 0.0, close_time)],
        # tie open=102 -> low first: 102 -> 98 closes [100,102] at 100, then 106
        # closes [98,100] at 100, then 104 is inside the new bar. High-first
        # traversal would close [104,106] first instead.
        102.0: [(first, 102.0, 102.0, 100.0, 100.0, 0.0, close_time),
                (first, 98.0, 100.0, 98.0, 100.0, 0.0, close_time)],
    }
    source = local_source([{(SYMBOL, '1m'): rows([(0, price, 106.0, 98.0, 104.0, 0.0)])}
                           for price in cases])
    clock.set(close_time)
    for index, (open_price, expected) in enumerate(cases.items()):
        data = rows([(0, open_price, 106.0, 98.0, 104.0, 0.0)])
        source.select(index)
        # A new database per case prevents reuse of the previous candle.
        database = tmp_path / f'traversal-{index}.sqlite'
        pool = pools(first, quotation_database=str(database), restore_empty_bars=False)
        series = pool.range_bars(SYMBOL, range_size=2.0)
        bars = series.OHLCV()
        assert_series(bars, expected)
        # The oracle derived from the spec rules agrees with these hand rows.
        assert_series(bars, oracle_rows(data, 2.0))


def test_flat_next_candle_up_down_and_touch(offline_pools):
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    closed_up = [(first, 100.0, 102.0, 100.0, 102.0, 0.0, np.datetime64(f'{DAY}T09:03', 'ms'))]
    closed_down = [(first, 100.0, 101.0, 99.0, 99.0, 0.0, np.datetime64(f'{DAY}T09:03', 'ms'))]

    def base():
        return rows([(0, *flat(100.0, 0.0)), (1, *flat(101.0, 0.0))])

    # Flat next candle at 105: exactly one bar [100,102] closed at 102 and a new
    # bar opened at 105; no intermediate filled levels (no while-fill).
    data = base() + rows([(2, *flat(105.0, 0.0))])
    pool = offline_pools(data)
    bars = pool.range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, closed_up)

    # Flat next candle at 96: exactly one bar [99,101] closed at 99.
    data = base() + rows([(2, *flat(96.0, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, closed_down)

    # Flat 100 or 101 (touching the bounds) keep the current bar: nothing closes.
    for touch in (100.0, 101.0):
        data = base() + rows([(2, *flat(touch, 0.0)), (3, *flat(touch, 0.0))])
        bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
        assert_series(bars, [])


def test_jump_with_incomplete_width(offline_pools):
    # Current range [100,101], R=2: a jump to 107 closes exactly [100,102] and
    # opens 107 (never [102,104]... while-fill); to 95 closes [99,101], opens 95.
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    t0903 = np.datetime64(f'{DAY}T09:03', 'ms')
    base = rows([(0, *flat(100.0, 0.0)), (1, *flat(101.0, 0.0))])

    # Jump inside the next candle: open 101, high 107, low 101, close 107.
    data = base + rows([(2, 101.0, 107.0, 101.0, 107.0, 0.0)])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [(first, 100.0, 102.0, 100.0, 102.0, 0.0, t0903)])
    assert_series(bars, oracle_rows(data, 2.0))

    # Jump down inside the next candle: open 101, high 101, low 95, close 95.
    data = base + rows([(2, 101.0, 101.0, 95.0, 95.0, 0.0)])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [(first, 100.0, 101.0, 99.0, 99.0, 0.0, t0903)])

    # At the open of the next candle (flat 107 / flat 95): the same one bar.
    data = base + rows([(2, *flat(107.0, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [(first, 100.0, 102.0, 100.0, 102.0, 0.0, t0903)])
    data = base + rows([(2, *flat(95.0, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [(first, 100.0, 101.0, 99.0, 99.0, 0.0, t0903)])

    # Exact touches 102 or 99 reach width 2 but keep the bar current: nothing
    # closes, also when the touch happens inside a candle and on the next open.
    for touch, candle in ((102.0, (101.0, 102.0, 101.0, 102.0, 0.0)),
                          (99.0, (101.0, 101.0, 99.0, 99.0, 0.0))):
        data = base + rows([(2, *candle)])
        bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
        assert_series(bars, [])
    data = base + rows([(2, *flat(102.0, 0.0)), (3, *flat(102.0, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [])
    data = base + rows([(2, *flat(99.0, 0.0)), (3, *flat(99.0, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [])


def test_volume_quarters_of_closed_source_candle(clock, local_source, pools):
    # Spec example: width 2, volume 40, path 100 -> 99 -> 107 -> 101 from an
    # empty state gives 20 and 10 in the closed bars and 10 in the current one.
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    data = rows([(0, 100.0, 107.0, 99.0, 101.0, 40.0)])
    t0901 = np.datetime64(f'{DAY}T09:01', 'ms')
    local_source([{(SYMBOL, '1m'): data}])
    clock.set(t0901)
    pool = pools(first, with_incomplete_bar=True, restore_empty_bars=False)
    bars = pool.range_bars(SYMBOL, range_size=2.0).OHLCV()
    assert_series(bars, [
        (first, 100.0, 101.0, 99.0, 101.0, 20.0, t0901),
        (first, 107.0, 107.0, 105.0, 105.0, 10.0, t0901),
        (first, 101.0, 101.0, 101.0, 101.0, 10.0, t0901),
    ])
    assert float(np.sum(bars.volume)) == pytest.approx(40.0)


def test_four_equal_prices_all_volume_to_one_bar(clock, local_source, pools):
    # Four identical prices: the single bar receives all four quarters.
    clock.set('2022-07-01T09:04:00')
    symbol = 'btcusdt'
    rows_data = [(np.datetime64(f'{DAY}T09:{i:02d}', 'ms'), 100.0, 100.0, 100.0, 100.0, 16.0)
                 for i in range(3)]
    local_source([{(symbol, '1m'): rows_data}])
    pool = pools('2022-07-01T09:00', None, with_incomplete_bar=True)
    series = pool.range_bars(symbol, range_size=2.0)
    bars = series.OHLCV()
    assert len(bars) == 1, 'current bar expected and no completed bars'
    assert float(bars.volume[0]) == pytest.approx(48.0, abs=1e-9)
    assert float(bars.high[0] - bars.low[0]) == 0.0
    assert bars.available_at[0] == np.datetime64(f'{DAY}T09:03', 'ms')
    assert bars.time[0] == np.datetime64(f'{DAY}T09:00', 'ms')


def test_zero_volume_bars_still_form(offline_pools):
    data = rows([(0, *flat(100.0, 0.0)), (1, *flat(102.51, 0.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.5).OHLCV()
    assert len(bars) == 1
    assert float(bars.volume[0]) == 0.0
    assert float(np.max(np.abs(np.asarray(bars.volume)))) == 0.0


def test_volume_conservation_across_candle_carry(offline_pools, clock, local_source, pools):
    # One bar accumulating over several candles: shares are credited per point,
    # the carried current bar keeps them; closed + current keep the full volume
    # with float precision.
    data = rows([(0, *flat(100.0, 1.0)), (1, *flat(100.25, 1.0)), (2, *flat(100.5, 1.0)),
                 (3, *flat(100.75, 1.0)), (4, *flat(101.0, 1.0)), (5, *flat(101.51, 1.0))])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=1.5).OHLCV()
    # Completed: bar opened at 100.0 closed by 101.51 at 101.5; every closed
    # candle before that fed the same current bar (width stayed <= 1.5).
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    end = np.datetime64(f'{DAY}T09:06', 'ms')
    completed = [(first, 100.0, 101.5, 100.0, 101.5, 5.0, end)]
    local_source([{(SYMBOL, '1m'): data}])
    clock.set(end)
    live = pools(first, with_incomplete_bar=True, restore_empty_bars=False) \
        .range_bars(SYMBOL, range_size=1.5).OHLCV()
    assert_series(live, completed + [
        (data[-1][0], 101.51, 101.51, 101.51, 101.51, 1.0, end),
    ])
    assert float(np.sum(live.volume)) == pytest.approx(6.0, abs=1e-9)
    assert_series(bars, completed)


def test_strict_boundary_nextafter_float(offline_pools):
    # Exact 102.5 touches; the next representable double closes. Mutations that
    # make the comparison inclusive are caught here on real float data.
    first = np.datetime64(f'{DAY}T09:00', 'ms')
    beyond = np.nextafter(np.float64(102.5), np.float64(103.0))
    assert beyond > 102.5
    data = rows([(0, *flat(100.0, 0.0)), (1, *flat(102.5, 0.0)), (2, float(beyond), beyond,
                                               beyond, beyond, 0.0)])
    bars = offline_pools(data).range_bars(SYMBOL, range_size=2.5).OHLCV()
    assert len(bars) == 1
    assert float(bars.close[0]) == 102.5
    assert float(bars.high[0]) == 102.5
