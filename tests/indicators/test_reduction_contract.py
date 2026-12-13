"""Independent TASK-007 boundary/history oracles, supplementary to the archive.

These are new checks, outside the frozen original 663 mandatory / 58 deferred
IDs. No expected values come from an LTI calculation. The archive remains the
numerical oracle for all 25 families; these few examples are not a second library.
"""
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooLittleData
from indicators import archive_partition as archive
from support.clock import Clock
from support.source import LocalSource


FAMILIES = frozenset({
    'ADL', 'ADX', 'ATR', 'Aroon', 'Awesome', 'BollingerBands', 'CCI',
    'Chandelier', 'Ichimoku', 'Keltner', 'MA', 'MACD', 'MFI', 'OBV',
    'ParabolicSAR', 'ROC', 'RSI', 'Stochastic', 'Supertrend', 'TEMA',
    'TRIX', 'VWAP', 'VWMA', 'WilliamsR', 'ZigZag',
})
MANIFEST_SHA256 = 'b3f549e39f4d2dd85a8c9f00d957ed0c2efa48339392d5d1481f58ac4a391144'


def frame(closes, *, volume=None, high=None, low=None):
    prices = np.array(closes, dtype=np.float64)
    return pd.DataFrame({
        'time': pd.date_range('2025-01-01', periods=len(prices), freq='1h'),
        'open': prices, 'close': prices,
        'high': prices + 1 if high is None else high,
        'low': prices - 1 if low is None else low,
        'volume': np.ones(len(prices)) if volume is None else volume,
    })


def assert_samples(actual, field, times, values, *, atol=1e-12):
    """No cropping, alignment, relative tolerance, or implicit NaN agreement."""
    wanted = np.array(values, dtype=np.float64)
    result = getattr(actual, field)
    assert wanted.size > 0, 'empty oracle'
    assert result.dtype == np.dtype('float64'), field
    assert actual.time.dtype == np.dtype('datetime64[ms]'), 'time precision'
    np.testing.assert_array_equal(actual.time, np.asarray(times, dtype='datetime64[ms]'))
    assert result.shape == wanted.shape, field
    np.testing.assert_array_equal(np.isnan(result), np.isnan(wanted), err_msg=field)
    np.testing.assert_allclose(result, wanted, rtol=0, atol=atol, equal_nan=True, err_msg=field)


def assert_archive_coverage(cases):
    assert {case['indicator'] for case in cases} == FAMILIES, 'archive family lost'
    assert len(cases) == len({case['id'] for case in cases}) == 304, 'archive case lost'
    assert sum(case['indicator'] == 'ZigZag' for case in cases) == 32, 'mandatory ZigZag lost'


def test_archive_is_frozen_and_all_families_still_mandatory():
    assert sha256(archive.MANIFEST.read_bytes()).hexdigest() == MANIFEST_SHA256
    assert_archive_coverage(archive.MANDATORY_CASES)
    assert len(archive.DEFERRED_CASES) == 58
    assert not {c['id'] for c in archive.DEFERRED_CASES} & {c['id'] for c in archive.MANDATORY_CASES}
    assert Path(lti.__file__).resolve() == archive.ROOT / 'src/live_trading_indicators/__init__.py'


@pytest.mark.parametrize('family', ['RSI', 'ZigZag'])
def test_family_loss_negative_control(family):
    # Exercise the same coverage oracle with a real missing-family inventory.
    damaged = [case for case in archive.MANDATORY_CASES if case['indicator'] != family]
    with pytest.raises(AssertionError, match='archive family lost'):
        assert_archive_coverage(damaged)


@pytest.mark.parametrize('indicator,field', [('SMA', 'sma'), ('EMA', 'ema'), ('VWMA', 'vwma')])
@pytest.mark.parametrize('rows', [2, 3, 4], ids=['before-first', 'first', 'after-first'])
def test_seed_boundary_lengths(indicator, field, rows):
    data = frame([2, 4, 6, 10][:rows])
    calculate = getattr(lti.Indicators(data, print_log=False), indicator)
    if rows < 3:
        with pytest.raises(LTIExceptionTooLittleData):
            calculate(period=3)
    else:
        # First seed (2+4+6)/3=4. Fourth SMA/VWMA=(4+6+10)/3;
        # EMA alpha=1/2 gives (4+10)/2=7.
        fourth = 7 if indicator == 'EMA' else 20 / 3
        assert_samples(calculate(period=3), field, data.time, [np.nan, np.nan, 4, fourth][:rows])


