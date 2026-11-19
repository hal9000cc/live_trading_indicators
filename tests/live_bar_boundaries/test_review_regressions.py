"""Public counterexamples from the independent TASK-015 exact-head review."""

from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np
import pytest

import live_trading_indicators as lti
from core.conftest import binance_http  # noqa: F401 -- accepted local HTTP fixture

from .helpers import price_row, result_rows, utc


def test_current_bar_at_exact_page_boundary(clear_data, lti_environment, clock, binance_http, evidence):
    """Binance's real paginator must fetch the 1001st available minute."""
    base = utc("2022-07-01")
    boundary = utc("2022-07-01T16:40")
    clock.set(boundary)
    pool = lti.Indicators("binance", base, with_incomplete_bar=True, **clear_data)
    try:
        evidence("temporary_root", lti_environment.root)
        evidence("sqlite_file", clear_data["quotation_database"])
        evidence("lti_module", Path(lti.__file__).resolve())
        result = pool.OHLCV("ethusdt", "1m")
        calls = [parse_qs(urlparse(url).query) for url in binance_http.calls if "/klines?" in url]
        evidence("page_requests", calls)
        assert len(calls) >= 2
        assert any(int(call["startTime"][0]) == int(boundary.astype(np.int64)) for call in calls)
        np.testing.assert_array_equal(result.time, base + np.arange(1001) * np.timedelta64(1, "m"))
        # Input quote at minute 1000: opening108, closing107.5, high110, low105.5, volume16.
        assert result_rows(result)[-1] == (boundary, 108, 110, 105.5, 107.5, 16)
        clock.set(boundary + np.timedelta64(1, "ms"))
        assert result_rows(pool.OHLCV("ethusdt", "1m")) == result_rows(result)
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.mark.parametrize(
    "timeframe,period_begin,pool_begin,expected",
    [
        ("1w", "2024-01-15", "2024-01-17", (114, 120, 112, 119, 3)),
        ("1M", "2024-01-01", "2024-01-15", (100, 120, 98, 119, 17)),
        ("3M", "2024-01-01", "2024-01-15", (100, 120, 98, 119, 17)),
        ("1Y", "2024-01-01", "2024-01-15", (100, 120, 98, 119, 17)),
    ],
)
def test_pool_start_inside_aggregate(clock, pools, local_source, evidence,
                                     timeframe, period_begin, pool_begin, expected):
    clock.set("2024-01-17T12:00")
    base = utc("2024-01-01")
    source = local_source({("coin", "1d"): [
        price_row(base + np.timedelta64(i, "D"), 100 + i, 1) for i in range(17)
    ]})
    wide = pools(utc(period_begin), with_incomplete_bar=True)
    narrow = pools(utc(pool_begin), with_incomplete_bar=True)
    manual = [(utc(period_begin), *expected)]
    actual_wide = result_rows(wide.OHLCV("coin", timeframe, time_begin=utc(pool_begin)))
    actual_narrow = result_rows(narrow.OHLCV("coin", timeframe))
    evidence("aggregate_results", (actual_wide, actual_narrow, manual))
    assert actual_wide == manual
    assert actual_narrow == manual
    assert any(request.start == utc(period_begin) for request in source.requests)


def test_aggregate_start_respects_source_history(clock, pools, local_source):
    clock.set("2024-01-17T12:00")
    base = utc("2024-01-01")
    local_source({("coin", "1d"): [
        price_row(base + np.timedelta64(i, "D"), 100 + i, 1) for i in range(4, 17)
    ]})
    pool = pools(utc("2024-01-15"), with_incomplete_bar=True)
    assert result_rows(pool.OHLCV("coin", "1M")) == [(base, 104, 120, 102, 119, 13)]


@pytest.mark.parametrize("history_start", ["2024-02-25", "2024-02-24T17:40"])
@pytest.mark.parametrize("include", [False, True])
def test_aggregate_history_start_within_day(history_start, include, clock, pools, local_source):
    """The first usable daily label must never precede the source history."""
    clock.set("2024-03-01")
    rows = [
        (utc("2024-02-25"), 70, 75, 65, 72, 3),
        (utc("2024-02-26"), 72, 96, 69, 73, 4),
        (utc("2024-02-27"), 73, 82, 54, 70, 5),
        (utc("2024-02-28"), 70, 81, 69, 78, 6),
        (utc("2024-02-29"), 78, 84, 72, 79, 7),
        (utc("2024-03-01"), 290, 311, 275, 304, 0),
        (utc("2024-03-02"), 900, 960, 850, 950, 9000),
    ]
    source = local_source({("coin", "1d"): rows})
    source.history_start = utc(history_start)
    pool = pools(utc("2024-02-28"), with_incomplete_bar=include)
    expected = [(utc("2024-02-01"), 70, 96, 54, 79, 25)]
    if include:
        expected.append(rows[5])
    assert result_rows(pool.OHLCV("coin", "1M")) == expected
    assert all(request.start >= source.history_start for request in source.requests)
    count = len(source.requests)
    assert result_rows(pool.OHLCV("coin", "1M", time_begin=utc("2024-02-29"))) == expected
    assert all(request.start >= utc("2024-03-01") for request in source.requests[count:])


@pytest.mark.parametrize("history_start", ["2024-02-24", "2024-02-24T17:40"])
@pytest.mark.parametrize("include", [False, True])
@pytest.mark.parametrize("restore", [False, True])
def test_direct_first_evening(history_start, include, restore, clock, pools, local_source):
    """The first source day keeps available hours on its UTC midnight grid."""
    clock.set("2024-02-24T19:15")
    closed = (utc("2024-02-24T18"), 81, 88, 72, 83, 17)
    current = (utc("2024-02-24T19"), 92, 98, 88, 95, 0)
    later = (utc("2024-02-24T20"), 199, 220, 180, 190, 30)
    source = local_source({("probe", "1h"): [closed, current, later]})
    source.history_start = utc(history_start)
    pool = pools(closed[0], with_incomplete_bar=include, restore_empty_bars=restore)
    expected = [closed, current] if include else [closed]
    assert result_rows(pool.OHLCV("probe", "1h")) == expected
    assert all(request.start >= source.history_start for request in source.requests)
    assert result_rows(pool.OHLCV("probe", "1h")) == expected


@pytest.mark.parametrize("include", [False, True])
@pytest.mark.parametrize("restore", [False, True])
def test_direct_first_evening_strict_available_range(include, restore, clock, pools, local_source):
    """Missing labels before source history do not count as available-range gaps."""
    clock.set("2024-02-24T19:15")
    closed = (utc("2024-02-24T18"), 81, 88, 72, 83, 17)
    current = (utc("2024-02-24T19"), 92, 98, 88, 95, 0)
    source = local_source({("probe", "1h"): [closed, current]})
    source.history_start = utc("2024-02-24T17:40")
    pool = pools(closed[0], with_incomplete_bar=include, restore_empty_bars=restore,
                 endpoints_required=True, max_empty_bars_fraction=0, max_empty_bars_consecutive=0)
    assert result_rows(pool.OHLCV("probe", "1h")) == ([closed, current] if include else [closed])
