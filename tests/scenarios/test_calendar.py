import numpy as np
import pytest

from live_trading_indicators.exceptions import LTIExceptionTooLittleData
from live_trading_indicators.timeframe import Timeframe
from assertions import assert_rows
from data import daily_rows


@pytest.mark.parametrize("date,expected", [
    ("2025-02-08", "2025-02-03"), ("2025-02-07", "2025-02-03"),
    ("2025-02-06", "2025-02-03"), ("2025-02-05", "2025-02-03"),
    ("2025-02-04", "2025-02-03"), ("2025-02-03", "2025-02-03"), ("2025-02-02", "2025-01-27")])
def test_week_start(date, expected):
    assert Timeframe.t1w.begin_of_tf(np.datetime64(date)) == np.datetime64(expected)


@pytest.mark.parametrize("tf,date,expected", [
    ("1M", "2025-02-15", "2025-02-01"), ("1M", "2025-02-01", "2025-02-01"),
    ("3M", "2025-02-15", "2025-01-01"), ("3M", "2025-04-01", "2025-04-01"),
    ("1Y", "2025-08-15", "2025-01-01"), ("1Y", "2024-01-01", "2024-01-01")])
def test_calendar_start(tf, date, expected):
    assert Timeframe.cast(tf).begin_of_tf(np.datetime64(date)) == np.datetime64(expected)


@pytest.mark.parametrize("begin,end,weeks", [
    ("2025-02-02", "2025-02-08", []),
    ("2025-01-26", "2025-02-02", ["2025-01-27"]),
    ("2025-01-26", "2025-02-03", ["2025-01-27"]),
    ("2025-01-27", "2025-02-02", ["2025-01-27"]),
    ("2025-01-27", "2025-02-03", ["2025-01-27"]),
    ("2025-01-01", "2025-02-08", ["2025-01-06", "2025-01-13", "2025-01-20", "2025-01-27"]),
    ("2025-01-06", "2025-02-08", ["2025-01-06", "2025-01-13", "2025-01-20", "2025-01-27"]),
    ("2025-02-02", "2025-02-02", []),
    ("2025-01-26", "2025-02-02", ["2025-01-27"])])
def test_weekly_ranges(clock, local_source, pools, begin, end, weeks):
    clock.set("2025-02-09T12:00:00")
    rows = [(time, 10, 15, 8, 12, 3) for time in
            np.arange(np.datetime64("2025-01-01", "ms"), np.datetime64("2025-02-10", "ms"),
                      np.timedelta64(1, "D"))]
    source = local_source([ {("um/btcusdt", "1d"): rows} ])
    pool = pools(begin, end)
    if not weeks:
        with pytest.raises(LTIExceptionTooLittleData):
            pool.OHLCV("um/btcusdt", "1w")
    else:
        # Seven daily volumes of 3; constant prices make each weekly OHLC explicit.
        assert_rows(pool.OHLCV("um/btcusdt", "1w"), [(time, 10, 15, 8, 12, 21) for time in weeks])
    assert source.requests and all(r.timeframe == "1d" for r in source.requests)


def test_weekly_live_closes_on_same_pool(clock, local_source, pools):
    rows = [(time, 10, 15, 8, 12, 3) for time in
            np.arange(np.datetime64("2025-01-01", "ms"), np.datetime64("2025-02-10", "ms"),
                      np.timedelta64(1, "D"))]
    week = [row for row in rows if np.datetime64("2025-02-03", "ms") <= row[0]
            < np.datetime64("2025-02-10", "ms")]
    np.testing.assert_array_equal([row[0] for row in week],
                                  np.arange(np.datetime64("2025-02-03", "ms"),
                                            np.datetime64("2025-02-10", "ms"), np.timedelta64(1, "D")))
    assert [row[5] for row in week] == [3, 3, 3, 3, 3, 3, 3]
    assert sum(row[5] for row in week) == 21
    source = local_source([{("um/btcusdt", "1d"): rows}])
    clock.set("2025-02-09T12:00:00")
    pool = pools("2025-02-08", with_incomplete_bar=False, endpoints_required=False)

    sunday = pool.OHLCV("um/btcusdt", "1w")
    for field in ("time", "open", "high", "low", "close", "volume"):
        assert getattr(sunday, field).shape == (0,), field

    clock.set("2025-02-10T00:00:00")
    monday = pool.OHLCV("um/btcusdt", "1w")
    assert_rows(monday, [("2025-02-03T00:00:00", 10, 15, 8, 12, 21)])
    assert source.requests and all(r.timeframe == "1d" for r in source.requests)


