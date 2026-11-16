"""Handwritten eight-bar oracle and observations of real pandas/NumPy inputs."""

import numpy as np
import pandas as pd
import pytest


FIELDS = ("time", "open", "high", "low", "close", "volume")
DTYPES = {field: np.dtype("datetime64[ms]" if field == "time" else "float64")
          for field in FIELDS}


def manual_arrays(gaps=False, restored=False):
    # Intentionally literal: neither LTI nor its restore/check helpers build this oracle.
    arrays = {
        "time": np.array([
            "2022-07-01T00:00", "2022-07-01T01:00", "2022-07-01T02:00",
            "2022-07-01T03:00", "2022-07-01T04:00", "2022-07-01T05:00",
            "2022-07-01T06:00", "2022-07-01T07:00",
        ], dtype="datetime64[ms]"),
        "open": np.array([100., 101., 102., 103., 104., 105., 106., 107.]),
        "high": np.array([102., 103.5, 104., 105.5, 106., 107.5, 108., 109.5]),
        "low": np.array([97.5, 99., 99.5, 101., 101.5, 103., 103.5, 105.]),
        "close": np.array([99.5, 101.5, 101.5, 103.5, 103.5, 105.5, 105.5, 107.5]),
        "volume": np.array([10., 11., 12., 13., 14., 15., 16., 10.]),
    }
    if restored:
        arrays["open"] = np.array([100., 101., 101.5, 101.5, 104., 105., 106., 107.])
        arrays["high"] = np.array([102., 103.5, 101.5, 101.5, 106., 107.5, 108., 109.5])
        arrays["low"] = np.array([97.5, 99., 101.5, 101.5, 101.5, 103., 103.5, 105.])
        arrays["close"] = np.array([99.5, 101.5, 101.5, 101.5, 103.5, 105.5, 105.5, 107.5])
    elif gaps:
        arrays["close"] = np.array([99.5, 101.5, np.nan, np.nan, 103.5, 105.5, 105.5, 107.5])
    return arrays


def frame_from(arrays, copy=True):
    frame = pd.DataFrame(arrays, copy=copy)
    frame.index = pd.Index([10, 20, 30, 40, 50, 60, 70, 80], name="bar")
    frame.columns.name = "quotation-field"
    return frame


def backed_frame(writable, gaps=False):
    backing = manual_arrays(gaps=gaps)
    for array in backing.values():
        array.setflags(write=writable)
    frame = frame_from(backing, copy=False)
    for field in FIELDS:
        view = frame[field].to_numpy(dtype=DTYPES[field])
        assert np.shares_memory(view, backing[field]), field
        assert backing[field].flags.writeable == writable, field
        if not writable:
            assert not view.flags.writeable, field
    return frame, backing


class InputState:
    def __init__(self, frame, backing=None, exports=None):
        self.frame = frame
        self.before = frame.copy(deep=True)
        self.exports = exports if exports is not None else []
        self.arrays = []
        seen = set()
        # Keep actual views AND all NumPy owners alive; track their original flags.
        views = [frame[field].to_numpy(dtype=DTYPES[field]) for field in FIELDS]
        for array in views + list((backing or {}).values()):
            while isinstance(array, np.ndarray) and id(array) not in seen:
                seen.add(id(array))
                self.arrays.append((array, array.copy(), array.flags.writeable))
                array = array.base

    def assert_unchanged(self):
        pd.testing.assert_frame_equal(self.frame, self.before, check_exact=True, check_flags=True)
        for array, values, writable in self.arrays + self.exports:
            np.testing.assert_array_equal(array, values)
            assert array.flags.writeable == writable, "input view/backing writeability changed"


def assert_values(data, expected):
    assert len(data) == 8
    for field in FIELDS:
        actual = getattr(data, field)
        assert actual.dtype == DTYPES[field], field
        np.testing.assert_array_equal(actual, expected[field], err_msg=field)


def assert_read_only(data):
    assert data.read_only is True
    for field in FIELDS:
        array = getattr(data, field)
        assert not array.flags.writeable, field
        # A flag alone is insufficient: assignment must actually be rejected.
        with pytest.raises(ValueError):
            array[0] = array[0]


def assert_independent(data, state):
    # Cross-check every output field against every observed input buffer/view.
    aliases = [field for field in FIELDS if any(
        np.shares_memory(getattr(data, field), array)
        for array, _, _ in state.arrays + state.exports
    )]
    assert not aliases, "snapshot aliases input fields: " + ", ".join(aliases)
