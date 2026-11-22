"""Compatibility oracle captured on b4d1b38 via module and public result reads."""
import math
from importlib import import_module
import json
from os.path import splitext
import statistics

import live_trading_indicators as lti
import numpy as np
import pandas as pd
import pytest

from .fixtures_data import CALLS, FIXTURES, indicator_name, result_for

BASELINE = json.loads((FIXTURES / "legacy-declarations.json").read_text())

# Approved additions to the strict catalog since the b4d1b38 capture. Every historical
# name stays required; nothing else may appear. Approved additions: Momentum,
# Bollinger BandWidth, Standard Deviation, Donchian Channels, Chaikin Money Flow, WMA,
# Accelerator Oscillator, Percentage Price Oscillator, Choppiness Index, Historical
# Volatility, BBTrend, Ultimate Oscillator, Stochastic RSI and Pivot Points (Traditional).
APPROVED_ADDITIONS = ("MOM", "BBW", "StdDev", "DonchianChannels", "CMF", "WMA", "AC", "PPO",
                      "CHOP", "HV", "BBTrend", "UO", "StochRSI", "PivotPoints")



def expected_modules():
    # indicators_list() sorts module file names, so reproduce that rule here: the frozen
    # names keep their captured order and only the approved additions are new.
    names = [f"{name}.py" for name in (*BASELINE["modules"], *APPROVED_ADDITIONS)]
    return [splitext(name)[0] for name in sorted(names)]


def typed(value):
    # A plain JSON dump would conflate list and tuple and lose exact dict order.
    if type(value) in (tuple, list):
        return [type(value).__name__, [typed(item) for item in value]]
    if type(value) is dict:
        return ["dict", [[key, typed(item)] for key, item in value.items()]]
    return [type(value).__name__, value]


def test_all_builtins_accounted_for():
    assert lti.indicators_list() == expected_modules()


def test_only_approved_indicators_were_added_to_the_strict_catalog():
    # Keep the frozen comparison strict: no silent removal, rename or extra module.
    names = lti.indicators_list()
    assert set(BASELINE["modules"]) <= set(names), sorted(set(BASELINE["modules"]) - set(names))
    assert set(names) - set(BASELINE["modules"]) == set(APPROVED_ADDITIONS), \
        sorted(set(names) - set(BASELINE["modules"]))
    assert len(names) == len(set(names)) == len(BASELINE["modules"]) + len(APPROVED_ADDITIONS)


@pytest.mark.parametrize("case", BASELINE["cases"])
def test_legacy_output_series_module_runtime_and_slices(case, regular_pool, request, record_property):
    name = indicator_name(case)
    module = import_module(f"live_trading_indicators.indicators_set.{name}")
    online = request.getfixturevalue("minute_pool")[0] if name in ("VolumeClusters", "OHLCVM") else None
    out = result_for(case, regular_pool, online)
    expected = BASELINE["cases"][case]
    record_property("requested_parameters", json.dumps(CALLS.get(case, {})))
    for kind, data, key in [
        ("module", vars(module), "OUTPUT_SERIES"),
        ("runtime", out.data, "output_series"),
        ("runtime", out[:5].data, "output_series"),
        ("runtime", out.copy().data, "output_series"),
    ]:
        assert (key in data) == (kind in expected)
        if key in data:
            assert typed(data[key]) == expected[kind], f"{case} {kind} shape/order/values changed"
    if case == "ADL":
        assert [item["name"] for item in out.output_series] == ["adl", "adl_smooth"]
        assert "adl_smooth" not in out.data


@pytest.mark.parametrize("case", BASELINE["cases"])
def test_charts_removed_from_result_slice_copy_and_copy_keys(case, regular_pool, request):
    name = indicator_name(case)
    online = request.getfixturevalue("minute_pool")[0] if name in ("VolumeClusters", "OHLCVM") else None
    out = result_for(case, regular_pool, online)
    for result in (out, out[:5], out.copy()):
        assert {"charts", "drawing_metadata", "time_field"}.isdisjoint(result.data)
        assert "charts" not in result.get_copied_keys()


# ------------------------------------------------------------------ TASK-039 legacy helper
#
# calc_std_deviations moves from BollingerBands to rolling_statistics, but the historical
# import path and the two-argument call must keep working with the old rules: the window is
# the last `period` CONSECUTIVE bars, any NaN poisons the windows containing it, the divisor
# is N (pstdev) and StdDev's skip-NaN rule must not leak into this helper. Expectations come
# from the approved contract and from statistics.pstdev, never from the implementation.

NAN_GAP_INPUT = (10.0, math.nan, 14.0, math.nan, 14.0)
RECOVERY_INPUT = (10.0, math.nan, 14.0, math.nan, 14.0, 16.0)


