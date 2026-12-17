import numpy as np
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from .wire import candle


@pytest.mark.parametrize('timeframe,constructor,observed,rows,closed,opened', [
    ('1w', '2024-02-07', '2024-02-14T12:00',
     ['2024-02-07', '2024-02-11', '2024-02-14', '2024-02-15'],
     ['2024-02-05'], ['2024-02-05', '2024-02-12']),
    ('1M', '2024-01-18', '2024-02-19T12:00',
     ['2024-01-18', '2024-01-31', '2024-02-19', '2024-02-20'],
     ['2024-01-01'], ['2024-01-01', '2024-02-01']),
])
@pytest.mark.parametrize('include', [False, True])
def test_live_synthetic_matches_real_daily_aggregation(
    binance_wire, utc_clock, timeframe, constructor, observed, rows, closed, opened, include,
):
    utc_clock.value = observed
    binance_wire.put('spot', 'BTCUSDT', '1d',
                     [candle(rows[0], 3), candle(rows[1], 5),
                      candle(rows[2], 0), candle(rows[3], 8000)])
    pool = lti.Indicators('binance', constructor, with_incomplete_bar=include,
                          restore_empty_bars=True)
    labels = opened if include else closed
    ohlcv = pool.OHLCV('btcusdt', timeframe)
    np.testing.assert_array_equal(ohlcv.time, np.array(labels, dtype='datetime64[ms]'))
    np.testing.assert_array_equal(ohlcv.volume, [8, 0] if include else [8])
    assert_bounds(pool.history_bounds('btcusdt', timeframe), 'known', labels[0], labels[-1])
    assert {q.timeframe for q in binance_wire.queries} == {'1d'}


@pytest.mark.parametrize('timeframe,first,last,begin,end', [
    ('1w', '2024-02-05', '2024-02-11', '2024-02-05', '2024-02-18'),
    ('1M', '2024-01-01', '2024-01-31', '2024-01-01', '2024-02-29'),
])
def test_filled_final_bucket_is_not_evidence(
    binance_wire, utc_clock, timeframe, first, last, begin, end,
):
    utc_clock.value = '2024-03-20T00:00'
    daily_rows = [candle(day, 0) for day in np.arange(
        np.datetime64(first, 'D'), np.datetime64(last, 'D') + np.timedelta64(1, 'D'))]
    binance_wire.put('spot', 'BTCUSDT', '1d', daily_rows)
    pool = lti.Indicators('binance', begin, end, restore_empty_bars=True)
    daily = pool.OHLCV('btcusdt', '1d')
    assert daily.time[-1] == np.datetime64(end, 'ms')
    assert daily.close[-1] == 102  # Public OHLCV restored the missing edge.
    assert_bounds(pool.history_bounds('btcusdt', timeframe), 'known', first, first)


def test_weekly_and_monthly_bounds_share_native_daily_proof(binance_wire, utc_clock):
    utc_clock.value = '2024-03-05T12:30'
    binance_wire.put('spot', 'BTCUSDT', '1d', [candle(day) for day in np.arange(
        np.datetime64('2024-01-01'), np.datetime64('2024-03-04'))])
    pool = lti.Indicators('binance')
    assert_bounds(pool.history_bounds('btcusdt', '1w'), 'known', '2024-01-01', '2024-02-26')
    # The next synthetic query may inspect its own edge periods, but the
    # native daily start must not be discovered again.
    before = len(binance_wire.queries)
    assert_bounds(pool.history_bounds('btcusdt', '1M'), 'known', '2024-01-01', '2024-02-01')
    fresh = binance_wire.queries[before:]
    assert fresh and all(query.timeframe == '1d' and query.start != 0 for query in fresh)
    with pool.source_data.sql_bars_cache.sl3base as db:
        stored = db.execute('SELECT timeframe, count(*) FROM history_start JOIN series USING (series_id) '
                               'GROUP BY timeframe')
        assert stored.fetchall() == [
            (86400000, 1)]
