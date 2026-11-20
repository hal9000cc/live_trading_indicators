"""Review regressions: describe the returned units without changing legacy plots."""
from importlib import import_module

import live_trading_indicators as lti
import matplotlib.pyplot as plt
import numpy as np
import pytest

from .fixtures_data import hour_frame
from .test_legacy_compatibility import BASELINE, typed


def test_fractional_roc_does_not_claim_percentage_points():
    frame = hour_frame().iloc[:4].copy()
    frame["close"] = [100., 110., 121., 133.1]
    frame["open"] = frame["close"]
    frame["high"] = frame["close"] + 1
    frame["low"] = frame["close"] - 1
    out = lti.Indicators(frame, print_log=False).ROC(period=1, ma_period=2)
    np.testing.assert_allclose(out.roc, [np.nan, .1, .1, .1], rtol=1e-12)
    np.testing.assert_allclose(out.smooth_roc, [np.nan, np.nan, .1, .1], rtol=1e-12)
    for result in (out, out[1:]):
        for field in ("roc", "smooth_roc"):
            assert result.drawing_metadata()["series"][field] == {
                "rank": 1, "unit": None, "scale": "roc", "range": None,
            }
        assert typed(result.output_series) == BASELINE["cases"]["ROC"]["runtime"]


def ema(values, *, seed_mean=False):
    """Scalar period-four oracle, independent of LTI's moving averages."""
    result = np.full(len(values), np.nan)
    start = 3 if seed_mean else np.flatnonzero(np.isfinite(values))[0]
    result[start] = sum(values[:4]) / 4 if seed_mean else values[start]
    for i in range(start + 1, len(values)):
        result[i] = .4 * values[i] + .6 * result[i - 1]
    return result


@pytest.mark.parametrize("name,fields", [
    ("TEMA", ("tema",)), ("VWMA", ("vwma",)),
    ("BollingerBands", ("mid_line", "up_line", "down_line")),
])
@pytest.mark.parametrize("value", ["open", "high", "low", "close", "volume"])
def test_selected_units_numbers_slices_and_legacy_panels(name, fields, value):
    frame = hour_frame()
    pool = lti.Indicators(frame, print_log=False)
    errors = np.geterr()
    try:
        out = getattr(pool, name)(period=4, value=value)
        values, volume = frame[value].to_numpy(), frame.volume.to_numpy()
        windows = [values[i - 3:i + 1] for i in range(3, len(values))]
        if name == "TEMA":
            first = ema(values, seed_mean=True)
            second = ema(first)
            expected = {"tema": 3 * first - 3 * second + ema(second)}
        elif name == "VWMA":
            expected = {"vwma": np.r_[np.full(3, np.nan), [
                sum(window * volume[i - 3:i + 1]) / sum(volume[i - 3:i + 1])
                for i, window in enumerate(windows, 3)
            ]]}
        else:
            mid = np.r_[np.full(3, np.nan), [sum(window) / 4 for window in windows]]
            std = np.r_[np.full(3, np.nan), [np.std(window) for window in windows]]
            expected = {"mid_line": mid, "up_line": mid + 2 * std, "down_line": mid - 2 * std}
        snapshot = {field: out.data[field].copy() for field in fields}
        unit = "volume" if value == "volume" else "price"
        for result in (out, out[2:9]):
            spec = result.drawing_metadata()
            for field in fields:
                assert spec["series"][field] == {
                    "rank": 1, "unit": unit, "scale": unit, "range": None, "source_field": value,
                }
            assert typed(result.output_series) == BASELINE["cases"][name]["runtime"]
        module = import_module(f"live_trading_indicators.indicators_set.{name}")
        assert typed(module.OUTPUT_SERIES) == BASELINE["cases"][name]["module"]
        for field in fields:
            np.testing.assert_allclose(out.data[field], expected[field], rtol=1e-11, atol=1e-11)
            np.testing.assert_array_equal(out.data[field], snapshot[field])
        fig = out.plot()
        try:
            fig.canvas.draw()
            # The historical plot puts these lines over candles, even for volume input.
            lines = {line.get_label(): line for line in fig.axes[0].lines}
            assert set(fields).issubset(lines)
            for field in fields:
                np.testing.assert_array_equal(lines[field].get_ydata(), snapshot[field])
        finally:
            plt.close(fig)
    finally:
        np.seterr(**errors)