def legacy_helper():
    from live_trading_indicators.indicators_set.BollingerBands import calc_std_deviations
    return calc_std_deviations


def pstdev_oracle(values, period):
    """Independent reference: consecutive windows of `period` bars, NaN poisons, divisor N."""
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(period - 1, len(source)):
        window = source[index - period + 1:index + 1]
        if all(value == value for value in window):
            result[index] = statistics.pstdev(window)
    return np.array(result, dtype=np.float64)


def test_calc_std_deviations_is_shared_with_rolling_statistics():
    # The extraction must produce ONE shared function, not a second copy of the math.
    import live_trading_indicators.rolling_statistics as rolling_statistics
    from live_trading_indicators.indicators_set import BollingerBands
    assert BollingerBands.calc_std_deviations is rolling_statistics.calc_std_deviations
    assert legacy_helper() is rolling_statistics.calc_std_deviations


def test_legacy_two_argument_call_still_works_with_both_call_forms():
    helper = legacy_helper()
    values = np.array([10.0, 14.0, 14.0, 10.0], dtype=np.float64)
    positional = helper(values, 2)
    keyworded = helper(values=values, period=2)
    assert isinstance(positional, np.ndarray) and positional.dtype == np.dtype("float64")
    np.testing.assert_array_equal(positional, [math.nan, 2.0, 0.0, 2.0])
    assert positional.shape == (4,)
    np.testing.assert_array_equal(keyworded, positional)


@pytest.mark.parametrize("period", [1, 2, 3, 4])
def test_legacy_helper_on_finite_history_is_pstdev_of_consecutive_windows(period):
    index = np.arange(12, dtype=np.float64)
    values = 60.0 + 9.0 * np.sin(index / 2.3) + (index % 5)
    result = legacy_helper()(values, period)
    expected = pstdev_oracle(values, period)
    assert result.shape == values.shape and result.dtype == np.dtype("float64")
    np.testing.assert_array_equal(np.isnan(result), np.isnan(expected))
    finite = ~np.isnan(expected)
    np.testing.assert_allclose(result[finite], expected[finite], rtol=1e-12, atol=1e-12)
    if period >= 2:
        warmup = np.zeros(len(values), dtype=bool)
        warmup[:period - 1] = True
        np.testing.assert_array_equal(np.isnan(result), warmup)


def test_legacy_helper_propagates_nan_in_every_containing_window():
    # The approved contract row: the old helper on this input gives NaN on every bar.
    result = legacy_helper()(np.array(NAN_GAP_INPUT, dtype=np.float64), 2)
    assert result.shape == (5,) and result.dtype == np.dtype("float64")
    assert np.all(np.isnan(result)), f"NaN must poison every window, got {result!r}"
    np.testing.assert_array_equal(result, pstdev_oracle(NAN_GAP_INPUT, 2))


def test_legacy_helper_recovers_after_two_consecutive_known_values():
    values = np.array(RECOVERY_INPUT, dtype=np.float64)
    result = legacy_helper()(values, 2)
    np.testing.assert_array_equal(np.isnan(result), [1, 1, 1, 1, 1, 0])
    assert result[-1] == 1.0, "recovery must equal statistics.pstdev([14, 16]) == 1.0 exactly"
    assert pstdev_oracle(RECOVERY_INPUT, 2)[-1] == 1.0


def test_legacy_bands_recover_after_two_consecutive_known_values():
    closes = [10.0, math.nan, 14.0, math.nan, 14.0, 16.0, 18.0]
    frame = pd.DataFrame({
        "time": pd.date_range("2024-01-01", periods=len(closes), freq="1min"),
        "open": closes, "high": closes, "low": closes, "close": closes,
        "volume": [1.0, 0.0, 1.0, 0.0, 1.0, 1.0, 1.0],
    })
    pool = lti.Indicators(frame, print_log=False, restore_empty_bars=False)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    assert math.isnan(float(ohlcv.data["close"][1])), "the controlled empty bar must survive restore off"

    out = pool.BollingerBands(period=2, deviation=2)
    up = np.asarray(out.up_line, dtype=np.float64)
    down = np.asarray(out.down_line, dtype=np.float64)
    mid = np.asarray(out.mid_line, dtype=np.float64)
    poisoned = [1, 1, 1, 1, 1, 0, 0]
    np.testing.assert_array_equal(np.isnan(up), poisoned)
    np.testing.assert_array_equal(np.isnan(down), poisoned)
    np.testing.assert_array_equal(np.isnan(mid), poisoned)
    # Recovery: the window [14, 16] gives mid 15, sigma 1, so 2*sigma deviation lands on 17/13.
    assert up[5] == 17.0 and down[5] == 13.0 and mid[5] == 15.0
    assert up[6] == 19.0 and down[6] == 15.0 and mid[6] == 17.0
