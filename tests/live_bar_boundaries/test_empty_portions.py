"""Fourth-cycle regression: no closed hour yet and empty download portions."""

import numpy as np
import pytest

import live_trading_indicators as lti
import live_trading_indicators.datasources as sources
from live_trading_indicators.exceptions import LTIExceptionQuotationDataNotFound

from .helpers import DAY, FIELDS, columns, price_row, utc


def assert_columns(result, rows):
    for field, expected in zip(FIELDS, columns(rows)):
        actual = getattr(result, field)
        assert actual.dtype == expected.dtype
        assert actual.shape == expected.shape
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.parametrize("strict", [False, True], ids=["nonstrict", "strict"])
def test_public_empty_live_endpoints(strict, clock, pools, local_source):
    symbol = "first"
    first = price_row(utc("2024-06-04T18:00"), 61, 9)
    clock.set("2024-06-04T18:15")
    source = local_source({(symbol, "1h"): [first]})
    source.history_start = first[0]
    pool = pools(first[0], with_incomplete_bar=False, endpoints_required=strict)

    if strict:
        with pytest.raises(LTIExceptionQuotationDataNotFound) as error:
            pool.OHLCV(symbol, "1h")
        assert error.value.symbol == symbol
        assert error.value.date is None
        assert type(error.value) is LTIExceptionQuotationDataNotFound
        message = f"Quotation data not found! Symbol {symbol}, date None."
        assert error.value.args == (message,)
        assert str(error.value) == message
        assert source.requests == []
    else:
        result = pool.OHLCV(symbol, "1h")
        assert set(result.data_keys()) == set(FIELDS)
        assert_columns(result, [])


@pytest.mark.parametrize("include", [False, True])
@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("instant", ["18:15", "19:00"])
def test_first_hour_before_and_after_close(include, restore, instant, clock, pools, local_source):
    first = (utc("2024-06-04T18"), 61, 68, 54, 64, 0)
    future = (utc("2024-06-04T20"), 901, 920, 880, 911, 77)
    clock.set("2024-06-04T" + instant)
    source = local_source({("first", "1h"): [first, future]})
    source.history_start = first[0]
    pool = pools(first[0], with_incomplete_bar=include, restore_empty_bars=restore,
                 endpoints_required=False, max_empty_bars_fraction=-1, max_empty_bars_consecutive=-1)
    expected = [first] if include or instant == "19:00" else []
    for _ in range(2):
        assert_columns(pool.OHLCV("first", "1h"), expected)
    # The same pool must see its first now-closed hour after an earlier empty answer.
    clock.set("2024-06-04T19:00")
    assert_columns(pool.OHLCV("first", "1h"), [first])
    assert all(request.start >= first[0] for request in source.requests)
    assert all(row[0] <= utc("2024-06-04T19:00")
               for request in source.requests for row in request.rows)


@pytest.mark.parametrize("profile", ["empty-only", "empty-first", "empty-tail"])
def test_real_download_empty_portions(profile, monkeypatch, clock, pools, local_source, evidence):
    """Use real downloads; reduce only the save-batch size to one day."""
    monkeypatch.setattr(sources, "BARS_FOR_INTERMEDIATE_SAVE", 24)
    first = (utc("2024-06-04T18"), 61, 68, 54, 64, 9)
    if profile == "empty-tail":
        rows = [price_row(utc("2024-06-03") + np.timedelta64(i, "h"), 70 + i, i + 1)
                for i in range(24)]
        begin, end = "2024-06-03", "2024-06-05"
        now, cutoff = "2024-06-04", "2024-06-03T23:59:59.999"
        expected_sizes, incomplete = [1, 0, 0], False
    else:
        rows = [first]
        begin = "2024-06-03" if profile == "empty-first" else "2024-06-04"
        end = "2024-06-04"
        now = "2024-06-04T19:15" if profile == "empty-first" else "2024-06-04T18:15"
        cutoff = "2024-06-04T18:59:59.999" if profile == "empty-first" else "2024-06-04T17:59:59.999"
        expected_sizes, incomplete = ([0, 1], True) if profile == "empty-first" else ([0], False)
    clock.set(now)
    source = local_source({("portions", "1h"): rows})
    source.history_start = rows[0][0]
    pool = pools(source.history_start, with_incomplete_bar=False, restore_empty_bars=False)
    real_download = pool.source_data.download_days
    observed = []

    def record_download(*args, **kwargs):
        days = real_download(*args, **kwargs)
        observed.append((args[2], args[3], days))
        return days

    monkeypatch.setattr(pool.source_data, "download_days", record_download)
    series = tuple([] for _ in FIELDS)
    actual = pool.source_data.download_days_to_series(
        "portions", lti.Timeframe.t1h, np.datetime64(begin, "D"), np.datetime64(end, "D"),
        None, series, live_now=utc(now), time_end=utc(cutoff))
    assert isinstance(actual, (bool, np.bool_)) and actual == incomplete
    assert [len(days) for _, _, days in observed] == expected_sizes
    starts = [start for start, _, _ in observed]
    np.testing.assert_array_equal(starts, np.arange(np.datetime64(begin, "D"),
                                                  np.datetime64(end, "D") + DAY))
    assert all(start == stop for start, stop, _ in observed)
    evidence("portion_sizes", expected_sizes)
    evidence("portion_is_incomplete", actual)
    if profile == "empty-only":
        assert all(not parts for parts in series)
        assert not source.requests
    else:
        assert all(len(parts) == 1 for parts in series)
        combined = list(zip(*(parts[0] for parts in series)))
        if profile == "empty-tail":
            assert combined == rows
        else:
            assert [row for row in combined if row[0] >= first[0]] == [first]
            assert combined[-1] == first
        assert len(source.requests) == 1
        assert source.requests[0].rows == tuple(rows)
    evidence("appended_rows", [len(parts[0]) if parts else 0 for parts in series])
