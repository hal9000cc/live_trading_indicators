"""Compatibility oracle captured on b4d1b38 via module and public result reads.

TASK-035 keeps this historical capture byte-verbatim. The only approved deviations are
the user-ratified incompatible renames: the Supertrend mid series (sumpertrend_mid ->
supertrend_mid) and the OBV output series key (OBV -> obv); they are applied as exact
name mappings inside this test module for those two cases alone. Every other name,
type, order, value and comparator stays strict.
"""
import hashlib
import inspect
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
# Volatility, BBTrend, Ultimate Oscillator, Stochastic RSI, Pivot Points (Traditional)
# and Fibonacci Retracement (TASK-052).
APPROVED_ADDITIONS = ("MOM", "BBW", "StdDev", "DonchianChannels", "CMF", "WMA", "AC", "PPO",
                      "CHOP", "HV", "BBTrend", "UO", "StochRSI", "PivotPoints",
                      "FibonacciRetracement")

# ----------------------------------------------------------------- approved renames
#
# The user approved (2026-11-22) replacing the Supertrend mid series name and (2026-12-13)
# renaming the OBV output series key from `OBV` to `obv`; neither has an alias or an old
# key. The historical JSON stays byte-verbatim, so the exact approved mappings are applied
# here to the expectations of those two cases only. The mappings touch those exact series
# name tokens and nothing else: types, order, structure and every other indicator keep the
# frozen strict comparison.
APPROVED_RENAMES = {'Supertrend': {'sumpertrend_mid': 'supertrend_mid'},
                    'OBV': {'OBV': 'obv'}}


def renamed_token(value, table):
    if isinstance(value, list):
        return [renamed_token(item, table) for item in value]
    if isinstance(value, str):
        return table.get(value, value)
    return value


def expected_case(case):
    expected = BASELINE['cases'][case]
    table = APPROVED_RENAMES.get(case)
    if table is None:
        return expected
    return {kind: renamed_token(value, table) for kind, value in expected.items()}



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
    expected = expected_case(case)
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


# ----------------------------------------------------------------- TASK-035 Supertrend contract
#
# Approved incompatible rename (user decision 2026-11-22): the public keyword `multipler`
# becomes `multiplier` (default 3) and the mid series `sumpertrend_mid` becomes
# `supertrend_mid`. The old keyword must be unknown and there must be no alias or old key,
# while both numeric series keep the base revision's content bar for bar. The numeric
# expectations below are literal pins captured from the PUBLIC Supertrend of the base
# revision ff630c626f330e8536120db015b42bc2f2e7aabb on deterministic candles (capture
# script and receipt: evidence TASK-035-independent-tests-20261123/oracle/). No candidate
# helper is imported to produce an expectation.

SUPER_TREND_BASE = 'ff630c626f330e8536120db015b42bc2f2e7aabb'
SUPER_TREND_BARS = 260
TIME_SHA256 = '40958b321ff201433bd75056f17f301d0b7ebe27b0e95858a692c763f42202b1'
MID_MASK_9 = '75e73bbe515993def382d03e87661fd53a027bfd393d6c956d93fce71b534f8e'
MID_MASK_11 = 'c0513102fca2677c5eebff8c03c33d20054f811be7bd44131c42b50f0ba530e3'

