"""Calendar and gap oracles use raw rows and hand-calculated OHLCV only."""

import numpy as np
import pytest

from live_trading_indicators.exceptions import (
    LTIExceptionBadTimeParameter,
    LTIExceptionBadTimeframeValue,
    LTIExceptionQuotationDataNotFound,
    LTIExceptionTimeBeginLaterTimeEnd,
    LTIExceptionTooLittleData,
    LTIExceptionTooManyEmptyBars,
)


def assert_bars(actual, expected):
    assert len(actual) == len(expected), "OHLCV row count"
    for column, field in enumerate(("time", "open", "high", "low", "close", "volume")):
        wanted = np.array([row[column] for row in expected],
                          dtype="datetime64[ms]" if column == 0 else "float64")
        np.testing.assert_array_equal(getattr(actual, field), wanted, err_msg=f"field={field}")


def daily_block(begin, count):
    """Raw daily inputs: interior extrema and a distinct last close/volume."""
    days = np.datetime64(begin, "D") + np.arange(count).astype("timedelta64[D]")
    rows = [(day, 10, 12, 9, 11, 2) for day in days]
    rows[1] = (days[1], 11, 18, 7, 14, 2)
    rows[-1] = (days[-1], 14, 16, 10, 15, 5)
    return rows


def test_day_boundary_is_inclusive_without_next_hour_leak(clock, local_source, pools):
    rows = [("2024-12-31T23", 10, 15, 8, 12, 2),
            ("2025-01-01T00", 12, 18, 11, 17, 5),
            ("2025-01-01T01", 17, 20, 16, 19, 7)]
    source = local_source([{("test", "1h"): rows}])
    pool = pools("2024-12-31T23:59:59.999", "2025-01-01T00:00:00")
    assert_bars(pool.OHLCV("test", "1h"), rows[:2])
    assert [(r.timeframe, r.start, r.end) for r in source.requests] == [
        ("1h", np.datetime64("2024-12-31T00", "ms"), np.datetime64("2025-01-01T23:59:59.999"))]


@pytest.mark.parametrize("with_incomplete", [False, True])
def test_last_partial_hour_follows_public_option(clock, local_source, pools, with_incomplete, request):
    history = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(i, "h"),
                10, 15, 8, 12, 2) for i in range(24)]
    partial = ("2025-01-02T00", 12, 18, 11, 17, 5)
    next_hour = ("2025-01-02T01", 17, 20, 16, 19, 7)
    source = local_source([{("test", "1h"): history + [partial, next_hour]},
                           {("test", "1h"): history + [next_hour]}])

    def assert_requests(expected):
        assert [(r.state, r.symbol, r.timeframe, r.start, r.end, r.response_rows)
                for r in source.requests] == [
            (state, "test", "1h", np.datetime64(start, "ms"), np.datetime64(end, "ms"), rows)
            for state, start, end, rows in expected
        ]

    clock.set("2025-01-02T00:20")
    pool = pools("2025-01-01T23:00", with_incomplete_bar=with_incomplete)
    closed = history[-1:]
    expected = closed + ([partial] if with_incomplete else [])
    initial = pool.OHLCV("test", "1h")
    assert_bars(initial, expected)
    # The inclusive local adapter returns midnight at either transport edge.
    # The closed-only logical cutoff is 23:59:59.999, so midnight stays out of its public result.
    initial_edge = "2025-01-02T00:20:00.001" if with_incomplete else "2025-01-02T00:00:00.000"
    trace = [(0, "2025-01-01T00", initial_edge, 25)]
    assert_requests(trace)

    source.select(1)
    assert_bars(pool.OHLCV("test", "1h"), closed)
    if with_incomplete:
        trace.append((1, "2025-01-02T00", initial_edge, 0))
    assert_requests(trace)

    source.select(0)
    clock.set("2025-01-02T00:59:59.999")
    assert_bars(pool.OHLCV("test", "1h"), expected)
    if with_incomplete:
        trace.append((0, "2025-01-02T00", "2025-01-02T00:59:59.999", 1))
    assert_requests(trace)

    clock.set("2025-01-02T01:00")
    assert_bars(pool.OHLCV("test", "1h"), closed + [partial] + ([next_hour] if with_incomplete else []))
    rollover_edge = "2025-01-02T01:00:00.001" if with_incomplete else "2025-01-02T01:00:00.000"
    trace.append((0, "2025-01-02T00", rollover_edge, 2))
    assert_requests(trace)
    assert_bars(initial, expected)
    request.node.user_properties.append(("source_requests", repr(source.requests)))