@pytest.mark.parametrize("tf,begin,end,starts,volumes", [
    ("1M", "2024-01-01", "2024-03-31", ["2024-01-01", "2024-02-01", "2024-03-01"], [93, 87, 93]),
    ("3M", "2024-01-01", "2024-06-30", ["2024-01-01", "2024-04-01"], [273, 273]),
    ("1Y", "2024-01-01", "2025-12-31", ["2024-01-01", "2025-01-01"], [1098, 1095])])
def test_calendar_aggregation(clock, local_source, pools, tf, begin, end, starts, volumes):
    clock.set("2026-01-10")
    rows = []
    expected = []
    stops = starts[1:] + [np.datetime64(end) + np.timedelta64(1, "D")]
    for index, (start, stop, volume) in enumerate(zip(starts, stops, volumes)):
        times = np.arange(np.datetime64(start, "ms"), np.datetime64(stop, "ms"), np.timedelta64(1, "D"))
        shift = index * 100
        prices = [(10, 15, 8, 12)] * len(times)
        prices[0] = (11, 17, 9, 13)
        prices[1] = (12, 40, 7, 14)
        prices[2] = (12, 16, 2, 11)
        prices[-1] = (18, 23, 16, 19)
        rows.extend((time, *(price + shift for price in ohlc), 3) for time, ohlc in zip(times, prices))
        # First open=11, interior high=40/low=2 on different days, last close=19.
        # Counts/volumes above are declared independently, including leap February.
        expected.append((start, 11 + shift, 40 + shift, 2 + shift, 19 + shift, volume))
    source = local_source([{("test", "1d"): rows}])
    pool = pools(begin, end)
    assert_rows(pool.OHLCV("test", tf), expected)
    assert_rows(pool.OHLCV("test", "1d"), rows)
    assert source.requests and all(r.timeframe == "1d" for r in source.requests)


@pytest.mark.parametrize("tf,pool_end,begin,end,times", [
    ("1M", "2024-05-31", "2024-02-10", "2024-03-20", ["2024-02-01", "2024-03-01"]),
    ("3M", "2024-12-31", "2024-05-10", "2024-11-20", ["2024-04-01", "2024-07-01", "2024-10-01"]),
    ("1Y", "2025-12-31", "2025-03-10", "2025-11-20", ["2025-01-01"])])
def test_calendar_slices(clock, local_source, pools, tf, pool_end, begin, end, times):
    clock.set("2026-01-10")
    rows = daily_rows("2024-01-01", np.datetime64(pool_end) + np.timedelta64(1, "D"))
    local_source([{("test", "1d"): rows}])
    actual = pools("2024-01-01", pool_end).OHLCV("test", tf, begin, end)
    np.testing.assert_array_equal(actual.time, np.array(times, dtype="datetime64[ms]"))


@pytest.mark.parametrize("tf,begin,end", [
    ("1M", "2024-02-10", "2024-02-20"), ("1M", "2024-02-01", "2024-02-28"),
    ("1M", "2024-02-02", "2024-02-29"), ("3M", "2024-01-01", "2024-03-30"),
    ("1Y", "2024-01-01", "2024-12-30")])
def test_calendar_partial_rejected(clock, local_source, pools, tf, begin, end):
    local_source([{("test", "1d"): daily_rows(begin, np.datetime64(end) + np.timedelta64(1, "D"))}])
    with pytest.raises(LTIExceptionTooLittleData):
        pools(begin, end).OHLCV("test", tf)


def test_manual_week_ohlcv_with_trailing_partial(clock, local_source, pools):
    clock.set("2025-01-20")
    rows = [(np.datetime64("2025-01-06") + np.timedelta64(i, "D"),
             10 + i, 12 + i, 9 + i, 11 + i, i + 1) for i in range(8)]
    source = local_source([{("test", "1d"): rows}])
    # Jan 6..12: O=10 H=18 L=9 C=17 V=1+2+3+4+5+6+7=28; Jan 13 is partial next week.
    assert_rows(pools("2025-01-06", "2025-01-13").OHLCV("test", "1w"),
                [("2025-01-06", 10, 18, 9, 17, 28)])
    assert all(r.timeframe == "1d" for r in source.requests)