@pytest.mark.parametrize('closes', [[7, 7, 7, 7], [2, 4, 6, 8], [8, 6, 4, 2]],
                         ids=['constant', 'rising', 'falling'])
@pytest.mark.parametrize('indicator,field', [('SMA', 'sma'), ('EMA', 'ema'), ('VWMA', 'vwma')])
def test_minimum_period_is_identity(indicator, field, closes):
    data = frame(closes)
    actual = getattr(lti.Indicators(data, print_log=False), indicator)(period=1)
    assert_samples(actual, field, data.time, closes)


@pytest.mark.parametrize('closes,expected', [([2, 4, 6, 8], 100), ([8, 6, 4, 2], 0)],
                         ids=['rising', 'falling'])
@pytest.mark.parametrize('period', [1, 3])
def test_rsi_first_output_requires_period_price_changes(closes, expected, period):
    data = frame(closes)
    out = lti.Indicators(data, print_log=False).RSI(period=period)
    assert_samples(out, 'rsi', data.time, [np.nan] * period + [expected] * (4 - period))


@pytest.mark.parametrize('period', [1, 3])
def test_flat_equal_extrema_do_not_divide_by_zero(period):
    data = frame([10] * 4, high=[10] * 4, low=[10] * 4, volume=[0] * 4)
    out = lti.Indicators(data, print_log=False).Stochastic(period=period, smooth=1, period_d=1)
    for field in ('oscillator', 'value_k', 'value_d'):
        assert_samples(out, field, data.time, [np.nan] * (period - 1) + [0] * (5 - period))


def test_repeated_extrema_keep_exact_rolling_window():
    data = frame([11, 12, 11, 8, 14], high=[14, 14, 12, 14, 14], low=[8, 8, 10, 8, 8])
    pool = lti.Indicators(data, print_log=False)
    # Rolling range is [8,14] in each full 3-bar window, including ties.
    assert_samples(pool.WilliamsR(period=3), 'williams_r', data.time, [np.nan, np.nan, -50, -100, 0])
    out = pool.Stochastic(period=3, smooth=1, period_d=1)
    for field in ('oscillator', 'value_k', 'value_d'):
        assert_samples(out, field, data.time, [np.nan, np.nan, 50, 0, 100])


def test_zero_volume_is_permitted_when_weighted_window_total_is_positive():
    data = frame([10, 20, 30, 40], volume=[2, 0, 4, 2])
    out = lti.Indicators(data, print_log=False).VWMA(period=2)
    assert_samples(out, 'vwma', data.time, [np.nan, 10, 30, 100 / 3])


def test_obv_zero_volume_and_equal_close_contribute_nothing():
    data = frame([10, 12, 12, 9, 11], volume=[3, 0, 5, 2, 4])
    out = lti.Indicators(data, print_log=False).OBV()
    assert_samples(out, 'obv', data.time, [0, 0, 0, -2, 2])


@pytest.mark.parametrize('closes,volumes', [
    ([1, 2, 3, 4], [1, 2, 3, 4]),
    ([4, 3, 2, 1], [1, 2, 3, 4]),
    ([2, 2, 2, 2], [5, 6, 7, 8]),
    ([3, 1, 1, 5], [4, 0, 9, 2]),
], ids=['rising', 'falling', 'equal-close', 'zero-volume'])
def test_obv_equals_the_independent_cumulative_signed_volume(closes, volumes):
    # Oracle from the definition: zero on the first bar, then the running sum of
    # sign(delta close) x volume of the bar the delta lands on.
    data = frame(closes, volume=volumes)
    wanted = [0.]
    for index in range(1, len(closes)):
        step = (closes[index] > closes[index - 1]) - (closes[index] < closes[index - 1])
        wanted.append(wanted[-1] + step * volumes[index])
    out = lti.Indicators(data, print_log=False).OBV()
    assert_samples(out, 'obv', data.time, wanted)


def test_minimum_roc_preserves_fraction_units_and_first_nan():
    data = frame([2, 4, 2, 2])
    out = lti.Indicators(data, print_log=False).ROC(period=1, ma_period=1)
    for field in ('roc', 'smooth_roc'):
        assert_samples(out, field, data.time, [np.nan, 1, -0.5, 0])


