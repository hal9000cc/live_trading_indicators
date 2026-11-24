"""TASK-053 source timeframe: implicit default 1m, explicit 5m candles.

Same underlying prices on different source timeframes must produce the
spec-agreed sequence; the source is asked only for the selected timeframe.
"""

import numpy as np

import _oracle
from series_helpers import assert_series

DAY = '2022-07-01'
SYMBOL = 'btcusdt'


def minute_rows():
    out = []
    t = np.datetime64(f'{DAY}T09:00', 'ms')
    prices = [(100.0, 101.6, 100.0, 101.0, 2.0),
              (101.0, 103.4, 99.5, 102.0, 2.0),
              (102.0, 102.0, 99.0, 99.4, 2.0),
              (99.4, 102.6, 99.4, 102.2, 2.0),
              (102.2, 102.2, 100.9, 101.0, 2.0)]
    for i, (o, h, l, c, v) in enumerate(prices):
        out.append((t + i * np.timedelta64(1, 'm'), o, h, l, c, v))
    return out


def five_minute_rows():
    # The same five swings, each aggregated into one 5m candle.
    out = []
    t = np.datetime64(f'{DAY}T09:00', 'ms')
    prices = [(100.0, 101.6, 100.0, 101.0, 10.0),
              (101.0, 103.4, 99.5, 102.0, 10.0),
              (102.0, 102.0, 99.0, 99.4, 10.0),
              (99.4, 102.6, 99.4, 102.2, 10.0),
              (102.2, 102.2, 100.9, 101.0, 10.0)]
    for i, (o, h, l, c, v) in enumerate(prices):
        out.append((t + i * np.timedelta64(5, 'm'), o, h, l, c, v))
    return out


def oracle_rows(rows, range_size, step):
    return _oracle.closed_rows(_oracle.build_timed(rows, range_size, step))


def test_implicit_timeframe_equals_explicit_1m(clock, local_source, pools):
    rows = minute_rows()
    source = local_source([{(SYMBOL, '1m'): rows}])
    pool = pools('2022-07-01T09:00', '2022-07-01T09:06')
    implicit = pool.range_bars(SYMBOL, range_size=1.0).OHLCV()
    explicit = pool.range_bars(SYMBOL, range_size=1.0, timeframe_low='1m').OHLCV()
    expected = oracle_rows(rows, 1.0, np.timedelta64(1, 'm'))
    assert len(expected) > 1
    assert_series(implicit, expected)
    assert_series(explicit, expected)
    np.testing.assert_array_equal(implicit.time, explicit.time)
    np.testing.assert_array_equal(implicit.available_at, explicit.available_at)
    assert {request.timeframe for request in source.requests} == {'1m'}


def test_five_minute_source_uses_prepared_candles(clock, local_source, pools):
    rows = five_minute_rows()
    source = local_source([{(SYMBOL, '5m'): rows}])
    pool = pools('2022-07-01T09:00', '2022-07-01T09:26')
    bars = pool.range_bars(SYMBOL, range_size=1.0, timeframe_low='5m').OHLCV()
    expected = oracle_rows(rows, 1.0, np.timedelta64(5, 'm'))
    assert len(expected) > 1
    assert_series(bars, expected)
    # Availability stamps land on 5m candle closes, never inside a candle.
    for stamp in np.asarray(bars.available_at):
        assert (stamp.astype('datetime64[m]').astype(int) % 5) == 0
    assert {request.timeframe for request in source.requests} == {'5m'}


def test_five_minute_and_one_minute_differ_but_are_internally_consistent(
        clock, local_source, pools):
    # Same prices, different source timeframe granularity: results follow each
    # input exactly (no shared caching leak between the two series).
    minutes = minute_rows()
    fives = five_minute_rows()
    local_source([{(SYMBOL, '1m'): minutes, (SYMBOL, '5m'): fives}])
    pool = pools('2022-07-01T09:00', '2022-07-01T09:26')
    one = pool.range_bars(SYMBOL, range_size=1.0).OHLCV()
    five = pool.range_bars(SYMBOL, range_size=1.0, timeframe_low='5m').OHLCV()
    assert_series(one, oracle_rows(minutes, 1.0, np.timedelta64(1, 'm')))
    assert_series(five, oracle_rows(fives, 1.0, np.timedelta64(5, 'm')))
    # Different source granularity must change the time axis (no collapsed
    # timeframe parameter silently returning the same series twice).
    assert not np.array_equal(np.asarray(one.available_at), np.asarray(five.available_at))
    assert not np.array_equal(np.asarray(one.time), np.asarray(five.time))
