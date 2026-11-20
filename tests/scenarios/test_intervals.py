import numpy as np
import pytest

from live_trading_indicators.exceptions import LTIExceptionOutOfThePeriod
from live_trading_indicators.timeframe import Timeframe
from assertions import assert_rows, assert_values
from data import BOUND_SYMBOLS, SHORT_TIMEFRAMES, SYMBOLS, TIMEFRAMES, raw_rows


@pytest.mark.parametrize("mode", ["fixed", "flex"])
def test_archived_input_cold_warm_restart(clock, local_source, pools, ohlcv_set, mode):
    symbol, timeframe, start, arrays, _ = ohlcv_set
    rows = list(zip(*arrays))
    source = local_source([{(symbol, str(timeframe)): rows}])
    begin, end = arrays[0][0], arrays[0][-1]
    pool = pools(begin, end) if mode == "fixed" else pools()

    def read(pool):
        return pool.OHLCV(symbol, timeframe) if mode == "fixed" else pool.OHLCV(symbol, timeframe, begin, end)

    assert_rows(read(pool), rows)
    count = len(source.requests)
    loads = pool.source_data.count_file_load
    assert loads == 0
    assert count == 1
    assert source.requests[0].start == begin.astype("datetime64[D]")
    assert source.requests[0].end == (end.astype("datetime64[D]") + np.timedelta64(1, "D")
                                      - np.timedelta64(1, "ms"))
    assert_rows(read(pool), rows)
    assert len(source.requests) == count
    assert pool.source_data.count_file_load == loads
    restarted = pools(begin, end) if mode == "fixed" else pools()
    assert_rows(read(restarted), rows)
    assert len(source.requests) == count
    assert restarted.source_data.count_file_load == len(set(arrays[0].astype("datetime64[D]")))


@pytest.mark.parametrize("mode", ["fixed", "flex"])
def test_archived_slices_and_expansion(clock, local_source, pools, ohlcv_set, mode):
    symbol, timeframe, _, arrays, _ = ohlcv_set
    rows = list(zip(*arrays))
    source = local_source([{(symbol, str(timeframe)): rows}])
    begin, end = arrays[0][0], arrays[0][-1]
    pool = pools(begin - np.timedelta64(30, "ms"), begin + np.timedelta64(50, "h")) if mode == "fixed" else pools()
    if mode == "flex":
        point = begin + np.timedelta64(1, "h")
        single = pool.OHLCV(symbol, timeframe, point, point)
        assert_rows(single, [row for row in rows if row[0] == timeframe.begin_of_tf(point)])
    assert_rows(pool.OHLCV(symbol, timeframe, begin, end), rows)
    requests = list(source.requests)
    loads = pool.source_data.count_file_load
    assert_rows(pool.OHLCV(symbol, timeframe, begin + timeframe.timedelta64(),
                          begin + timeframe.timedelta64() * 2), rows[1:3])
    assert source.requests == requests
    assert pool.source_data.count_file_load == loads
    assert_rows(pool.OHLCV(symbol, timeframe, begin + timeframe.timedelta64() + np.timedelta64(1, "ms"), end), rows[1:])
    assert source.requests == requests
    assert pool.source_data.count_file_load == loads


@pytest.mark.parametrize("symbol", SYMBOLS)
def test_fixed_many_symbols(clock, local_source, pools, symbol):
    rows = raw_rows("2022-07-01", "2022-07-06", np.timedelta64(1, "m"))
    source = local_source([{(symbol, "1m"): rows}])
    assert_rows(pools(20220701, 20220705).OHLCV(symbol, "1m"), rows)
    assert source.requests and all(r.symbol == symbol and r.timeframe == "1m" for r in source.requests)


# clear_data is shared; config_mode changes only DEBUG versus INFO logging.
BOUND_CASES = [
    pytest.param(symbol, timeframe, config_mode, id=f"{config_mode}-{timeframe}-{symbol}")
    for config_mode in ["clear", "default"]
    for timeframe in TIMEFRAMES
    for symbol in BOUND_SYMBOLS
    if config_mode == "default" or timeframe == "1h"
]


@pytest.mark.parametrize("symbol,timeframe,config_mode", BOUND_CASES)
def test_fixed_bounds(clock, local_source, pools, symbol, timeframe, config_mode):
    tf = Timeframe.cast(timeframe)
    rows = raw_rows("2022-09-01", "2022-09-06", tf.timedelta64())
    source = local_source([{(symbol, timeframe): rows}])
    pool = pools(20220901, 20220905, log_level="DEBUG" if config_mode == "clear" else "INFO")
    full = pool.OHLCV(symbol, timeframe)
    assert_rows(full, rows)
    count = len(source.requests)
    loads = pool.source_data.count_file_load
    selected = pool.SMA(symbol, timeframe, 20220902, 20220903, period=2)
    # Full pool history supplies warmup, including the bar preceding the selected date.
    expected = [(rows[i - 1][4] + rows[i][4]) / 2 for i in range(1, len(rows))
                if np.datetime64("2022-09-02") <= rows[i][0] < np.datetime64("2022-09-04")]
    times = [row[0] for row in rows if np.datetime64("2022-09-02") <= row[0] < np.datetime64("2022-09-04")]
    assert_values(selected, times, sma=expected)
    assert len(source.requests) == count
    assert pool.source_data.count_file_load == loads
    with pytest.raises(LTIExceptionOutOfThePeriod):
        pool.SMA(symbol, timeframe, 20220902, 20221006, period=1)
    assert pool.source_data.count_file_load == loads
    assert len(source.requests) == count