def test_requested_suffix_keeps_recursive_seed_history():
    # Crop at midnight: both original and shortened public inputs have valid
    # full-day start boundaries. The earlier 24 bars still change the EMA.
    data = frame([2] * 22 + [4, 6, 10, 10, 10])
    pool = lti.Indicators(data, print_log=False)
    times = data.time.to_numpy(dtype='datetime64[ms]')
    out = pool.EMA(times[24], times[26], period=3)
    # Previous EMA: 2, then (2+4)/2=3, then (3+6)/2=4.5.
    assert_samples(out, 'ema', data.time[24:], [7.25, 8.625, 9.3125])
    # An arbitrary 3-bar crop would re-seed at 10 and lose the earlier history.
    cropped = lti.Indicators(data.iloc[24:].copy(), print_log=False).EMA(period=3)
    with pytest.raises(AssertionError):
        assert_samples(cropped, 'ema', data.time[24:], [7.25, 8.625, 9.3125])


@pytest.mark.parametrize('damage', ['first-output', 'warmup', 'history'])
def test_boundary_oracle_negative_controls(damage):
    data = frame([2, 4, 6, 10])
    out = lti.Indicators(data, print_log=False).EMA(period=3)
    expected = [np.nan, np.nan, 4, 7]
    assert_samples(out, 'ema', data.time, expected)
    if damage == 'first-output':
        expected[2] = np.nan
    elif damage == 'warmup':
        expected[1] = 3
    else:
        expected = expected[1:]
    with pytest.raises(AssertionError):
        assert_samples(out, 'ema', data.time, expected)


@pytest.mark.parametrize('kind', ['recursive', 'rolling', 'cumulative'])
def test_long_algorithm_classes_have_analytic_oracles(kind):
    n = 4096
    if kind == 'recursive':
        # After a unit impulse at index 3, EMA(period=3) error decays by 1/2.
        data = frame([10, 10, 10, 18] + [10] * (n - 4))
        wanted = np.r_[np.nan, np.nan, 10, 10 + 4 * np.exp2(-np.arange(n - 3, dtype=float))]
        out = lti.Indicators(data, print_log=False).EMA(period=3)
        field = 'ema'
    elif kind == 'rolling':
        data = frame(100 + np.arange(n, dtype=float))
        # Mean of 17 consecutive points on a unit ramp is its middle point.
        wanted = np.r_[np.full(16, np.nan), 100 + np.arange(16, n) - 8]
        out = lti.Indicators(data, print_log=False).SMA(period=17)
        field = 'sma'
    else:
        data = frame(100 + np.arange(n, dtype=float), volume=np.full(n, 3.))
        wanted = 3 * np.arange(n, dtype=float)
        out = lti.Indicators(data, print_log=False).OBV()
        field = 'obv'
    assert_samples(out, field, data.time, wanted)


def test_live_recursive_tail_updates_preserve_history_and_returned_snapshots(monkeypatch, clear_data):
    clock = Clock('2025-01-02T00:20')
    clock.install(monkeypatch)
    history = [(np.datetime64('2025-01-01T00', 'ms') + np.timedelta64(i, 'h'),
                2, 3, 1, 2, 1) for i in range(24)]
    initial_bar = ('2025-01-02T00', 2, 11, 1, 10, 0)
    updated_bar = ('2025-01-02T00', 2, 15, 1, 14, 2)
    next_bar = ('2025-01-02T01', 14, 19, 13, 18, 3)
    source = LocalSource([{('coin', '1h'): history + tail} for tail in
                          ([initial_bar], [updated_bar], [updated_bar, next_bar])],
                         history_start='2025-01-01')
    pool = lti.Indicators(source.install(monkeypatch), '2025-01-01T23',
                          **clear_data, with_incomplete_bar=True, print_log=False)
    with closing(pool.source_data.sql_bars_cache.sl3base):
        times = ['2025-01-01T23', '2025-01-02T00']
        initial = pool.EMA('coin', '1h', period=3)
        assert_samples(initial, 'ema', times, [2, 6])
        source.select(1)
        clock.advance(np.timedelta64(1, 's'))
        changed = pool.EMA('coin', '1h', period=3)
        assert_samples(changed, 'ema', times, [2, 8])
        source.select(2)
        clock.set('2025-01-02T01:20')
        grown = pool.EMA('coin', '1h', period=3)
        assert_samples(grown, 'ema', times + ['2025-01-02T01'], [2, 8, 13])
        assert_samples(initial, 'ema', times, [2, 6])
        assert_samples(changed, 'ema', times, [2, 8])
        assert {r.state for r in source.requests} == {0, 1, 2}
