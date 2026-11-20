import numpy as np
import pytest

from live_trading_indicators.timeframe import Timeframe
from assertions import assert_rows
from data import ACTIVE_SYMBOLS, SYMBOLS, TIMEFRAMES, raw_rows


@pytest.mark.parametrize("symbol", SYMBOLS)
@pytest.mark.parametrize("timeframe", ["1m", "1h"])
@pytest.mark.parametrize("history_kind", [1, 2, "day"])
def test_live_confirmed_history(clock, local_source, pools, symbol, timeframe, history_kind):
    tf = Timeframe.cast(timeframe)
    begin = np.datetime64("2025-01-01T00:00:00", "ms")
    days = 1 if history_kind == "day" else 0
    clock.set(begin + np.timedelta64(days, "D") + tf.timedelta64() * 2 + np.timedelta64(5, "s"))
    rows = raw_rows(begin, tf.begin_of_tf(clock.now()) + tf.timedelta64(), tf.timedelta64())
    next_row = (rows[-1][0] + tf.timedelta64(), 120, 123, 119, 122, 50)
    source = local_source([{(symbol, timeframe): rows}, {(symbol, timeframe): rows + [next_row]}])
    start = (tf.begin_of_tf(clock.now()) - np.timedelta64(1, "D") if history_kind == "day"
             else rows[-1 - history_kind][0])
    pool = pools(start)
    first = pool.OHLCV(symbol, timeframe)
    expected = [row for row in rows[:-1] if row[0] >= start]
    expected_count = int(np.timedelta64(1, "D") / tf.timedelta64()) if history_kind == "day" else history_kind
    assert len(expected) == expected_count
    assert_rows(first, expected)
    count = len(source.requests)
    loads = pool.source_data.count_file_load
    fetches = pool.source_data.count_datasource_get
    bars = pool.source_data.count_datasource_bars_get
    assert_rows(pool.OHLCV(symbol, timeframe), expected)
    assert len(source.requests) == count + 1
    assert pool.source_data.count_file_load == loads
    assert pool.source_data.count_datasource_get == fetches + 1
    # Allow one confirmed overlap and the current source bar, even in closed-only mode.
    assert pool.source_data.count_datasource_bars_get - bars <= 2
    fetches = pool.source_data.count_datasource_get
    bars = pool.source_data.count_datasource_bars_get
    source.select(1)
    clock.advance(tf.timedelta64())
    assert_rows(pool.OHLCV(symbol, timeframe), expected + [rows[-1]])
    assert_rows(first, expected)
    assert pool.source_data.count_file_load == loads
    assert pool.source_data.count_datasource_get == fetches + 1
    assert len(source.requests) == count + 2
    # The previous budget plus one newly opened interval.
    assert pool.source_data.count_datasource_bars_get - bars <= 3


@pytest.mark.parametrize("symbol", ACTIVE_SYMBOLS)
@pytest.mark.parametrize("timeframe", ["1m", "1h"])
def test_incomplete_update_and_midnight(clock, local_source, pools, symbol, timeframe):
    tf = Timeframe.cast(timeframe)
    begin = np.datetime64("2025-01-01", "ms")
    rows = raw_rows(begin, "2025-01-02", tf.timedelta64())
    updated = rows[:-1] + [(rows[-1][0], rows[-1][1], 140, 90, 130, 100)]
    following = (np.datetime64("2025-01-02", "ms"), 130, 133, 125, 132, 5)
    source = local_source([{(symbol, timeframe): value} for value in (rows, updated, updated + [following])])
    clock.set("2025-01-01T23:59:00")
    pool = pools(begin, with_incomplete_bar=True)
    first = pool.OHLCV(symbol, timeframe)
    assert_rows(first, rows)
    loads = pool.source_data.count_file_load
    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    assert_rows(pool.OHLCV(symbol, timeframe), updated)
    assert pool.source_data.count_file_load == loads
    source.select(2)
    clock.set("2025-01-02T00:00:00")
    assert_rows(pool.OHLCV(symbol, timeframe), updated + [following])
    assert pool.source_data.count_file_load == loads
    assert_rows(first, rows)
    assert [r.state for r in source.requests] == [0, 1, 2]


@pytest.mark.parametrize("symbol", ["um/btcusdt", "um/ethusdt"])
@pytest.mark.parametrize("timeframe", TIMEFRAMES)
def test_incomplete_volume_all_timeframes(clock, local_source, pools, symbol, timeframe):
    tf = Timeframe.cast(timeframe)
    rows = raw_rows("2025-01-01", "2025-01-02", tf.timedelta64())
    updated = rows[:-1] + [(*rows[-1][:-1], rows[-1][-1] + 5)]
    source = local_source([{(symbol, timeframe): value} for value in (rows, updated)])
    clock.set("2025-01-01T23:59:00")
    pool = pools("2025-01-01", with_incomplete_bar=True)
    assert_rows(pool.OHLCV(symbol, timeframe), rows)
    loads = pool.source_data.count_file_load
    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    assert_rows(pool.OHLCV(symbol, timeframe), updated)
    assert pool.source_data.count_file_load == loads