@pytest.mark.parametrize("leading_day", [False, True])
def test_week_manual_ohlcv_from_native_days(clock, local_source, pools, leading_day):
    rows = daily_block("2024-02-26", 7)
    if leading_day:
        rows = [("2024-02-25", 90, 99, 80, 95, 100)] + rows
    source = local_source([{("test", "1d"): rows}])
    pool = pools("2024-02-25" if leading_day else "2024-02-26", "2024-03-03")
    # Monday to Sunday, crossing both a leap day and a month boundary: 6*2 + 5 = 17.
    assert_bars(pool.OHLCV("test", "1w"), [("2024-02-26", 10, 18, 7, 15, 17)])
    assert len(source.requests) == 1
    assert source.requests[0].timeframe == "1d", "Source must not pre-aggregate weekly bars"


def test_week_trailing_partial_days_cannot_change_confirmed_close(clock, local_source, pools):
    rows = daily_block("2024-02-26", 7) + [("2024-03-04", 90, 99, 80, 95, 100),
                                         ("2024-03-05", 95, 100, 90, 99, 100)]
    source = local_source([{("test", "1d"): rows}])
    pool = pools("2024-02-26", "2024-03-05")
    assert_bars(pool.OHLCV("test", "1w"), [("2024-02-26", 10, 18, 7, 15, 17)])
    assert all(r.timeframe == "1d" for r in source.requests)


@pytest.mark.parametrize("begin,count,end,volume", [
    ("2024-02-01", 29, "2024-02-29", 61),
    ("2025-02-01", 28, "2025-02-28", 59),
    ("2024-12-01", 31, "2024-12-31", 65),
    ("2025-01-01", 31, "2025-01-31", 65),
])
def test_month_manual_ohlcv_and_leap_year(clock, local_source, pools, begin, count, end, volume):
    clock.set("2025-03-10T12:00")
    source = local_source([{("test", "1d"): daily_block(begin, count)}])
    pool = pools(begin, end)
    assert_bars(pool.OHLCV("test", "1M"), [(begin, 10, 18, 7, 15, volume)])
    assert len(source.requests) == 1
    assert source.requests[0].timeframe == "1d", "Source must not pre-aggregate monthly bars"
    assert source.requests[0].start == np.datetime64(begin, "ms")
    assert source.requests[0].end == np.datetime64(end, "ms") + np.timedelta64(1, "D") - np.timedelta64(1, "ms")


def test_month_excludes_partial_neighbours_and_slices_at_month_start(clock, local_source, pools):
    rows = [("2024-01-31", 90, 99, 80, 95, 100)] + daily_block("2024-02-01", 29)
    rows += [("2024-03-01", 95, 100, 90, 99, 100), ("2024-03-02", 99, 101, 98, 100, 100)]
    source = local_source([{("test", "1d"): rows}])
    pool = pools("2024-01-31", "2024-03-02")
    expected = [("2024-02-01", 10, 18, 7, 15, 61)]
    assert_bars(pool.OHLCV("test", "1M"), expected)
    before = list(source.requests)
    assert_bars(pool.OHLCV("test", "1M", "2024-02-10", "2024-02-20"), expected)
    assert source.requests == before


