"""Strict scenario comparator, also used by the intentional in-memory mismatch check."""

import numpy as np

from support.source import FIELDS, columns


def assert_values(actual, times, *, atol=0, **fields):
    expected_time = np.array(times, dtype="datetime64[ms]")
    np.testing.assert_array_equal(actual.time, expected_time, err_msg="field=time")
    assert len(expected_time) > 0, "empty comparisons are forbidden"
    for field, expected in fields.items():
        observed = np.asarray(getattr(actual, field))
        expected = np.asarray(expected, dtype="float64")
        assert observed.shape == expected.shape, f"field={field}: {observed.shape} != {expected.shape}"
        same_nan = np.isnan(observed) & np.isnan(expected)
        mismatch = ~(np.equal(observed, expected) | same_nan
                     | (np.isfinite(observed) & np.isfinite(expected) & (np.abs(observed - expected) <= atol)))
        if mismatch.any():
            index = tuple(np.argwhere(mismatch)[0])
            raise AssertionError(f"time={expected_time[index[0]]} field={field} index={index} "
                                 f"expected={expected[index]} actual={observed[index]}")


def assert_rows(actual, rows):
    expected = columns(rows)
    assert_values(actual, expected[0], **dict(zip(FIELDS[1:], expected[1:])))