@pytest.mark.parametrize("symbol", BOUND_SYMBOLS)
@pytest.mark.parametrize("timeframe", SHORT_TIMEFRAMES)
@pytest.mark.parametrize("offset", [np.timedelta64(0, "ms"), np.timedelta64(3600050, "ms")])
def test_flex_extension_restart(clock, local_source, pools, symbol, timeframe, offset):
    tf = Timeframe.cast(timeframe)
    rows = raw_rows("2022-07-01", "2022-07-05", tf.timedelta64())
    source = local_source([{(symbol, timeframe): rows}])
    date_only = offset == np.timedelta64(0, "ms")
    begin = np.datetime64("2022-07-01", "D") if date_only else np.datetime64("2022-07-01", "ms") + offset
    pool = pools()
    one = pool.OHLCV(symbol, timeframe, begin, begin)
    assert_rows(one, [row for row in rows if begin <= row[0] < begin + np.timedelta64(1, "D")]
                if date_only else [row for row in rows if row[0] == tf.begin_of_tf(begin)])
    previous = None
    for days in (1, 2, 3):
        stop = tf.begin_of_tf(begin + np.timedelta64(days, "D"))
        end = begin + np.timedelta64(days - 1, "D") if date_only else stop - np.timedelta64(1, "ms")
        expected = [row for row in rows if tf.begin_of_tf(begin) <= row[0] < stop]
        actual = pool.OHLCV(symbol, timeframe, begin, end)
        assert_rows(actual, expected)
        assert len(actual) == days * int(np.timedelta64(1, "D") / tf.timedelta64())
        assert actual.time[0] == tf.begin_of_tf(begin)
        assert actual.time[-1] == actual.end_bar_time == stop - tf.timedelta64()
        if date_only:
            assert begin.dtype == end.dtype == np.dtype("datetime64[D]")
        if previous is not None:
            assert_rows(actual[:len(previous)], previous)
        previous = expected
        requests = list(source.requests)
        loads = pool.source_data.count_file_load
        assert_rows(pool.OHLCV(symbol, timeframe, begin, end), expected)
        assert pool.source_data.count_file_load == loads
        assert source.requests == requests
        restarted = pools()
        assert_rows(restarted.OHLCV(symbol, timeframe, begin, end), expected)
        assert source.requests == requests
    assert all(r.symbol == symbol and r.timeframe == timeframe for r in source.requests)


@pytest.mark.parametrize("symbol", BOUND_SYMBOLS)
def test_flex_sma_range(clock, local_source, pools, symbol):
    rows = raw_rows("2022-09-05", "2022-09-16", np.timedelta64(1, "h"))
    local_source([{(symbol, "1h"): rows}])
    actual = pools().SMA(symbol, "1h", 20220905, 20220915, period=15)
    expected = [np.nan] * 14 + [sum(row[4] for row in rows[i - 14:i + 1]) / 15
                              for i in range(14, len(rows))]
    assert_values(actual, [row[0] for row in rows], atol=1e-12, sma=expected)


@pytest.mark.parametrize("symbol", BOUND_SYMBOLS)
@pytest.mark.parametrize("timeframe", ["1m", "1h"])
@pytest.mark.parametrize("mode", ["fixed", "flex"])
def test_manual_50h_bounds_and_intraday_grow(clock, local_source, pools, symbol, timeframe, mode):
    tf = Timeframe.cast(timeframe)
    begin = np.datetime64("2022-07-01", "ms")
    rows = raw_rows(begin, "2022-07-05", tf.timedelta64())
    source = local_source([{(symbol, timeframe): rows}])
    end = begin + np.timedelta64(50, "h")
    pool = pools(begin, end) if mode == "fixed" else pools()
    loads = pool.source_data.count_file_load
    initial = pool.OHLCV(symbol, timeframe) if mode == "fixed" else pool.OHLCV(symbol, timeframe, begin, end)
    assert_rows(initial, [row for row in rows if begin <= row[0] <= end])
    assert initial.time[-1] == initial.end_bar_time == tf.begin_of_tf(end)
    assert pool.source_data.count_file_load == loads
    assert len(source.requests) == pool.source_data.count_datasource_get == 1
    requests = list(source.requests)
    first = begin + tf.timedelta64() + np.timedelta64(1, "ms")
    ends = [end - np.timedelta64(1, "ms")]
    if mode == "flex":
        ends.append(end + tf.timedelta64())
    for last in ends:
        actual = pool.OHLCV(symbol, timeframe, first, last)
        assert_rows(actual, [row for row in rows if tf.begin_of_tf(first) <= row[0] <= tf.begin_of_tf(last)])
        assert actual.time[0] == tf.begin_of_tf(first)
        assert actual.time[-1] == actual.end_bar_time == tf.begin_of_tf(last)
        assert pool.source_data.count_file_load == loads
        assert pool.source_data.count_datasource_get == 1
        assert source.requests == requests