def test_month_transition_across_year_has_two_separate_manual_totals(clock, local_source, pools):
    clock.set("2025-02-10T12:00")
    december = daily_block("2024-12-01", 31)
    january = [(day, 20, 23, 19, 21, 3) for day in
               np.arange(np.datetime64("2025-01-01", "D"), np.datetime64("2025-02-01", "D"))]
    january[1] = ("2025-01-02", 21, 28, 17, 24, 3)
    january[-1] = ("2025-01-31", 24, 26, 20, 25, 7)
    source = local_source([{("test", "1d"): december + january}])
    assert_bars(pools("2024-12-01", "2025-01-31").OHLCV("test", "1M"),
                [("2024-12-01", 10, 18, 7, 15, 65), ("2025-01-01", 20, 28, 17, 25, 97)])
    assert all(r.timeframe == "1d" for r in source.requests)


@pytest.mark.parametrize("timeframe,begin,end", [
    ("1w", "2024-02-27", "2024-03-03"),
    ("1M", "2024-02-02", "2024-02-29"),
])
def test_no_complete_large_bar_is_reported_as_too_little_data(clock, local_source, pools,
                                                            timeframe, begin, end):
    rows = [(day, 10, 12, 9, 11, 2) for day in
            np.arange(np.datetime64(begin, "D"), np.datetime64(end, "D") + np.timedelta64(1, "D"))]
    source = local_source([{("test", "1d"): rows}])
    with pytest.raises(LTIExceptionTooLittleData):
        pools(begin, end).OHLCV("test", timeframe)
    assert source.requests and all(r.timeframe == "1d" for r in source.requests)


@pytest.mark.parametrize("restore", [False, True])
def test_internal_gaps_preserve_axis_and_obey_restore_option(clock, local_source, pools, restore):
    rows = [("2025-01-01", 10, 15, 8, 12, 2), ("2025-01-04", 12, 18, 11, 17, 5)]
    source = local_source([{("test", "1d"): rows}])
    pool = pools("2025-01-01", "2025-01-04", restore_empty_bars=restore,
                 max_empty_bars_fraction=0.5, max_empty_bars_consecutive=2)
    price = 12 if restore else np.nan
    expected = [rows[0], ("2025-01-02", price, price, price, price, 0),
                ("2025-01-03", price, price, price, price, 0), rows[1]]
    assert_bars(pool.OHLCV("test", "1d"), expected)
    assert len(source.requests) == 1


@pytest.mark.parametrize("limits", [
    {"max_empty_bars_fraction": 0.499},
    {"max_empty_bars_consecutive": 1},
])
def test_gap_limits_are_checked_before_restoration(clock, local_source, pools, limits):
    local_source([{("test", "1d"): [("2025-01-01", 10, 15, 8, 12, 2),
                                     ("2025-01-04", 12, 18, 11, 17, 5)]}])
    with pytest.raises(LTIExceptionTooManyEmptyBars) as error:
        pools("2025-01-01", "2025-01-04", restore_empty_bars=True, **limits).OHLCV("test", "1d")
    assert error.value.fraction == 0.5
    assert error.value.consecutive == 2


@pytest.mark.parametrize("restore", [False, True])
def test_empty_range_is_not_silently_fabricated(clock, local_source, pools, restore):
    source = local_source([{("test", "1d"): []}])
    pool = pools("2025-01-01", "2025-01-03", restore_empty_bars=restore)
    if restore:
        with pytest.raises(LTIExceptionQuotationDataNotFound):
            pool.OHLCV("test", "1d")
    else:
        assert_bars(pool.OHLCV("test", "1d"),
                    [(day, np.nan, np.nan, np.nan, np.nan, 0)
                     for day in ("2025-01-01", "2025-01-02", "2025-01-03")])
    assert len(source.requests) == 1
    assert source.requests[0].start == np.datetime64("2025-01-01", "ms")
    assert source.requests[0].end == np.datetime64("2025-01-03T23:59:59.999")


@pytest.mark.parametrize("missing", ["first", "last"])
def test_required_missing_endpoints_raise_public_error(clock, local_source, pools, missing):
    rows = [("2025-01-02" if missing == "first" else "2025-01-01", 10, 15, 8, 12, 2)]
    local_source([{("test", "1d"): rows}])
    with pytest.raises(LTIExceptionQuotationDataNotFound):
        pools("2025-01-01", "2025-01-02", endpoints_required=True).OHLCV("test", "1d")