SUPER_TREND_ORACLE = {
    'default': {
        'supertrend': {
            'sha256': '78b7201d6fca3c69f0067096e137874dffbe2a436e0a238ac2459c7bc1055910',
            'nan_count': 9, 'nan_mask_sha256': MID_MASK_9, 'first_finite_index': 9,
            'checkpoints': {'10': '103.33459099734188', '64': '88.50947298230977',
                            '128': '102.67930780235186', '199': '107.07529107266316',
                            '259': '94.27153164184699'},
        },
        'supertrend_mid': {
            'sha256': '3f4986aa44f508b93329185a4bc5883814b527a6dcd7a9e5cfa5db6606d9f8d4',
            'nan_count': 9, 'nan_mask_sha256': MID_MASK_9, 'first_finite_index': 9,
            'checkpoints': {'10': '117.00775385370764', '64': '102.5902743830616',
                            '128': '116.74481774006506', '199': '93.37514704966189',
                            '259': '95.54693339780684'},
        },
    },
    'multiplier_2.0': {
        'supertrend': {
            'sha256': 'c1cf2759421bd7f9efc6c697fd46dce817b1e269e0d2c4fdc49c41edbe3c2565',
            'nan_count': 9, 'nan_mask_sha256': MID_MASK_9, 'first_finite_index': 9,
            'checkpoints': {'10': '107.8923119494638', '64': '93.20307344922705',
                            '128': '107.36781111492293', '199': '102.5085763983294',
                            '259': '104.86509581518854'},
        },
        'supertrend_mid': {
            'sha256': '3f4986aa44f508b93329185a4bc5883814b527a6dcd7a9e5cfa5db6606d9f8d4',
            'nan_count': 9, 'nan_mask_sha256': MID_MASK_9, 'first_finite_index': 9,
            'checkpoints': {'10': '117.00775385370764', '64': '102.5902743830616',
                            '128': '116.74481774006506', '199': '93.37514704966189',
                            '259': '95.54693339780684'},
        },
    },
    'positional_12_4.0': {
        'supertrend': {
            'sha256': '0ac680bc92064f1d83bd7663b66eadfcae9d0ac2a337377159f8f8b3c57a1148',
            'nan_count': 11, 'nan_mask_sha256': MID_MASK_11, 'first_finite_index': 11,
            'checkpoints': {'10': 'nan', '64': '104.79076450833817', '128': '98.02917974063092',
                            '199': '111.69188988737139', '259': '89.64188527146462'},
        },
        'supertrend_mid': {
            'sha256': '4ef8a9d812ff2bb29182e6afeee9921a4e90ab815e7db8e39632887a001c50bd',
            'nan_count': 11, 'nan_mask_sha256': MID_MASK_11, 'first_finite_index': 11,
            'checkpoints': {'10': 'nan', '64': '102.5902743830616', '128': '116.74481774006506',
                            '199': '93.37514704966189', '259': '95.54693339780684'},
        },
    },
}

EXPECTED_SUPER_TREND_DATA_KEYS = {'time', 'supertrend', 'supertrend_mid', 'parameters',
                                  'output_series', 'indicators', 'name', 'symbol',
                                  'timeframe', 'source', 'allowed_nan'}


def supertrend_frame():
    hours = np.arange(SUPER_TREND_BARS)
    base = 100 + 12 * np.sin(hours / 9) + 7 * np.cos(hours / 23)
    close = base + np.sin(hours / 3)
    return pd.DataFrame({
        'time': np.datetime64('2024-01-01', 'ms') + hours * np.timedelta64(1, 'h'),
        'open': base, 'high': np.maximum(base, close) + 2,
        'low': np.minimum(base, close) - 2, 'close': close,
        'volume': (hours % 17 + 1).astype(float),
    })


def supertrend_pool():
    return lti.Indicators(supertrend_frame(), print_log=False)


def series_digest(values):
    return hashlib.sha256(np.ascontiguousarray(values).tobytes()).hexdigest()


def assert_series_pin(values, pin, label):
    values = np.asarray(values)
    assert values.dtype == np.dtype('float64') and values.shape == (SUPER_TREND_BARS,), label
    assert series_digest(values) == pin['sha256'], f'{label}: bytes differ from {SUPER_TREND_BASE}'
    mask = np.isnan(values)
    assert int(mask.sum()) == pin['nan_count'], f'{label}: NaN count changed'
    assert series_digest(mask.astype(np.uint8)) == pin['nan_mask_sha256'], f'{label}: NaN mask'
    assert int(mask.argmin()) == pin['first_finite_index'], f'{label}: first finite bar moved'
    for index, expected in pin['checkpoints'].items():
        assert repr(float(values[int(index)])) == expected, f'{label} @ bar {index}'


def assert_time_pin(times):
    times = np.asarray(times)
    assert str(times.dtype) == 'datetime64[ms]' and times.shape == (SUPER_TREND_BARS,)
    assert series_digest(times.astype('datetime64[ms]').astype(np.int64)) == TIME_SHA256
    assert str(times[0]) == '2024-01-01T00:00:00.000' and str(times[-1]) == '2024-01-11T19:00:00.000'


