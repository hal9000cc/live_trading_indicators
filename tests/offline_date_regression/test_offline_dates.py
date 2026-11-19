"""TASK-010: independent manual SMA oracle for offline date boundaries."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti


# Literal contract data; no indicator implementation produces these expectations.
TIMES = np.array([
    "2022-07-01T00:00:00.000",
    "2022-07-01T01:00:00.000",
    "2022-07-01T02:00:00.000",
    "2022-07-01T03:00:00.000",
    "2022-07-01T04:00:00.000",
], dtype="datetime64[ms]")
SMA = np.array([np.nan, 10.5, 11.5, 12.5, 13.5], dtype=np.float64)

# The indexes select literal manual expectations, never LTI output.
RANGES = [
    pytest.param("2022-07-01", "2022-07-01", 0, 5, id="full-day"),
    pytest.param("2022-07-01T01:00:00", "2022-07-01T03:00:00", 1, 4,
                 id="intraday"),
    pytest.param(None, "2022-07-01T02:00:00", 0, 3, id="open-begin"),
    pytest.param("2022-07-01T02:00:00", None, 2, 5, id="open-end"),
]


@pytest.fixture(params=["pandas-datetime", "epoch-ms"])
def frame(request):
    if request.param == "pandas-datetime":
        time = pd.to_datetime(TIMES)
    else:
        time = TIMES.astype(np.int64)
    data = pd.DataFrame({
        "time": time,
        "open": [9., 11., 11., 13., 13.],
        "high": [12., 13., 14., 15., 16.],
        "low": [8., 9., 10., 11., 12.],
        "close": [10., 11., 12., 13., 14.],
        "volume": [1., 2., 3., 4., 5.],
    })
    if request.param == "pandas-datetime":
        assert pd.api.types.is_datetime64_any_dtype(data.time.dtype)
    else:
        assert data.time.dtype == np.dtype("int64")
        np.testing.assert_array_equal(data.time, TIMES.astype(np.int64))

    snapshot = data.copy(deep=True)
    # Also keep the actual exported views to detect in-place buffer/flag changes.
    views = {name: data[name].to_numpy(copy=False) for name in data.columns}
    buffers = {
        name: (view.dtype, view.shape, view.strides, view.flags.writeable,
               view.tobytes())
        for name, view in views.items()
    }
    try:
        yield data
    finally:
        pd.testing.assert_frame_equal(data, snapshot, check_exact=True,
                                      check_dtype=True, check_flags=True)
        for name, view in views.items():
            assert (view.dtype, view.shape, view.strides, view.flags.writeable,
                    view.tobytes()) == buffers[name], name


@pytest.fixture
def indicators(frame, lti_environment):
    # The accepted root bootstrap already installed its early network guard and
    # isolated config home before LTI import. Exercise that real config file too.
    config = lti.config("set_default", print_log=False)
    home = lti_environment.lti_home
    assert (home / "config.json").is_file()
    for key in ("cache_folder", "sources_folder", "log_folder",
                "quotation_database"):
        assert Path(config[key]).is_relative_to(home)
    result = lti.Indicators(frame)
    for key in ("cache_folder", "sources_folder", "log_folder",
                "quotation_database"):
        assert result.config[key] == config[key]
    return result


@pytest.fixture(params=["positional", "keyword"])
def call_sma(request):
    def call(indicators, begin, end):
        if request.param == "positional":
            return indicators.SMA(begin, end, period=2)
        return indicators.SMA(time_begin=begin, time_end=end, period=2)
    return call


def assert_manual(result, first, stop):
    expected_time = TIMES[first:stop]
    expected_sma = SMA[first:stop]
    assert result.time.dtype == np.dtype("datetime64[ms]")
    assert result.sma.dtype == np.dtype("float64")
    assert result.time.shape == expected_time.shape
    assert result.sma.shape == expected_sma.shape
    np.testing.assert_array_equal(result.time, expected_time)
    # NaN locations are an independent exact assertion; all other values must
    # be finite and equal at zero relative and absolute tolerance.
    nan_mask = np.isnan(expected_sma)
    np.testing.assert_array_equal(np.isnan(result.sma), nan_mask)
    assert np.isfinite(result.sma[~nan_mask]).all()
    np.testing.assert_allclose(result.sma[~nan_mask], expected_sma[~nan_mask],
                               rtol=0, atol=0)


def assert_equivalent(actual, explicit):
    assert actual.time.dtype == explicit.time.dtype
    assert actual.sma.dtype == explicit.sma.dtype
    np.testing.assert_array_equal(actual.time, explicit.time)
    mask = np.isnan(explicit.sma)
    np.testing.assert_array_equal(np.isnan(actual.sma), mask)
    np.testing.assert_allclose(actual.sma[~mask], explicit.sma[~mask],
                               rtol=0, atol=0)


@pytest.mark.parametrize("begin,end,first,stop", RANGES)
def test_explicit_datetime64_matches_manual(indicators, call_sma,
                                          begin, end, first, stop):
    # Explicit millisecond endpoints are controls independent of string casts.
    result = call_sma(indicators, TIMES[first], TIMES[stop - 1])
    assert_manual(result, first, stop)


@pytest.mark.parametrize("begin,end,first,stop", RANGES)
def test_string_bounds_match_manual_and_explicit(indicators, call_sma,
                                                begin, end, first, stop):
    result = call_sma(indicators, begin, end)
    assert_manual(result, first, stop)
    explicit = call_sma(indicators, TIMES[first], TIMES[stop - 1])
    assert_manual(explicit, first, stop)
    assert_equivalent(result, explicit)


def test_none_bounds_match_manual_and_explicit(indicators, call_sma):
    result = call_sma(indicators, None, None)
    assert_manual(result, 0, 5)
    explicit = call_sma(indicators, TIMES[0], TIMES[4])
    assert_manual(explicit, 0, 5)
    assert_equivalent(result, explicit)


def test_omitted_boundaries_match_manual_and_explicit(indicators):
    result = indicators.SMA(period=2)
    assert_manual(result, 0, 5)
    explicit = indicators.SMA(time_begin=TIMES[0], time_end=TIMES[4], period=2)
    assert_manual(explicit, 0, 5)
    assert_equivalent(result, explicit)


def test_integer_boundaries_remain_yyyymmdd(indicators, call_sma):
    # AC10-05: epoch milliseconds describe the input column only. Existing int
    # boundaries describe calendar YYYYMMDD, including the entire end day.
    result = call_sma(indicators, 20220701, 20220701)
    assert_manual(result, 0, 5)
    explicit = call_sma(indicators, TIMES[0], TIMES[4])
    assert_manual(explicit, 0, 5)
    assert_equivalent(result, explicit)


def test_reversed_bounds_preserve_typed_exception(indicators, call_sma):
    # Manual normalized 04h..01h remains reversed even after inclusive end.
    # The existing offline slice raises plain ValueError, not the online
    # LTIExceptionTimeBeginLaterTimeEnd. Do not normalize a new policy here.
    with pytest.raises(ValueError) as typed:
        call_sma(indicators, TIMES[4], TIMES[1])
    assert type(typed.value) is ValueError
    assert typed.value.args == ()
    with pytest.raises(ValueError) as textual:
        call_sma(indicators, "2022-07-01T04:00:00", "2022-07-01T01:00:00")
    assert type(textual.value) is type(typed.value)
    assert textual.value.args == typed.value.args


@pytest.mark.parametrize("mutation", ["nan-mask", "finite-one-ulp", "last-timestamp"])
def test_manual_assertions_reject_corruption(indicators, mutation):
    from types import SimpleNamespace

    actual = indicators.SMA(TIMES[0], TIMES[4], period=2)
    assert_manual(actual, 0, 5)
    # Mutate copies of a real result; never replace the public method or source.
    corrupted = SimpleNamespace(time=actual.time.copy(), sma=actual.sma.copy())
    if mutation == "nan-mask":
        corrupted.sma[0] = 0.0
    elif mutation == "finite-one-ulp":
        corrupted.sma[2] = np.nextafter(corrupted.sma[2], np.inf)
    else:
        corrupted.time[-1] += np.timedelta64(1, "ms")
    with pytest.raises(AssertionError):
        assert_manual(corrupted, 0, 5)
    assert_manual(actual, 0, 5)
