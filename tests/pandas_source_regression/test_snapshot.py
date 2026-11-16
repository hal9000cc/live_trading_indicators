"""TASK-009 public pandas source regression tests, independent of the coder."""

import numpy as np
import pytest

from live_trading_indicators import Indicators
from live_trading_indicators.exceptions import (
    LTIExceptionQuotationDataNotFound,
    LTIExceptionTooManyEmptyBars,
)

from .helpers import (
    FIELDS, InputState, assert_independent, assert_read_only, assert_values,
    backed_frame, frame_from, manual_arrays,
)


LIMITS = dict(max_empty_bars_fraction=0.25, max_empty_bars_consecutive=2,
              endpoints_required=True)


def test_public_restore_twice_from_same_dataframe():
    frame = frame_from(manual_arrays(gaps=True))
    state = InputState(frame)
    expected = manual_arrays(restored=True)
    results = []
    for _ in range(2):
        try:
            indicators = Indicators(frame, **LIMITS)
        finally:
            state.assert_unchanged()
        result = indicators.OHLCV()
        state.assert_unchanged()
        assert_values(result, expected)
        assert_independent(indicators.source_data, state)
        assert_independent(result, state)
        assert_read_only(indicators.source_data)
        assert_read_only(result)
        results.append(result)
    for field in FIELDS:
        np.testing.assert_array_equal(getattr(results[0], field), getattr(results[1], field))


@pytest.mark.parametrize("writable", [False, True], ids=["readonly", "writable"])
def test_restore_keeps_backing_and_exported_views_unchanged(writable, writable_exports):
    frame, backing = backed_frame(writable, gaps=True)
    exports = writable_exports(backing) if writable else []
    state = InputState(frame, backing, exports)
    for _ in range(2):
        calls_before = len(exports.calls) if writable else 0
        try:
            indicators = Indicators(frame, **LIMITS)
        finally:
            state.assert_unchanged()
        # Verify the adapter actually supplied all six writable arrays to LTI.
        if writable:
            supplied = exports.calls[calls_before:]
            assert {field for field, _ in supplied} == set(FIELDS)
            assert all(writable for _, writable in supplied)
        result = indicators.OHLCV()
        state.assert_unchanged()
        assert_values(result, manual_arrays(restored=True))
        assert_independent(indicators.source_data, state)
        assert_independent(result, state)
        assert_read_only(result)


@pytest.mark.parametrize("writable", [False, True], ids=["readonly", "writable"])
@pytest.mark.parametrize("gaps", [False, True], ids=["no-gaps", "restore-false"])
def test_six_fields_have_no_shared_memory(gaps, writable, writable_exports):
    frame, backing = backed_frame(writable, gaps=gaps)
    exports = writable_exports(backing) if writable else []
    state = InputState(frame, backing, exports)
    try:
        indicators = Indicators(frame, restore_empty_bars=not gaps, **LIMITS)
    finally:
        state.assert_unchanged()
    result = indicators.OHLCV()
    state.assert_unchanged()
    assert_values(indicators.source_data, manual_arrays(gaps=gaps))
    assert_values(result, manual_arrays(gaps=gaps))
    assert_read_only(indicators.source_data)
    assert_read_only(result)
    assert_independent(indicators.source_data, state)
    assert_independent(result, state)


@pytest.mark.parametrize("field", FIELDS)
def test_dataframe_mutation_cannot_change_snapshot(field):
    frame = frame_from(manual_arrays(gaps=True))
    state = InputState(frame)
    indicators = Indicators(frame, restore_empty_bars=False, **LIMITS)
    state.assert_unchanged()
    first = indicators.OHLCV()
    state.assert_unchanged()
    expected = manual_arrays(gaps=True)
    replacement = np.datetime64("2030-01-01", "ms") if field == "time" else -900.
    frame.loc[10, field] = replacement
    assert frame.loc[10, field] == replacement  # prove a real input mutation happened
    assert_values(indicators.source_data, expected)
    assert_values(first, expected)
    assert_values(indicators.OHLCV(), expected)


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("writable_view", [False, True], ids=["pandas-views", "writable-views"])
def test_direct_backing_mutation_cannot_change_snapshot(field, writable_view, writable_exports):
    frame, backing = backed_frame(True)
    if writable_view:
        exports = writable_exports(backing)
    indicators = Indicators(frame, **LIMITS)
    if writable_view:
        assert {key for key, _ in exports.calls} == set(FIELDS)
        assert all(writable for _, writable in exports.calls)
    # Do not assert unchanged exported flags here: this test must reach the alias probe
    # independently of the separate strict constructor/flags regression.
    result = indicators.OHLCV()
    expected = manual_arrays()
    assert_values(result, expected)
    assert backing[field].flags.writeable
    replacement = np.datetime64("2030-01-01", "ms") if field == "time" else -901.
    backing[field][0] = replacement  # bypass pandas CoW, without changing any flags
    assert frame.loc[10, field] == replacement
    assert_values(indicators.source_data, expected)
    assert_values(result, expected)
    assert_values(indicators.OHLCV(), expected)


@pytest.mark.parametrize("writable", [False, True], ids=["readonly", "writable"])
@pytest.mark.parametrize("fraction,consecutive", [(0.24, 2), (0.25, 1)],
                         ids=["fraction-exceeded", "consecutive-exceeded"])
def test_limits_reject_before_restore_without_changing_input(
        fraction, consecutive, writable, writable_exports):
    frame, backing = backed_frame(writable, gaps=True)
    exports = writable_exports(backing) if writable else []
    state = InputState(frame, backing, exports)
    with pytest.raises(LTIExceptionTooManyEmptyBars):
        Indicators(frame, max_empty_bars_fraction=fraction,
                   max_empty_bars_consecutive=consecutive, endpoints_required=True)
    state.assert_unchanged()


@pytest.mark.parametrize("writable", [False, True], ids=["readonly", "writable"])
@pytest.mark.parametrize("endpoint", [0, -1], ids=["first", "last"])
def test_missing_endpoint_precedes_limits_and_preserves_input(endpoint, writable, writable_exports):
    arrays = manual_arrays(gaps=True)
    arrays["close"][endpoint] = np.nan
    for array in arrays.values():
        array.setflags(write=writable)
    frame = frame_from(arrays, copy=False)
    exports = writable_exports(arrays) if writable else []
    state = InputState(frame, arrays, exports)
    # Both limits also fail; the public endpoint exception must take priority.
    with pytest.raises(LTIExceptionQuotationDataNotFound):
        Indicators(frame, endpoints_required=True, max_empty_bars_fraction=0.,
                   max_empty_bars_consecutive=0)
    state.assert_unchanged()


@pytest.mark.parametrize("case", ["no-gaps", "restore-false", "restore"])
def test_full_values_dtypes_and_read_only_result(case, isolated_config):
    frame = frame_from(manual_arrays(gaps=case != "no-gaps"))
    state = InputState(frame)
    try:
        indicators = Indicators(frame, restore_empty_bars=case != "restore-false", **LIMITS)
    finally:
        state.assert_unchanged()
    assert all(indicators.config[key] == value for key, value in isolated_config.items())
    assert_read_only(indicators.source_data)
    result = indicators.OHLCV()
    state.assert_unchanged()
    assert_values(result, manual_arrays(gaps=case == "restore-false", restored=case == "restore"))
    assert_read_only(result)