def test_supertrend_default_result_exposes_exactly_the_new_names():
    out = supertrend_pool().Supertrend()
    assert set(out.data) == EXPECTED_SUPER_TREND_DATA_KEYS
    assert out.parameters == {'period': 10, 'multiplier': 3, 'ma_type': 'mma'}
    assert out.supertrend is out.data['supertrend']
    assert out.supertrend_mid is out.data['supertrend_mid']
    with pytest.raises(KeyError):
        out.sumpertrend_mid


def test_supertrend_retired_keyword_is_rejected_as_unknown():
    with pytest.raises(TypeError, match='multipler'):
        supertrend_pool().Supertrend(multipler=2.0)


def test_supertrend_module_keeps_positional_period_multiplier_order():
    module = import_module('live_trading_indicators.indicators_set.Supertrend')
    names = list(inspect.signature(module.get_indicator_out).parameters)
    assert names == ['indicators', 'symbol', 'timeframe', 'out_for_grow',
                     'period', 'multiplier', 'ma_type']
    pool = supertrend_pool()
    out = module.get_indicator_out(pool, None, pool.offline_timeframe, None, 12, 4.0, 'mma')
    assert out.parameters == {'period': 12, 'multiplier': 4.0, 'ma_type': 'mma'}


def test_supertrend_output_series_exact_names_order_and_types():
    module = import_module('live_trading_indicators.indicators_set.Supertrend')
    expected = (
        {'name': 'supertrend', 'type': 'price', 'range': None},
        {'name': 'supertrend_mid', 'type': 'price', 'range': None},
    )
    assert typed(module.OUTPUT_SERIES) == typed(expected)
    out = supertrend_pool().Supertrend(multiplier=2.0)
    assert out.parameters == {'period': 10, 'multiplier': 2.0, 'ma_type': 'mma'}
    for result in (out, out[:5], out.copy()):
        assert typed(result.data['output_series']) == typed(expected)


def test_supertrend_retired_series_name_absent_from_result_slice_copy_and_parameters():
    out = supertrend_pool().Supertrend()
    assert 'sumpertrend_mid' not in json.dumps(out.parameters)
    for result in (out, out[:5], out.copy()):
        assert 'sumpertrend_mid' not in result.data
        assert 'sumpertrend_mid' not in json.dumps(typed(result.data['output_series']))


@pytest.mark.parametrize('variant', ['default', 'multiplier_2.0', 'positional_12_4.0'])
def test_supertrend_numeric_series_match_the_base_revision_oracle(variant):
    pool = supertrend_pool()
    if variant == 'default':
        out = pool.Supertrend()
    elif variant == 'multiplier_2.0':
        out = pool.Supertrend(multiplier=2.0)
    else:
        module = import_module('live_trading_indicators.indicators_set.Supertrend')
        out = module.get_indicator_out(pool, None, pool.offline_timeframe, None, 12, 4.0, 'mma')
    for name, pin in SUPER_TREND_ORACLE[variant].items():
        assert_series_pin(out.data[name], pin, f'{variant}/{name}')
    assert_time_pin(out.time)


# -------------------------------------------------------------------- OBV renamed output series
#
# The owner approved (2026-12-13) renaming the single OBV output series key from `OBV` to
# `obv`. The indicator stays `OBV` in the catalog, the formula and the numeric content are
# unchanged (the frozen archive case keeps them pinned), and the old key is gone without an
# alias. The expectations below come from the approved contract text, not from any
# implementation.

def test_obv_default_result_exposes_exactly_the_renamed_key(regular_pool):
    out = regular_pool.OBV()
    assert out.parameters == {}
    assert out.obv is out.data['obv']
    with pytest.raises(KeyError):
        out.OBV


def test_obv_retired_series_key_absent_from_result_slice_and_copy(regular_pool):
    out = regular_pool.OBV()
    for result in (out, out[:5], out.copy()):
        assert 'OBV' not in result.data
        assert set(result.data_keys()) == {'time', 'obv'}
        assert result.data['output_series'] == ({'name': 'obv', 'type': 'none', 'range': None},)