@pytest.mark.parametrize("begin,end,error", [
    (None, "2025-01-02", LTIExceptionBadTimeParameter),
    ("2025-01-01", None, LTIExceptionBadTimeParameter),
    ("2025-01-03", "2025-01-02", LTIExceptionTimeBeginLaterTimeEnd),
])
def test_flex_invalid_ranges_fail_before_source(clock, local_source, pools, begin, end, error):
    source = local_source([{("test", "1d"): []}])
    pool = pools()
    with pytest.raises(error):
        pool.OHLCV("test", "1d", begin, end)
    assert source.requests == []


def test_invalid_timeframe_and_pre_history_start_do_not_query_source(clock, local_source, pools):
    source = local_source([{("test", "1d"): []}], history_start="2025-01-01")
    pool = pools("2024-12-31", "2025-01-02")
    with pytest.raises(LTIExceptionBadTimeframeValue):
        pool.OHLCV("test", "0h")
    with pytest.raises(LTIExceptionBadTimeParameter, match="very early date"):
        pool.OHLCV("test", "1d")
    assert source.requests == []


@pytest.mark.parametrize("indicator", ["OHLCVM", "VolumeClusters"])
def test_two_bin_volume_peak_is_one_manual_price_per_bar(clock, local_source, pools, indicator):
    # Four raw quarters per hour: each contributes 2 at low=1 and 4 at high/close=4.
    # Two bins [1, 2.5, 4] therefore hold [8, 16]; the peak midpoint is 3.25.
    quarters = [(time, 2, 4, 1, 4, 6) for time in np.arange(
        np.datetime64("2025-01-01", "ms"), np.datetime64("2025-01-02", "ms"), np.timedelta64(15, "m"))]
    hours = [(time, 2, 4, 1, 4, 24) for time in np.arange(
        np.datetime64("2025-01-01", "ms"), np.datetime64("2025-01-02", "ms"), np.timedelta64(1, "h"))]
    source = local_source([{("test", "15m"): quarters, ("test", "1h"): hours}])
    pool = pools("2025-01-01T00:00", "2025-01-01T01:59:59.999")
    actual = getattr(pool, indicator)("test", "1h", timeframe_low="15m", bars_on_bins=2)
    assert_bars(actual, hours[:2])
    assert {r.timeframe for r in source.requests} == {"15m", "1h"}
    if indicator == "VolumeClusters":
        np.testing.assert_array_equal(actual.clusters_price, [[1, 2.5, 4], [1, 2.5, 4]])
        np.testing.assert_array_equal(actual.clusters_volume, [[8, 16], [8, 16]])
    np.testing.assert_array_equal(actual.mv_price, [3.25, 3.25], err_msg="One peak price per OHLCV bar")


@pytest.mark.parametrize("direction", ["up", "down", "mixed"])
def test_ohlcvm_plot_accepts_one_sided_and_mixed_candles(clock, local_source, pools, lti_environment, direction):
    import matplotlib.pyplot as plt

    def prices(hour):
        return (12, 13, 9, 10) if direction == "down" or (direction == "mixed" and hour % 2) else (11, 13, 9, 12)

    hours = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(hour, "h"), *prices(hour), 180)
             for hour in range(24)]
    minutes = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(minute, "m"),
                *prices(minute // 60), 3) for minute in range(1440)]
    source = local_source([{("test", "1m"): minutes, ("test", "1h"): hours}])
    pool = pools("2025-01-01T00:00", "2025-01-01T01:59:59.999")
    actual = pool.OHLCVM("test", "1h", timeframe_low="1m")
    assert_bars(actual, hours[:2])
    assert {r.timeframe for r in source.requests} == {"1m", "1h"}
    try:
        figure = actual.plot()
        output = lti_environment.work / f"independent-{direction}.png"
        figure.savefig(output)
        assert output.is_file() and output.stat().st_size > 0
    finally:
        plt.close("all")
