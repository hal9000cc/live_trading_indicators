"""Historical Range Bars use closed candles both for rows and indicator dependencies."""

import numpy as np
import pytest

from series_helpers import assert_axis, assert_series


START = np.datetime64('2022-07-01T00:00', 'ms')
MINUTE = np.timedelta64(1, 'm')
SYMBOL = 'pair'
WIDTH = 2.0
PREFIX = 40


def flat_tape(count, step=MINUTE, future='up'):
    prices = [100.0 + 3 * i for i in range(count)]
    if future == 'down':
        prices[PREFIX:] = [prices[PREFIX - 1] - 3 * i for i in range(1, count - PREFIX + 1)]
    return [(START + i * step, price, price, price, price, 8.0)
            for i, price in enumerate(prices)]


def completed_flat_rows(tape, step, end):
    """Each flat candle creates one gap of 3, completing the preceding bar."""
    expected = []
    for previous, current in zip(tape, tape[1:]):
        closed_at = current[0] + step
        if closed_at > end:
            break
        price, next_price = previous[1], current[1]
        close = price + WIDTH if next_price > price else price - WIDTH
        expected.append((previous[0], price, max(price, close), min(price, close),
                         close, previous[5], closed_at))
    return expected


def assert_closed_rows(bars, expected):
    assert_axis(bars)
    assert set(bars.data_keys()) == {'time', 'available_at', 'open', 'high', 'low', 'close', 'volume'}
    assert_series(bars, expected, atol=0)


@pytest.mark.parametrize('timeframe,minutes', [('1m', 1), ('5m', 5)], ids=['1m', '5m'])
@pytest.mark.parametrize('seconds', [-30, 0, 30], ids=['before', 'exact', 'after'])
def test_fixed_end_includes_only_closed_source_candles(timeframe, minutes, seconds,
                                                       clock, local_source, pools):
    step = minutes * MINUTE
    tape = flat_tape(70, step)
    end = START + PREFIX * step + np.timedelta64(seconds, 's')
    source = local_source([{(SYMBOL, timeframe): tape}])
    pool = pools(str(START), str(end), restore_empty_bars=False)
    series = pool.range_bars(SYMBOL, range_size=WIDTH, timeframe_low=timeframe)

    implicit = series.OHLCV()
    explicit = series.OHLCV(None, end)
    expected = completed_flat_rows(tape, step, end)
    assert len(expected) == (38 if seconds < 0 else 39)
    assert source.requests
    assert_closed_rows(explicit, expected)
    assert implicit.available_at[-1] <= end, (
        f'implicit history ends at {implicit.available_at[-1]} after fixed end {end}')
    assert_closed_rows(implicit, expected)


@pytest.mark.parametrize('timeframe,minutes', [('1m', 1), ('5m', 5)], ids=['1m', '5m'])
def test_full_offline_table_uses_last_closed_candle(timeframe, minutes, offline_pools):
    step = minutes * MINUTE
    tape = flat_tape(PREFIX, step)
    series = offline_pools(tape).range_bars(SYMBOL, range_size=WIDTH, timeframe_low=timeframe)
    end = tape[-1][0] + step
    expected = completed_flat_rows(tape, step, end)
    assert len(expected) == PREFIX - 1
    assert_closed_rows(series.OHLCV(), expected)
    assert_closed_rows(series.OHLCV(None, end), expected)


ICHIMOKU = dict(period_short=3, period_mid=5, period_long=8, offset_senkou=2, offset_chikou=1)


def ichimoku_expected(rows):
    # Small periods leave a defined region for every field. Compute midpoints and
    # shifts on the independently derived rows, including the last Chikou NaN.
    def midpoint(end, period):
        if end < period - 1:
            return np.nan
        window = rows[end - period + 1:end + 1]
        return (max(row[2] for row in window) + min(row[3] for row in window)) / 2

    field_rows = [
        (midpoint(i, 3), midpoint(i, 5),
         (midpoint(i - 2, 3) + midpoint(i - 2, 5)) / 2,
         midpoint(i - 2, 8),
         rows[i + 1][4] if i + 1 < len(rows) else np.nan)
        for i in range(len(rows))
    ]
    return dict(zip(('tenkan', 'kijun', 'senkou_a', 'senkou_b', 'chikou'), zip(*field_rows)))


def assert_ichimoku(actual, expected_time, expected):
    assert set(actual.data_keys()) == {'time', *expected}
    assert actual.time.dtype == np.dtype('datetime64[ms]')
    np.testing.assert_array_equal(actual.time, expected_time)
    for field, values in expected.items():
        array = getattr(actual, field)
        assert array.dtype == np.dtype('float64')
        want = np.asarray(values)
        np.testing.assert_array_equal(np.isnan(array), np.isnan(want), err_msg=field)
        np.testing.assert_array_equal(array, want, err_msg=field)


@pytest.mark.parametrize('future', ['up', 'down'])
@pytest.mark.parametrize('order', [('short', 'long'), ('long', 'short')],
                         ids=['short-first', 'long-first'])
@pytest.mark.parametrize('warm', [False, True], ids=['initial', 'repeated'])
def test_ichimoku_historical_dependencies_use_the_requested_horizon(future, order, warm,
                                                                      offline_pools):
    tape = flat_tape(70, future=future)
    prefix = flat_tape(PREFIX)
    assert tape[:PREFIX] == prefix
    cut = prefix[-1][0] + MINUTE
    end = tape[-1][0] + MINUTE
    truncated = offline_pools(prefix).range_bars(SYMBOL, range_size=WIDTH)
    extended = offline_pools(tape).range_bars(SYMBOL, range_size=WIDTH)
    short_rows = completed_flat_rows(prefix, MINUTE, cut)
    long_rows = completed_flat_rows(tape, MINUTE, end)

    truncated_bars = truncated.OHLCV(None, cut)
    truncated_ichimoku = truncated.Ichimoku(None, cut, **ICHIMOKU)
    assert_closed_rows(truncated_bars, short_rows)
    assert_ichimoku(truncated_ichimoku, [row[0] for row in short_rows], ichimoku_expected(short_rows))

    bounds = {'short': cut, 'long': end}
    bars, outputs = {}, {}
    # Invoke Ichimoku before the public OHLCV call so the first dependency request
    # is cold. Repeated cases check the second pass after both horizons are cached.
    for _ in range(2 if warm else 1):
        for horizon in order:
            outputs[horizon] = extended.Ichimoku(None, bounds[horizon], **ICHIMOKU)
            bars[horizon] = extended.OHLCV(None, bounds[horizon])

    assert_closed_rows(bars['short'], short_rows)
    assert_closed_rows(bars['long'], long_rows)
    assert_ichimoku(outputs['long'], [row[0] for row in long_rows], ichimoku_expected(long_rows))
    # The same Chikou position is finite and direction-sensitive when the next
    # close is actually inside the horizon. With the short end it must be NaN.
    assert outputs['long'].chikou[len(short_rows) - 1] == (219.0 if future == 'up' else 215.0)
    assert_ichimoku(outputs['short'], truncated_bars.time, {
        field: getattr(truncated_ichimoku, field)
        for field in ('tenkan', 'kijun', 'senkou_a', 'senkou_b', 'chikou')
    })
