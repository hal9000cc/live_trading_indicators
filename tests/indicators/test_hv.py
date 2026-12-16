"""Independent TASK-047 Historical Volatility (HV) checks written from the approved contract only.

Two heterogeneous sources back every number:

* hand-fixed contract vectors from the specification with an explicit NaN mask;
* an independent pure-Python scalar oracle: ``math.log`` over adjacent close pairs and
  ``statistics.pstdev`` (exact rational arithmetic in the stdlib) over the last ``period``
  known log returns, scaled by ``100 * sqrt(bars_per_year)``. LTI, NumPy and any vectorized
  window of the implementation are never used as an expected value.

On the approved base ``8f3a087`` the HV module does not exist, so every HV-dependent check is
RED with ``LTIExceptionIndicatorNotFound`` (catalog checks fail on the strict catalog), while
the oracle, fixture and negative-control checks stay GREEN; that split is recorded in the task
evidence. The public OHLCV provably passes zero, negative and NaN closes through unchanged
(see the controls below), so every forbidden-price case is judged through the public API:
no private numerical helper is needed or contacted.

Float64 tolerances cover the last-ulp difference between the exact rational stdlib result and
a compensated or two-pass kernel, and between ``log(cur/prev)`` and ``log(cur) - log(prev)``
(about one ulp). The equal-return zero and the ``sqrt(4) == 2`` doubling are exact IEEE
identities and are asserted bit-exactly. The negative controls below pin down that algorithmic
substitutions (ddof=1, prices as returns, double percent, returns across a gap) stay many
orders of magnitude outside these tolerances.
"""
import importlib
import inspect
import math
import re
import statistics
import warnings
from types import ModuleType

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource

SYMBOL = 'hv/test'
START = '2024-01-01'
MINUTE = np.timedelta64(1, 'm')
BARS_PER_DAY = 1440

# ------------------------------------------------------------------------------- oracle

def pair_return(prev, cur):
    """The spec rule: ln of the close ratio; unknown or non-positive close gives NaN.

    The algebraic log-difference fallback is used only when the ratio itself is not a positive
    finite double while the true log return is representable; on normal inputs the result is
    the literal ``math.log(cur / prev)`` of the contract text.
    """
    prev, cur = float(prev), float(cur)
    if not (prev == prev and cur == cur):
        return math.nan
    if not (math.isfinite(prev) and math.isfinite(cur)):
        return math.nan
    if prev <= 0.0 or cur <= 0.0:
        return math.nan
    ratio = cur / prev
    if ratio > 0.0 and math.isfinite(ratio):
        return math.log(ratio)
    return math.log(cur) - math.log(prev)


def log_returns(closes):
    """Adjacent pairs formed BEFORE any filtering: index 0 is NaN, a bad pair never crosses."""
    source = [float(value) for value in closes]
    return [math.nan] + [pair_return(source[index - 1], source[index])
                         for index in range(1, len(source))]


def hv_oracle(closes, period, bars_per_year):
    """Independent reference: pstdev of the last `period` known log returns, divisor N.

    Fewer than `period` known returns give NaN; a NaN return after warmup keeps the previous
    full window (carry); `hv = 100 * std * sqrt(bars_per_year)`.
    """
    returns = log_returns(closes)
    scale = 100.0 * math.sqrt(float(bars_per_year))
    result = [math.nan] * len(returns)
    for index in range(len(returns)):
        window = []
        for position in range(index, -1, -1):
            value = returns[position]
            if value == value:
                window.append(value)
                if len(window) == period:
                    break
        if len(window) == period:
            result[index] = scale * statistics.pstdev(window)
    return np.array(result, dtype=np.float64)


# The 365-day 24/7 year divided by the bar duration in the same units; calendar rows are the
# fixed contract numbers, independent of the loaded history length.
AUTO_FACTORS = {'1m': 365 * 24 * 60, '15m': 365 * 24 * 4, '1h': 365 * 24, '4h': 365 * 6,
                '1d': 365, '1w': 365 / 7.0}
CALENDAR_FACTORS = {'1M': 12, '3M': 4, '1Y': 1}

# The verbatim acceptance vectors.
CLOSE_CONTRACT = (100.0, 110.0, 100.0)
CLOSE_EQUAL_RETURNS = (100.0, 110.0, 121.0)
HV_CONTRACT_F1 = 100.0 * abs(math.log(110.0 / 100.0))


def price_std_variant(closes, period, bars_per_year):
    """Known-wrong control: std of prices instead of log returns (the main contract risk)."""
    source = [float(value) for value in closes]
    scale = 100.0 * math.sqrt(float(bars_per_year))
    result = [math.nan] * len(source)
    for index in range(period - 1, len(source)):
        result[index] = scale * statistics.pstdev(source[index - period + 1:index + 1])
    return np.array(result, dtype=np.float64)


def sample_std_variant(closes, period, bars_per_year):
    """Known-wrong control: divisor N-1 (statistics.stdev) instead of the contract divisor N."""
    source = [float(value) for value in closes]
    scale = 100.0 * math.sqrt(float(bars_per_year))
    returns = log_returns(source)
    result = [math.nan] * len(source)
    for index in range(len(source)):
        window = [returns[position] for position in range(index, -1, -1)
                  if returns[position] == returns[position]][:period]
        if len(window) == period and period >= 2:
            result[index] = scale * statistics.stdev(window)
    return np.array(result, dtype=np.float64)


def crossing_gap_variant(closes, period, bars_per_year):
    """Known-wrong control: returns computed across unknown/non-positive closes."""
    source = [float(value) for value in closes]
    known = [index for index, value in enumerate(source)
             if value == value and value > 0.0 and math.isfinite(value)]
    scale = 100.0 * math.sqrt(float(bars_per_year))
    result = [math.nan] * len(source)
    for index in range(len(source)):
        up_to = [position for position in known if position <= index][-period - 1:]
        window = [math.log(source[up_to[item + 1]] / source[up_to[item]])
                  for item in range(len(up_to) - 1)][-period:]
        if len(window) == period:
            result[index] = scale * statistics.pstdev(window)
    return np.array(result, dtype=np.float64)


# --------------------------------------------------------------------- comparison helpers

def vector_problems(actual, expected):
    """Exact comparison of dtype, shape, NaN mask and bit-identical finite values."""
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    problems = []
    if actual.dtype != np.dtype('float64'):
        problems.append(f'dtype={actual.dtype} expected float64')
    if actual.shape != expected.shape:
        problems.append(f'shape={actual.shape} expected {expected.shape}')
        return problems
    actual_nan = np.isnan(actual)
    expected_nan = np.isnan(expected)
    if not np.array_equal(actual_nan, expected_nan):
        first = int(np.flatnonzero(actual_nan != expected_nan)[0])
        problems.append(f'nan_mask index={first} actual_nan={bool(actual_nan[first])} '
                        f'expected_nan={bool(expected_nan[first])}')
    both = ~actual_nan & ~expected_nan
    if not np.array_equal(actual[both], expected[both]):
        position = int(np.flatnonzero(actual[both] != expected[both])[0])
        problems.append(f'value index={position} actual={actual[both][position]!r} '
                        f'expected={expected[both][position]!r}')
    return problems


def close_problems(actual, expected, *, rtol=1e-9, atol=1e-12):
    """dtype/shape/NaN mask stay exact; finite values may differ inside float64 tolerance."""
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    if actual.dtype != np.dtype('float64'):
        return [f'dtype={actual.dtype} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    actual_nan = np.isnan(actual)
    expected_nan = np.isnan(expected)
    if not np.array_equal(actual_nan, expected_nan):
        first = int(np.flatnonzero(actual_nan != expected_nan)[0])
        return [f'nan_mask index={first} actual_nan={bool(actual_nan[first])} '
                f'expected_nan={bool(expected_nan[first])}']
    both = ~actual_nan
    if not both.any():
        return []
    delta = np.abs(actual[both] - expected[both])
    limit = atol + rtol * np.abs(expected[both])
    bad = delta > limit
    if bad.any():
        position = int(np.flatnonzero(both)[np.flatnonzero(bad)[0]])
        return [f'value index={position} actual={actual[position]!r} expected={expected[position]!r} '
                f'delta={delta[bad][0]!r} exceeds rtol={rtol!r} atol={atol!r}']
    return []


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


# -------------------------------------------------------------------------------- fixtures

def make_frame(closes=None, *, count=None, freq='1min', nan_at=(), factor=1.0, flat=False):
    """Deterministic valid OHLCV on one timeframe grid; ``nan_at`` writes controlled empty bars."""
    if closes is None:
        index = np.arange(count, dtype=np.float64)
        closes = (100.0 + ((index * 7) % 23) - 0.5 * index) * factor
    else:
        closes = np.asarray(closes, dtype=np.float64) * factor
    length = closes.size
    if flat:
        open_ = closes.copy()
        high = closes.copy()
        low = closes.copy()
    else:
        open_ = closes + 0.5
        high = np.maximum(open_, closes) + 1.0
        low = np.maximum(np.minimum(open_, closes) - 1.0, 0.25)
    volume = 1.0 + (np.arange(length, dtype=np.float64) % 37.0)
    frame = pd.DataFrame({
        'time': pd.date_range(START, periods=length, freq=freq),
        'open': open_, 'high': high, 'low': low, 'close': closes, 'volume': volume,
    })
    for index in nan_at:
        frame.loc[index, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[index, 'volume'] = 0.0
    return frame


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def column_of(ohlcv, field='close'):
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def offline_ohlcv(pool):
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def ohlcv_view(pool):
    """The table HV may read: axis and close EXACTLY as the public OHLCV exposes them.

    On some coarse grids (e.g. 7D weekly) the pre-existing framework offline OHLCV trims
    the newest bars; that behavior predates HV on base 8f3a087 (evidence:
    baseline-weekly-ohlcv-trim-probe.txt). HV must stay on the OHLCV row it was given,
    so the weekly expectations below are pinned to the exposed table, not to the raw frame.
    """
    ohlcv = offline_ohlcv(pool)
    return time_of(ohlcv), column_of(ohlcv)


# ---------------------------------------------------------------- result-wide assertions

_MISSING = object()


def check_hv(result, expected, *, pool, label, time_axis, period=_MISSING,
             bars_per_year=_MISSING, rtol=1e-9, atol=1e-12):
    """One entry point so every HV test pins values, mask, dtype, axis, owner and parameters."""
    problems = close_problems(result.hv, expected, rtol=rtol, atol=atol)
    if result.hv.dtype != np.dtype('float64'):
        problems.append(f'hv dtype={result.hv.dtype} expected float64')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append('the result time axis differs from the OHLCV axis')
    owner = result.data['indicators']
    if owner() is not pool:
        problems.append('data[indicators] does not resolve to the owning pool')
    parameters = dict(result.parameters or {})
    if period is not _MISSING:
        if parameters.get('period') != period:
            problems.append(f'parameters period={parameters.get("period")!r} expected {period!r}')
        if type(parameters.get('period')) is not int:
            problems.append(f'parameters period type={type(parameters.get("period")).__name__} '
                            f'expected exactly int')
    if bars_per_year is not _MISSING:
        stored = parameters.get('bars_per_year', _MISSING)
        if bars_per_year is None:
            if stored is not None:
                problems.append(f'parameters bars_per_year={stored!r} expected None')
        elif (stored is _MISSING or isinstance(stored, bool)
              or not isinstance(stored, (int, float)) or float(stored) != float(bars_per_year)):
            problems.append(f'parameters bars_per_year={stored!r} expected {bars_per_year!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def assert_hv_oracle(result, closes, period, factor, *, pool, label, time_axis,
                     bars_per_year=_MISSING, **kwargs):
    """Compare one HV result against the scalar oracle computed for the given factor."""
    check_hv(result, hv_oracle(closes, period, factor), pool=pool, label=label,
             time_axis=time_axis, period=period, bars_per_year=bars_per_year, **kwargs)


# ------------------------------------------------------------------- HV-free oracle controls

def test_scalar_oracle_reproduces_the_contract_vectors():
    """The expected rows exist independently of any implementation (spec section 'Приёмка')."""
    expected = hv_oracle(CLOSE_CONTRACT, 2, 1)
    np.testing.assert_array_equal(np.isnan(expected), [True, True, False])
    assert expected[2] == pytest.approx(9.531018, abs=1e-6)
    assert expected[2] == pytest.approx(HV_CONTRACT_F1, rel=1e-15)
    # bars_per_year=4 multiplies by sqrt(4) == 2, an exact IEEE doubling.
    assert hv_oracle(CLOSE_CONTRACT, 2, 4)[2] == 2.0 * expected[2]
    # Equal log returns: zero spread bit-exactly (both log orders agree on this triple).
    zero = hv_oracle(CLOSE_EQUAL_RETURNS, 2, 1)
    np.testing.assert_array_equal(np.isnan(zero), [True, True, False])
    assert zero[2] == 0.0
    # period=1: zero from the first known return; short history: everything NaN.
    np.testing.assert_array_equal(hv_oracle(CLOSE_EQUAL_RETURNS, 1, 1), [np.nan, 0.0, 0.0])
    assert np.all(np.isnan(hv_oracle(CLOSE_EQUAL_RETURNS, 3, 1))), 'two returns < period 3'
    # Default window: 10 returns need 11 candles on a clean history.
    closes = [100.0 + index for index in range(13)]
    first_finite = int(np.flatnonzero(np.isfinite(hv_oracle(closes, 10, 1)))[0])
    assert first_finite == 10, 'the default value must appear on the 11th candle'
    # A NaN return after warmup keeps the window and the answer.
    gap = hv_oracle((100.0, 110.0, 121.0, math.nan, 133.0), 2, 1)
    assert gap[2] == 0.0 and gap[3] == gap[2] and gap[4] == gap[2]
    # A zero bar kills both adjacent pairs: one known return never completes period=2.
    assert np.all(np.isnan(hv_oracle((100.0, 110.0, 0.0, 121.0), 2, 1)))


def test_oracle_pair_rule_is_adjacent_pairs_only():
    """No return may cross an unknown or non-positive close; the pair itself decides."""
    assert math.isnan(pair_return(100.0, math.nan))
    assert math.isnan(pair_return(math.nan, 100.0))
    assert math.isnan(pair_return(100.0, 0.0))
    assert math.isnan(pair_return(0.0, 100.0))
    assert math.isnan(pair_return(100.0, -5.0))
    assert math.isnan(pair_return(math.inf, 100.0))
    assert math.isnan(pair_return(math.nan, math.nan))
    # (100, 0), (0, 110) and (110, 121): only the third pair is known.
    returns = log_returns([100.0, 0.0, 110.0, 121.0])
    assert np.isnan(returns[:3]).all()
    assert returns[3] == pytest.approx(math.log(121.0 / 110.0))
    # A representable log return is not lost when the ratio leaves the double range.
    extreme = log_returns([1.0, 1e308, 1e-308, 5.0])
    assert extreme[1] == pytest.approx(math.log(1e308), rel=1e-15)
    assert math.isfinite(extreme[2]) and extreme[2] < 0.0
    assert extreme[2] == pytest.approx(math.log(1e-308) - math.log(1e308), rel=1e-15)
    assert np.isfinite(hv_oracle([1.0, 1e308, 1e-308, 5.0], 2, 1)[2:]).all()


def test_oracle_scale_invariance_and_stdlib_identity():
    """Scaling all closes by a positive constant keeps log returns (and hv) unchanged."""
    closes = [100.0, 108.0, 102.0, 115.0, 97.0, 121.0]
    base = hv_oracle(closes, 2, 4)
    assert vector_problems(hv_oracle([3.0 * value for value in closes], 2, 4), base) == []
    assert vector_problems(hv_oracle([8.0 * value for value in closes], 2, 4), base) == []
    # The oracle row equals 100 * sqrt(f) * statistics.pstdev over the collected returns.
    window = [math.log(97.0 / 115.0), math.log(121.0 / 97.0)]
    expected = 100.0 * math.sqrt(252.0) * statistics.pstdev(window)
    assert hv_oracle(closes, 2, 252)[-1] == pytest.approx(expected, rel=1e-15)
    # period=1 variance is zero on every timeframe factor.
    for factor in (1, 365, 8760, 365 / 7.0):
        assert hv_oracle(closes, 1, factor)[-1] == 0.0


def test_negative_controls_differ_from_the_contract_vector():
    """The wrong algorithms the contract calls risky must be distinguishable, on purpose."""
    expected = hv_oracle(CLOSE_CONTRACT, 2, 1)
    assert close_problems(price_std_variant(CLOSE_CONTRACT, 2, 1), expected), \
        'price-as-return slipped through'
    sparse = CLOSE_EQUAL_RETURNS + (140.0,)
    assert close_problems(sample_std_variant(sparse, 3, 1), hv_oracle(sparse, 3, 1)), \
        'ddof=1 slipped through on a three-window'
    assert close_problems(100.0 * expected, expected), 'a double percent conversion slipped through'
    with_gap = [100.0, math.nan, 110.0, 121.0]
    assert close_problems(crossing_gap_variant(with_gap, 2, 1), hv_oracle(with_gap, 2, 1)), \
        'returns across a gap slipped through'


def test_comparison_helpers_detect_dtype_shape_and_mask_changes():
    closes = [100.0, 110.0, 105.0, 112.0, 99.0]
    expected = hv_oracle(closes, 2, 1)
    assert vector_problems(expected.astype(np.float32), expected)
    assert vector_problems(expected[:-1], expected)
    assert vector_problems(expected.tolist(), expected)
    poisoned = expected.copy()
    poisoned[0] = 0.0
    assert vector_problems(poisoned, expected)
    assert close_problems(poisoned, expected)
    assert not vector_problems(expected.copy(), expected)
    assert not close_problems(expected.copy(), expected)


# -------------------------------------------------------------------- base data-path proofs

@pytest.mark.parametrize('tf, freq', [('1m', '1min'), ('15m', '15min'), ('1h', '1h'),
                                      ('4h', '4h'), ('1d', '1D'), ('1w', '7D')])
def test_offline_frames_infer_the_expected_timeframe(tf, freq):
    """Harness control (no HV): the grids below really carry the intended bar durations."""
    frame = make_frame(count=6, freq=freq)
    pool = offline_pool(frame)
    assert str(pool.offline_timeframe) == tf


@pytest.mark.parametrize('closes, restore', [
    pytest.param([100.0, 0.0, 110.0, 121.0], True, id='zero-close'),
    pytest.param([100.0, -5.0, 110.0], True, id='negative-close'),
    pytest.param([100.0, math.nan, 110.0], False, id='nan-close-restore-off'),
])
def test_public_ohlcv_passes_forbidden_closes_through_unchanged(closes, restore):
    """Honest proof (no HV): forbidden closes are NOT normalized by the public OHLCV.

    Therefore every zero/negative/NaN case below is judged through the public HV API on the
    raw column; no private numerical helper is needed or contacted.
    """
    frame = make_frame(closes=closes)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame, restore_empty_bars=restore)
    close = column_of(offline_ohlcv(pool))
    wanted = np.asarray(closes, dtype=np.float64)
    np.testing.assert_array_equal(np.isnan(close), np.isnan(wanted))
    np.testing.assert_array_equal(close[~np.isnan(close)], wanted[~np.isnan(wanted)])
    pd.testing.assert_frame_equal(frame, untouched)


# ------------------------------------------------------------------------ manual HV vectors

@pytest.mark.parametrize('bars, expected_last, doubling', [
    pytest.param(1, HV_CONTRACT_F1, False, id='factor-1'),
    pytest.param(4, 2.0 * HV_CONTRACT_F1, True, id='factor-4-doubles'),
])
def test_manual_contract_vector_close_100_110_100(bars, expected_last, doubling):
    frame = make_frame(closes=CLOSE_CONTRACT)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.HV(period=2, bars_per_year=bars)
    wanted = np.array([np.nan, np.nan, expected_last], dtype=np.float64)
    check_hv(result, wanted, pool=pool, label=f'contract f={bars}',
             time_axis=time_of(frame), period=2, bars_per_year=bars)
    if doubling:
        one = pool.HV(period=2, bars_per_year=1).hv
        assert result.hv[2] == 2.0 * one[2], 'sqrt(4) must double the same production number exactly'
    pd.testing.assert_frame_equal(frame, untouched)


def test_equal_log_returns_give_bit_exact_zero():
    frame = make_frame(closes=CLOSE_EQUAL_RETURNS)
    pool = offline_pool(frame)
    result = pool.HV(period=2, bars_per_year=1)
    check_hv(result, np.array([np.nan, np.nan, 0.0]), pool=pool, label='equal returns',
             time_axis=time_of(frame), period=2, bars_per_year=1)
    assert result.hv[2] == 0.0, 'the spread of equal log returns is zero with float64 accuracy'


def test_period_one_is_zero_from_the_first_known_return():
    closes = (100.0, 110.0, 121.0, 110.0, 121.0)
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    result = pool.HV(period=1, bars_per_year=8760)
    check_hv(result, np.array([np.nan] + [0.0] * 4), pool=pool, label='period=1',
             time_axis=time_of(frame), period=1, bars_per_year=8760)


def test_short_history_is_all_nan_with_full_metadata():
    closes = [100.0 + index for index in range(10)]  # nine returns < 10
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    result = pool.HV(period=10, bars_per_year=1)
    check_hv(result, np.full(10, np.nan), pool=pool, label='short history',
             time_axis=time_of(frame), period=10, bars_per_year=1)
    assert len(result) == 10


def test_default_period_is_10_and_first_value_lands_on_the_11th_candle():
    frame = make_frame(count=13)
    pool = offline_pool(frame)
    default = pool.HV()
    close = column_of(offline_ohlcv(pool))
    assert int(np.flatnonzero(np.isfinite(default.hv))[0]) == 10, \
        'the default window 10 must complete on candle 11'
    assert_hv_oracle(default, close, 10, AUTO_FACTORS['1m'], pool=pool, label='defaults',
                     time_axis=time_of(frame), bars_per_year=None)
    explicit = pool.HV(period=10, bars_per_year=AUTO_FACTORS['1m'])
    assert not close_problems(explicit.hv, default.hv), 'default auto factor != 525600 for 1m'


def test_constant_close_is_zero_after_warmup():
    closes = [50.0] * 15
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    result = pool.HV(period=10, bars_per_year=8760)
    expected = np.concatenate([np.full(10, np.nan), np.zeros(5)])
    check_hv(result, expected, pool=pool, label='constant',
             time_axis=time_of(frame), period=10, bars_per_year=8760)
    assert (result.hv[10:] == 0.0).all(), 'constant prices must be exactly zero'


@pytest.mark.parametrize('scale', [2.0, 0.25, 3.5], ids=['2', 'quarter', '3.5'])
def test_scaling_all_closes_keeps_hv(scale):
    closes = [100.0, 108.0, 102.0, 115.0, 97.0, 121.0, 118.0]
    base = offline_pool(make_frame(closes=closes)).HV(period=2, bars_per_year=365)
    pool = offline_pool(make_frame(closes=[scale * value for value in closes]))
    scaled = pool.HV(period=2, bars_per_year=365)
    problems = close_problems(scaled.hv, base.hv, rtol=1e-12, atol=1e-12)
    assert not problems, f'scale={scale}: ' + '; '.join(problems)


@pytest.mark.parametrize('period, finite_count', [
    pytest.param(4, 2, id='n-2'),
    pytest.param(5, 1, id='n-1'),
    pytest.param(6, 0, id='n'),
    pytest.param(7, 0, id='n+1'),
    pytest.param(60, 0, id='huge'),
])
def test_period_relative_to_history_length(period, finite_count):
    closes = [100.0 + index for index in range(6)]  # five known returns
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    result = pool.HV(period=period, bars_per_year=1)
    assert_hv_oracle(result, closes, period, 1, pool=pool, label=f'period={period} of 6',
                     time_axis=time_of(frame), bars_per_year=1)
    assert int(np.isfinite(result.hv).sum()) == finite_count


# --------------------------------------------- forbidden prices through the public OHLCV path

def test_zero_close_kills_both_adjacent_returns_no_crossing():
    closes = [100.0, 0.0, 110.0, 121.0]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    np.testing.assert_array_equal(column_of(offline_ohlcv(pool)), np.asarray(closes))
    two = pool.HV(period=2, bars_per_year=1)
    check_hv(two, np.full(4, np.nan), pool=pool, label='zero p2',
             time_axis=time_of(frame), period=2, bars_per_year=1)
    one = pool.HV(period=1, bars_per_year=1)
    check_hv(one, np.array([np.nan, np.nan, np.nan, 0.0]), pool=pool, label='zero p1',
             time_axis=time_of(frame), period=1, bars_per_year=1)


def test_negative_close_is_an_unknown_pair_member():
    closes = [100.0, -5.0, 110.0, 121.0]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    np.testing.assert_array_equal(column_of(offline_ohlcv(pool)), np.asarray(closes))
    result = pool.HV(period=1, bars_per_year=1)
    check_hv(result, np.array([np.nan, np.nan, np.nan, 0.0]), pool=pool, label='negative p1',
             time_axis=time_of(frame), period=1, bars_per_year=1)
    assert np.all(np.isnan(pool.HV(period=2, bars_per_year=1).hv))


def test_nan_close_after_warmup_carries_the_last_full_window():
    closes = [100.0, 110.0, 121.0, math.nan, 133.0]
    frame = make_frame(closes=closes, nan_at=(3,))
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    assert math.isnan(float(ohlcv.data['close'][3])), 'the controlled empty bar must survive'
    result = pool.HV(period=2, bars_per_year=1)
    assert_hv_oracle(result, closes, 2, 1, pool=pool, label='nan carry',
                     time_axis=time_of(frame), bars_per_year=1)
    assert result.hv[2] == 0.0
    assert result.hv[3] == result.hv[2], 'a NaN return keeps window and result after warmup'
    assert result.hv[4] == result.hv[2], 'both bars around the NaN stay without a new return'


def test_carry_and_recover_around_a_zero_after_warmup():
    closes = [100.0, 110.0, 121.0, 0.0, 110.0, 121.0, 133.1]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    result = pool.HV(period=2, bars_per_year=1)
    assert_hv_oracle(result, closes, 2, 1, pool=pool, label='zero carry',
                     time_axis=time_of(frame), bars_per_year=1)
    np.testing.assert_array_equal(np.isnan(result.hv), [1, 1, 0, 0, 0, 0, 0])
    assert result.hv[3] == result.hv[2] == 0.0, 'the zero pair keeps the completed window'
    assert result.hv[4] == result.hv[3], 'the pair after the zero is also unknown'
    assert result.hv[6] == pytest.approx(
        100.0 * statistics.pstdev([math.log(121.0 / 110.0), math.log(133.1 / 121.0)]), rel=1e-9)


def test_leading_and_interior_nan_extend_the_warmup():
    closes = [math.nan, math.nan, 100.0, 110.0, 121.0, math.nan]
    frame = make_frame(closes=closes, nan_at=(0, 1, 5))
    pool = offline_pool(frame, restore_empty_bars=False)
    result = pool.HV(period=2, bars_per_year=1)
    assert_hv_oracle(result, closes, 2, 1, pool=pool, label='sparse',
                     time_axis=time_of(frame), bars_per_year=1)
    # The first known return is at index 3 (100->110); the window completes only at index 4.
    np.testing.assert_array_equal(np.isnan(result.hv), [1, 1, 1, 1, 0, 0])
    assert result.hv[5] == result.hv[4], 'the trailing NaN carries the completed window'


def test_extreme_scale_log_returns_are_not_lost_by_intermediate_division():
    closes = [1.0, 1e308, 1e-308, 5.0, 7.5]
    err_before = dict(np.geterr())
    frame = make_frame(closes=closes, flat=True)
    pool = offline_pool(frame)
    result = pool.HV(period=2, bars_per_year=1)
    assert_hv_oracle(result, closes, 2, 1, pool=pool, label='extreme scale',
                     time_axis=time_of(frame), bars_per_year=1)
    assert np.isfinite(result.hv[2:]).all(), f'representable log returns were lost: {result.hv!r}'
    assert np.isfinite(result.hv).sum() == 3
    assert dict(np.geterr()) == err_before, 'the NumPy warn/raise policy was changed'


def test_intermediate_overflow_is_not_confused_with_input_invalid_nan():
    """A representable log return whose ratio leaves the double range must stay in the window.

    Invalid closes (0/NaN) produce NO return (the window simply does not grow); an
    overflow/underflow of the division of two positive finite closes is an intermediate
    artifact and may never poison containing windows with NaN.
    """
    closes = [1e308, 1e-308, 2e-308, 5e-308]  # r1 ratio underflows to 0.0, r2/r3 plain
    err_before = dict(np.geterr())
    expected = hv_oracle(closes, 2, 1)
    assert math.isnan(expected[0]) and math.isnan(expected[1])
    assert math.isfinite(expected[2]) and expected[2] > 1e4, 'the oracle keeps the huge return'
    assert math.isfinite(expected[3])
    frame = make_frame(closes=closes, flat=True)
    pool = offline_pool(frame)
    result = pool.HV(period=2, bars_per_year=1)
    check_hv(result, expected, pool=pool, label='overflow keeps window',
             time_axis=time_of(frame), period=2, bars_per_year=1)
    assert dict(np.geterr()) == err_before

    # The same position with an invalid close: no return at all, period never completes.
    invalid = [1e308, 0.0, 2e-308, 5e-308]
    invalid_frame = make_frame(closes=invalid, flat=True)
    invalid_pool = offline_pool(invalid_frame)
    invalid_result = invalid_pool.HV(period=2, bars_per_year=1)
    check_hv(invalid_result, np.full(4, np.nan), pool=invalid_pool, label='invalid stays invalid',
             time_axis=time_of(invalid_frame), period=2, bars_per_year=1)


# ------------------------------------------------------------------------- timeframe factors

@pytest.mark.parametrize('tf, freq', [('1m', '1min'), ('15m', '15min'), ('1h', '1h'),
                                      ('4h', '4h'), ('1d', '1D'), ('1w', '7D')])
def test_auto_factor_is_365_days_per_bar_duration(tf, freq):
    closes = [100.0, 103.0, 99.0, 104.5, 101.0, 98.0, 106.0]
    frame = make_frame(closes=closes, freq=freq)
    pool = offline_pool(frame)
    assert str(pool.offline_timeframe) == tf
    axis, source = ohlcv_view(pool)
    assert len(source) >= 4, f'{tf}: OHLCV must keep enough bars for a period-3 window'
    result = pool.HV(period=3, bars_per_year=None)
    assert_hv_oracle(result, source, 3, AUTO_FACTORS[tf], pool=pool, label=f'auto {tf}',
                     time_axis=axis, bars_per_year=None)


def test_auto_factor_does_not_depend_on_loaded_history_length():
    """The 8760 for 1h is a timeframe property, not a property of the loaded window."""
    closes = [100.0, 103.0, 99.0, 104.5, 101.0, 98.0, 106.0, 110.0, 95.0, 101.0, 99.0, 108.0]
    long_pool = offline_pool(make_frame(closes=closes, freq='1h'))
    long_all = long_pool.HV(period=3, bars_per_year=None)
    short_pool = offline_pool(make_frame(closes=closes[:4], freq='1h'))
    short_all = short_pool.HV(period=3, bars_per_year=None)
    long_axis, long_source = ohlcv_view(long_pool)
    short_axis, short_source = ohlcv_view(short_pool)
    assert np.array_equal(short_axis, long_axis[:len(short_axis)]), 'inconsistent OHLCV prefix'
    assert not close_problems(short_source, long_source[:len(short_source)])
    assert not close_problems(short_all.hv, long_all.hv[:len(short_all.hv)]), \
        'the factor changed with the number of loaded bars'
    assert not close_problems(long_all.hv, hv_oracle(long_source, 3, 8760))
    ratio = long_all.hv[3] / hv_oracle(long_source, 3, 1)[3]
    assert ratio == pytest.approx(math.sqrt(8760.0), rel=1e-9)


@pytest.mark.parametrize('tf, freq, explicit', [('1h', '1h', 365), ('1d', '1D', 252),
                                                ('1m', '1min', 1), ('1w', '7D', 8760)])
def test_explicit_bars_per_year_overrides_the_auto_factor(tf, freq, explicit):
    closes = [100.0, 103.0, 99.0, 104.5, 101.0, 98.0]
    frame = make_frame(closes=closes, freq=freq)
    pool = offline_pool(frame)
    axis, source = ohlcv_view(pool)
    assert len(source) >= 4, f'{tf}: OHLCV must keep enough bars for a period-3 window'
    auto = pool.HV(period=3, bars_per_year=None)
    manual = pool.HV(period=3, bars_per_year=explicit)
    assert_hv_oracle(manual, source, 3, explicit, pool=pool, label=f'explicit {tf}',
                     time_axis=axis, bars_per_year=explicit)
    assert vector_problems(manual.hv, auto.hv), 'the explicit factor was ignored on this TF'
    usable = ~np.isnan(manual.hv) & ~np.isnan(auto.hv) & (auto.hv != 0.0)
    ratio = manual.hv[usable] / auto.hv[usable]
    assert usable.any(), f'{tf}: no comparable finite non-zero rows'
    assert np.allclose(ratio, math.sqrt(explicit / AUTO_FACTORS[tf]), rtol=1e-9, atol=0)


def test_bars_per_year_one_compares_one_bar_volatility_and_252_is_a_trading_year():
    closes = [100.0, 110.0, 100.0, 112.0, 101.0]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    one = pool.HV(period=2, bars_per_year=1)
    two_fifty_two = pool.HV(period=2, bars_per_year=252)
    assert_hv_oracle(one, closes, 2, 1, pool=pool, label='f=1',
                     time_axis=time_of(frame), bars_per_year=1)
    assert_hv_oracle(two_fifty_two, closes, 2, 252, pool=pool, label='f=252',
                     time_axis=time_of(frame), bars_per_year=252)
    usable = ~np.isnan(one.hv) & (one.hv != 0.0)
    assert usable.any()
    ratio = two_fifty_two.hv[usable] / one.hv[usable]
    assert np.allclose(ratio, math.sqrt(252.0), rtol=1e-9, atol=0)


# ---------------------------------------------------------------------------- validation

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(2.0, id='float-equal-two'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param('20', id='digit-string'),
    pytest.param(np.str_('20'), id='numpy-string'),
    pytest.param(b'20', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-3, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(complex(2, 0), id='complex'),
    pytest.param(np.timedelta64(10, 'ns'), id='timedelta-ns'),
    pytest.param(np.timedelta64(10, 'D'), id='timedelta-day'),
    pytest.param(np.datetime64('NaT', 'ms'), id='nat'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
]
INVALID_BARS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(math.nan, id='nan'),
    pytest.param(np.float64(math.nan), id='numpy-nan'),
    pytest.param(math.inf, id='infinity'),
    pytest.param(-math.inf, id='negative-infinity'),
    pytest.param(np.float64(math.inf), id='numpy-inf'),
    pytest.param(0, id='zero'),
    pytest.param(0.0, id='float-zero'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(-1, id='negative'),
    pytest.param(-0.5, id='negative-float'),
    pytest.param('252', id='digit-string'),
    pytest.param(b'252', id='bytes'),
    pytest.param(np.str_('252'), id='numpy-string'),
    pytest.param(252 + 0j, id='complex'),
    pytest.param(np.complex128(2.0), id='numpy-complex'),
    pytest.param(np.timedelta64(1, 'h'), id='timedelta'),
    pytest.param(np.datetime64('NaT', 'ms'), id='nat'),
    pytest.param([252], id='unhashable-list'),
    pytest.param((252,), id='tuple'),
    pytest.param({252}, id='unhashable-set'),
    pytest.param({'bars_per_year': 252}, id='unhashable-dict'),
    pytest.param(np.array([252.0]), id='unhashable-array'),
]


def _warmed_pool():
    frame = make_frame(count=12)
    pool = offline_pool(frame)
    warm = pool.HV(period=2, bars_per_year=1)
    return pool, frame, warm


def _assert_cache_survives(pool, frame, warm):
    after = pool.HV(period=2, bars_per_year=1)
    assert not vector_problems(after.hv, warm.hv)
    assert not close_problems(after.hv, hv_oracle(frame.close.to_numpy(dtype=np.float64), 2, 1))


@pytest.mark.parametrize('bad', INVALID_PERIODS, ids=[p.id for p in INVALID_PERIODS])
def test_invalid_period_is_bad_parameter_value_with_warm_cache(bad):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.HV(period=bad, bars_per_year=1)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_survives(pool, frame, warm)


@pytest.mark.parametrize('bad', INVALID_BARS, ids=[p.id for p in INVALID_BARS])
def test_invalid_bars_per_year_is_bad_parameter_value_with_warm_cache(bad):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.HV(period=2, bars_per_year=bad)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_survives(pool, frame, warm)


@pytest.mark.parametrize('period', [1, 2, 10, np.int64(3), np.int32(4), np.uint64(5), np.int16(2)])
@pytest.mark.parametrize('bars', [None, 1, 252, 8760, 0.5, np.int64(365), np.float64(2.0)])
def test_valid_parameter_types_are_accepted_and_normalized(period, bars):
    frame = make_frame(count=13)
    pool = offline_pool(frame)
    result = pool.HV(period=period, bars_per_year=bars)
    parameters = dict(result.parameters or {})
    assert type(parameters.get('period')) is int and parameters['period'] == int(period)
    stored = parameters.get('bars_per_year', _MISSING)
    if bars is None:
        assert stored is None
    else:
        assert not isinstance(stored, bool) and isinstance(stored, (int, float))
        assert float(stored) == float(bars)
    factor = AUTO_FACTORS['1m'] if bars is None else bars
    assert_hv_oracle(result, frame.close.to_numpy(dtype=np.float64), int(period), factor,
                     pool=pool, label=f'valid period={period!r} bars={bars!r}',
                     time_axis=time_of(frame))


NONREAL_BARS = [
    pytest.param(252 + 0j, id='python-complex'),
    pytest.param(np.complex128(2.0), id='numpy-complex128-float-value'),
    pytest.param(np.complex64(252.0), id='numpy-complex64'),
    pytest.param(np.complex128(complex(math.nan, 0.0)), id='complex-nan'),
    pytest.param(np.complex128(complex(252.0, 1.0)), id='complex-nonzero-imaginary'),
]


@pytest.mark.parametrize('bad', NONREAL_BARS, ids=[p.id for p in NONREAL_BARS])
def test_nonreal_numeric_bars_rejected_before_cache_without_warnings(monkeypatch, bad):
    """Complex scalars are not real: reject as a bad value, never float-truncate them.

    No ComplexWarning/RuntimeWarning may leak (truncation symptom), and the raw object must
    not reach the indicator cache (hash of 252+0j equals the accepted hash of 252).
    """
    frame = make_frame(count=12)
    pool = offline_pool(frame)
    warm = pool.HV(period=2, bars_per_year=1).hv.copy()
    complex_warning = getattr(getattr(np, 'exceptions', np), 'ComplexWarning',
                              getattr(np, 'ComplexWarning', Warning))
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('non-real bars_per_year reached the indicator cache')
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.HV(period=2, bars_per_year=bad)
    leaked = [f'{item.category.__name__}: {item.message}' for item in caught
              if issubclass(item.category, (complex_warning, RuntimeWarning, FloatingPointError))]
    assert not leaked, f'complex truncation or numeric warning leaked: {leaked}'
    assert not vector_problems(pool.HV(period=2, bars_per_year=1).hv, warm)


def test_numpy_integers_match_the_plain_python_call_bit_exactly():
    frame = make_frame(count=14)
    close = frame.close.to_numpy(dtype=np.float64)
    pool = offline_pool(frame)
    plain = pool.HV(period=4, bars_per_year=365)
    for period, bars in [(np.int64(4), np.int64(365)), (np.uint64(4), np.float64(365.0))]:
        numpy_call = pool.HV(period=period, bars_per_year=bars)
        assert not vector_problems(numpy_call.hv, plain.hv)
    assert_hv_oracle(plain, close, 4, 365, pool=pool, label='numpy parity',
                     time_axis=time_of(frame), bars_per_year=365)


@pytest.mark.parametrize('period', [
    pytest.param(2**64, id='python-int-beyond-uint64'),
    pytest.param(np.uint64(2**64 - 1), id='numpy-uint64-max'),
    pytest.param(2**64 + 7, id='python-int-beyond-uint64-plus'),
])
def test_huge_period_never_overflows_and_stays_all_nan_with_full_metadata(period):
    frame = make_frame(count=12)
    pool = offline_pool(frame)
    warm = pool.HV(period=2, bars_per_year=1).hv.copy()
    result = pool.HV(period=period, bars_per_year=8760)
    parameters = dict(result.parameters or {})
    assert type(parameters['period']) is int
    assert parameters['period'] == int(period), 'metadata must keep the full period'
    assert result.hv.shape == (12,) and result.hv.dtype == np.dtype('float64')
    assert np.all(np.isnan(result.hv)), 'a period beyond the history must stay NaN'
    assert np.array_equal(time_of(result), time_of(frame))
    assert not vector_problems(pool.HV(period=2, bars_per_year=1).hv, warm)


@pytest.mark.parametrize('factory, parameter', [
    pytest.param(lambda: type('Period', (int,), {'__hash__': None})(2), 'period',
                 id='unhashable-int-subclass'),
    pytest.param(lambda: type('Bars', (float,), {'__hash__': None})(252.0), 'bars_per_year',
                 id='unhashable-float-subclass'),
    pytest.param(lambda: type('BarsInt', (int,), {'__hash__': None})(365), 'bars_per_year',
                 id='unhashable-int-bars'),
])
def test_unhashable_parameters_are_rejected_before_cache_lookup(monkeypatch, factory, parameter):
    frame = make_frame(count=12)
    pool = offline_pool(frame)
    warm = pool.HV(period=2, bars_per_year=1).hv.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail(f'unhashable {parameter} reached the indicator cache')
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        call = {'period': 2, 'bars_per_year': 1}
        call[parameter] = factory()
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.HV(**call)
    assert not vector_problems(pool.HV(period=2, bars_per_year=1).hv, warm)


def test_cache_key_collision_hazard_is_real():
    """GREEN on base: raw kwargs collapse True/1.0/1, so validation must run before the cache."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('HV', SYMBOL, timeframe, {'period': 1, 'bars_per_year': 1})
    cache = {warm: 'warmed period=1 bars=1 result'}
    for alias in (True, 1.0, np.int64(1)):
        candidate = key('HV', SYMBOL, timeframe, {'period': alias, 'bars_per_year': 1})
        assert candidate == warm and hash(candidate) == hash(warm)
        assert cache.get(candidate) == 'warmed period=1 bars=1 result'
    other = key('HV', SYMBOL, timeframe, {'period': 2, 'bars_per_year': 1})
    assert key('HV', SYMBOL, timeframe, {'period': 2, 'bars_per_year': True}) == other
    assert key('HV', SYMBOL, timeframe, {'period': 2, 'bars_per_year': 1.0}) == other
    with pytest.raises(TypeError):
        cache[key('HV', SYMBOL, timeframe, {'period': [2], 'bars_per_year': 1})] = 'never'


def test_cache_coexists_across_parameters_and_repeats_are_stable():
    frame = make_frame(count=14)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    seen = {}
    for period, bars in ((2, 1), (2, None), (10, None), (1, 252), (3, 8760)):
        first = pool.HV(period=period, bars_per_year=bars)
        second = pool.HV(period=period, bars_per_year=bars)
        assert not vector_problems(first.hv, second.hv), f'repeat differs for {(period, bars)}'
        factor = AUTO_FACTORS['1m'] if bars is None else bars
        assert not close_problems(first.hv, hv_oracle(close, int(period), factor))
        seen[(int(period), bars)] = first.hv
    assert vector_problems(seen[(2, 1)], seen[(2, None)]), 'bars_per_year leaked across the cache'
    assert vector_problems(seen[(2, 1)], seen[(10, None)]), 'period leaked across the cache'
    assert vector_problems(seen[(2, None)], seen[(10, None)])


def test_source_is_close_only():
    """HV must read nothing but close: other fields may change freely; close may not."""
    closes = [100.0, 104.0, 98.0, 111.0, 103.0, 97.0, 108.0]
    base_frame = make_frame(closes=closes)
    other = base_frame.copy(deep=True)
    other['open'] = other['open'] * 1.7
    other['high'] = np.maximum(other['high'], other['open']) + 2.25
    other['low'] = np.maximum(np.minimum(other['open'], other['close']) - 3.5, 0.125)
    other['volume'] = 5.0 + other['volume'] * 3.0
    base = offline_pool(base_frame).HV(period=2, bars_per_year=1)
    moved = offline_pool(other).HV(period=2, bars_per_year=1)
    assert not vector_problems(moved.hv, base.hv), 'a non-close field changed the result'
    changed = base_frame.copy(deep=True)
    changed.loc[4, 'close'] = changed.loc[4, 'close'] + 0.75
    shifted = offline_pool(changed).HV(period=2, bars_per_year=1)
    assert vector_problems(shifted.hv, base.hv), 'close was not the source'


# --------------------------------------------------------------------- subranges and history

def test_subrange_uses_full_history_then_clips():
    frame = make_frame(count=24)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    oracle_full = hv_oracle(close, 4, 1)
    full = pool.HV(period=4, bars_per_year=1)
    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = pool.HV(begin, period=4, bars_per_year=1)
    problems = close_problems(sliced.hv, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert math.isfinite(sliced.hv[0]), 'the warmup must come from the history before the slice'
    window = [log_returns(close)[index] for index in range(7, 11)]
    assert sliced.hv[0] == pytest.approx(100.0 * statistics.pstdev(window), rel=1e-9)
    assert not close_problems(sliced.hv, full.hv[10:])

    later = pool.HV(frame.time.iloc[18].to_datetime64().astype('datetime64[ms]'),
                    period=4, bars_per_year=None)
    assert not close_problems(later.hv, hv_oracle(close, 4, AUTO_FACTORS['1m'])[18:])
    assert math.isfinite(later.hv[0])


def test_owner_reference_survives_slice_and_copy():
    frame = make_frame(count=13)
    pool = offline_pool(frame)
    result = pool.HV(period=2, bars_per_year=1)
    for view, label in ((result, 'full'), (result[:5], 'slice'), (result.copy(), 'copy')):
        assert view.data['indicators']() is pool, f'{label}: owner reference lost'


# ------------------------------------------------------------------ declaration, metadata, plot

def hv_module():
    return importlib.import_module('live_trading_indicators.indicators_set.HV')


def panel_key(metadata):
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, f'expected exactly one hv line, got {metadata["layers"]}'
    described = metadata['series']['hv']
    assert described['unit'] == 'percent', described
    key = lines[0].get('panel') or described.get('scale') or lines[0].get('group')
    assert key not in (None, 'price', 'volume'), \
        f'the hv line must sit on its own percent scale, got {key!r} in {metadata}'
    return key


def test_drawing_declares_one_hv_line_and_output_series():
    module = hv_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'hv', \
        module.OUTPUT_SERIES

    frame = make_frame(count=14)
    pool = offline_pool(frame)
    result = pool.HV(period=3, bars_per_year=365)
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['hv'], metadata['series']
    assert panel_key(metadata) is not None
    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['hv'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'hv'}, numeric
    assert {'charts', 'drawing_metadata', 'time_field'}.isdisjoint(result.data)


def test_shared_variance_kernel_is_reused_not_duplicated():
    """The canon requires the accepted shared StdDev kernel, not a second copy of the math."""
    module = hv_module()
    import live_trading_indicators.rolling_statistics as rolling_statistics
    source = inspect.getsource(module)
    assert 'rolling_statistics' in source, 'HV does not reference the shared rolling_statistics core'
    assert 'calc_std_deviations' in source, 'no shared kernel call found in the HV source'
    bindings = [name for name, value in vars(module).items()
                if value is rolling_statistics.calc_std_deviations
                or value is rolling_statistics.calc_std_deviations_skip_nan]
    module_bound = any(value is rolling_statistics
                       for value in vars(module).values() if isinstance(value, ModuleType))
    assert bindings or module_bound, \
        'HV neither imports nor resolves the accepted shared kernels by identity'
    assert not re.search(r'\bdef\s+\w*(std|variance)\w*\s*\(', source, re.IGNORECASE), \
        'HV re-implements its own variance math instead of the shared kernel'
    assert not hasattr(module, '_window_standard_deviation'), \
        'the shared window kernel was copied into HV'


def test_plot_draws_hv_on_its_own_panel():
    frame = make_frame(count=30)
    pool = offline_pool(frame)
    result = pool.HV(period=3, bars_per_year=365)
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'HV must add a panel of its own'
        hv_values = np.asarray(result.hv, dtype=np.float64)
        known = np.isfinite(hv_values)

        def holds(axis):
            for line in axis.lines:
                data = np.asarray(line.get_ydata(), dtype=np.float64)
                if len(data) == len(hv_values) and np.array_equal(data[known], hv_values[known]):
                    return True
            return False

        assert any(holds(axis) for axis in fig.axes[2:]), 'the hv line was not drawn on a panel'
        for axis in fig.axes[:2]:
            assert not holds(axis), 'hv must not overlay the price or volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_hv_is_listed_and_documented():
    assert 'HV' in lti.indicators_list()
    assert 'HV(' in str(lti.help(2)), 'HV is missing from the indicator help'


# ------------------------------------------------------------------ real online local path

def utc(value):
    return np.datetime64(value, 'ms')


def online_rows(count=BARS_PER_DAY):
    """A complete UTC day of 1m bars: valid OHLCV with positive and negative log returns."""
    closes = []
    close = 100.0
    for index in range(count):
        close = close * (1.0 + 0.002 * math.sin(index / 9.0) + 0.0013 * math.cos(index / 2.5))
        closes.append(close)
    rows = []
    for index, close in enumerate(closes):
        open_ = closes[index - 1] if index else close
        rows.append((utc(START) + index * MINUTE, open_,
                     max(open_, close) + 0.5, min(open_, close) - 0.5, close, 1.0 + index % 37))
    return rows


def row_axis(rows, begin=0, stop=None):
    return np.array([row[0] for row in rows[begin:stop]], dtype='datetime64[ms]')


def row_column(rows, index):
    return np.array([row[index] for row in rows], dtype=np.float64)


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = online_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'hv-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def online_table(pool, field='close'):
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), field)


def test_online_table_matches_the_adapter_rows(online_pool):
    """Positive control of the real data path with no HV at all: adapter -> SQLite -> reader."""
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, field in enumerate(('open', 'high', 'low', 'close', 'volume'), start=1):
        np.testing.assert_array_equal(column_of(ohlcv, field), row_column(rows, position),
                                      err_msg=f'stored column {field} differs from the adapter')


@pytest.mark.parametrize('period, bars, factor', [
    pytest.param(2, None, 525600, id='auto-1m-525600'),
    pytest.param(10, None, 525600, id='default-window-auto'),
    pytest.param(10, 252.0, 252, id='explicit-252'),
    pytest.param(1, 1, 1, id='period-1-bar'),
    pytest.param(5, 8760, 8760, id='explicit-8760-on-1m'),
])
def test_online_matches_the_scalar_oracle(online_pool, period, bars, factor):
    pool, _, rows = online_pool
    result = pool.HV(SYMBOL, '1m', START, START, period=period, bars_per_year=bars)
    table = online_table(pool)
    problems = close_problems(result.hv, hv_oracle(table, period, factor))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'parameters period={parameters.get("period")!r}')
    stored = parameters.get('bars_per_year')
    if bars is None:
        if stored is not None:
            problems.append(f'parameters bars_per_year={stored!r} expected None')
    elif stored is None or float(stored) != float(bars):
        problems.append(f'parameters bars_per_year={stored!r} expected {bars!r}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must follow from the adapter rows, not only from LTI's table.
    assert not close_problems(result.hv, hv_oracle(row_column(rows, 4), period, factor))


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    table = online_table(pool)
    oracle_full = hv_oracle(table, 5, 252.0)
    full = pool.HV(SYMBOL, '1m', START, START, period=5, bars_per_year=252.0)
    sliced = pool.HV(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                     period=5, bars_per_year=252.0)
    problems = close_problems(sliced.hv, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.hv[0]), 'warmup was reset at the slice boundary'
    assert not close_problems(sliced.hv, full.hv[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    table = online_table(pool)
    warm = pool.HV(SYMBOL, '1m', START, START, period=2, bars_per_year=1)
    requests_after_warm = len(source.requests)

    for bad in (True, 1.0, np.bool_(True), 0, -2, '2', None, np.timedelta64(2, 'ns')):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.HV(SYMBOL, '1m', START, START, period=bad, bars_per_year=1)
    for bad in (True, False, math.nan, math.inf, 0, -1, '4', [4], np.datetime64('NaT', 'ms')):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.HV(SYMBOL, '1m', START, START, period=2, bars_per_year=bad)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    again = pool.HV(SYMBOL, '1m', START, START, period=2, bars_per_year=1)
    assert not vector_problems(again.hv, warm.hv), 'normal calls after rejects are corrupted'
    assert not close_problems(again.hv, hv_oracle(table, 2, 1))
    other = pool.HV(SYMBOL, '1m', START, START, period=10, bars_per_year=None)
    assert not close_problems(other.hv, hv_oracle(table, 10, 525600))
    assert vector_problems(other.hv, warm.hv), 'different parameters returned one cache entry'


# --------------------------------------------------------------- calendar timeframes, public

CALENDAR_YEARS = (2021, 2022, 2023, 2024)


def monthly_closes():
    """48 frozen month-end closes; daily rows are generated so LTI aggregates them itself."""
    close = 100.0
    out = []
    for month in range(48):
        close = close * (1.012 if month % 3 else 0.987)
        out.append(close)
    return out


def daily_calendar_rows():
    rows = []
    for month, close in enumerate(monthly_closes()):
        year = CALENDAR_YEARS[month // 12]
        month_number = month % 12 + 1
        first = np.datetime64(f'{year}-{month_number:02d}-01', 'D')
        stop = (np.datetime64(f'{year + 1}-01-01', 'D') if month_number == 12
                else np.datetime64(f'{year}-{month_number + 1:02d}-01', 'D'))
        days = np.arange(first, stop, np.timedelta64(1, 'D'))
        for day in days:
            rows.append((day.astype('datetime64[ms]'), close * 0.995, close * 1.01,
                         close * 0.99, close, 3.0))
    return rows


@pytest.fixture
def calendar_pool(monkeypatch, lti_environment):
    source = LocalSource([{(SYMBOL, '1d'): daily_calendar_rows()}], history_start='2021-01-01')
    database = lti_environment.work / 'hv-calendar.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), '2021-01-01', '2024-12-31',
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def month_starts():
    return np.array([np.datetime64(f'{CALENDAR_YEARS[index // 12]}', 'M')
                     + np.timedelta64(index % 12, 'M') for index in range(48)],
                    dtype='datetime64[ms]')


def test_calendar_aggregation_control(calendar_pool):
    """No HV here: LTI's own 1M/3M/1Y bars must equal the hand-known month-end closes."""
    pool, _ = calendar_pool
    closes = monthly_closes()
    monthly = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1M'))
    assert np.array_equal(time_of(monthly), month_starts())
    np.testing.assert_array_equal(column_of(monthly), np.asarray(closes))
    quarterly = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('3M'))
    np.testing.assert_array_equal(
        column_of(quarterly), np.asarray([closes[3 * quarter + 2] for quarter in range(16)]))
    yearly = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1Y'))
    np.testing.assert_array_equal(
        column_of(yearly), np.asarray([closes[12 * year + 11] for year in range(4)]))


@pytest.mark.parametrize('tf, closes_of, factor', [
    pytest.param('1M', lambda closes: closes, 12, id='1M-12'),
    pytest.param('3M', lambda closes: [closes[3 * quarter + 2] for quarter in range(16)], 4,
                 id='3M-4'),
    pytest.param('1Y', lambda closes: [closes[12 * year + 11] for year in range(4)], 1,
                 id='1Y-1'),
])
def test_calendar_auto_factors(calendar_pool, tf, closes_of, factor):
    pool, _ = calendar_pool
    closes = np.asarray(closes_of(monthly_closes()), dtype=np.float64)
    period = 2
    result = pool.HV(SYMBOL, tf, '2021-01-01', '2024-12-31', period=period, bars_per_year=None)
    parameters = dict(result.parameters or {})
    assert parameters.get('bars_per_year') is None
    assert parameters.get('period') == period
    problems = close_problems(result.hv, hv_oracle(closes, period, factor))
    axis = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast(tf)).time
    if not np.array_equal(time_of(result), time_of_data(axis)):
        problems.append('the calendar result axis differs from the aggregated OHLCV axis')
    assert int(np.isfinite(result.hv).sum()) == max(len(closes) - period, 0)
    assert not problems, f'{tf}: ' + '; '.join(problems)


def time_of_data(values):
    return np.asarray(values, dtype='datetime64[ms]')


def test_calendar_period_one_is_bar_variance_zero(calendar_pool):
    pool, _ = calendar_pool
    result = pool.HV(SYMBOL, '1Y', '2021-01-01', '2024-12-31', period=1, bars_per_year=None)
    np.testing.assert_array_equal(result.hv, [np.nan, 0.0, 0.0, 0.0])


def test_calendar_explicit_factor_has_priority(calendar_pool):
    pool, _ = calendar_pool
    closes = np.asarray(monthly_closes(), dtype=np.float64)
    auto = pool.HV(SYMBOL, '1M', '2021-01-01', '2024-12-31', period=2, bars_per_year=None)
    manual = pool.HV(SYMBOL, '1M', '2021-01-01', '2024-12-31', period=2, bars_per_year=1)
    assert not close_problems(manual.hv, hv_oracle(closes, 2, 1))
    assert vector_problems(manual.hv, auto.hv), 'bars_per_year=1 did not override factor 12'
    # The first two monthly closes give equal returns, so index 2 is a bit-exact zero window;
    # compare the factor ratio on the first row where the shared window is non-degenerate.
    usable = np.flatnonzero(np.isfinite(manual.hv) & np.isfinite(auto.hv) & (auto.hv != 0.0))
    assert usable.size, 'no non-degenerate calendar row to compare'
    index = int(usable[0])
    ratio = manual.hv[index] / auto.hv[index]
    assert ratio == pytest.approx(math.sqrt(1 / 12.0), rel=1e-9)


# TASK-047 FIX2: independent review boundary regressions; original tests above unchanged.
@pytest.mark.parametrize('scale', [1.0, 2.0**-50, 2.0**16])
@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_subnormal_close_ratios_preserve_distinct_returns(scale, policy):
    a = 2.0**1000
    closes = np.array([a, 2.0**-74, 0.0, a, 3 * 2.0**-76]) * scale
    frame = make_frame(closes=closes, flat=True)
    pool = offline_pool(frame)
    expected = 50 * math.log(4 / 3)
    with np.errstate(all=policy):
        before = dict(np.geterr())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            result = pool.HV(period=2, bars_per_year=1)
            subrange = pool.HV(period=2, bars_per_year=1, time_begin=frame.time.iloc[-1].to_datetime64())
        assert np.geterr() == before
    assert np.isnan(result.hv[:-1]).all()
    assert result.hv[-1] == pytest.approx(expected, rel=1e-9, abs=0)
    assert subrange.hv[-1] == result.hv[-1]
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]


@pytest.mark.parametrize('warm', [False, True])
@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('kind', ['fraction', 'large-int', 'tiny-fraction'])
def test_real_annual_factors_beyond_plain_float_conversion(kind, policy, warm):
    from fractions import Fraction
    factor, root = {
        'fraction': (Fraction(365, 7), math.sqrt(365 / 7)),
        'large-int': (2**1024, 2.0**512),
        'tiny-fraction': (Fraction(1, 2**1076), 2.0**-538),
    }[kind]
    frame = make_frame(closes=[100.0, 110.0, 100.0], flat=True)
    pool = offline_pool(frame)
    if warm:
        pool.HV(period=2, bars_per_year=1)
    expected = 100 * math.log(1.1) * root
    with np.errstate(all=policy):
        before = dict(np.geterr())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            first = pool.HV(period=2, bars_per_year=factor)
            second = pool.HV(period=2, bars_per_year=factor)
        assert np.geterr() == before
    assert np.isnan(first.hv[:2]).all()
    assert first.hv[-1] == pytest.approx(expected, rel=1e-12, abs=0)
    np.testing.assert_array_equal(first.hv, second.hv)
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert np.isfinite(pool.HV(period=2, bars_per_year=1).hv[-1])


@pytest.mark.parametrize('kind', ['fraction', 'longdouble'])
@pytest.mark.parametrize('warm', [False, True])
@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_subnormal_annual_factor_keeps_precision_and_distinct_cache_key(kind, warm, policy):
    from fractions import Fraction

    info = np.finfo(np.longdouble)
    exact = Fraction(3, 2**1076)
    control_factor = float.fromhex('0x0.0000000000001p-1022')
    expected = 100 * math.log(1.1) * math.sqrt(3) * 2.0**-538
    control_expected = 100 * math.log(1.1) * 2.0**-537
    if kind == 'fraction':
        factor = exact
    elif info.minexp - info.nmant <= -1076:
        factor = np.ldexp(np.longdouble(3), -1076)
    else:
        # Use two representable subnormals on the float64 ABI. The Fraction cases
        # above still distinguish premature rounding below the float64 minimum.
        exact = Fraction(1, 2**1074)
        factor = np.longdouble(info.smallest_subnormal)
        control_factor = np.longdouble(float.fromhex('0x0.0000000000002p-1022'))
        assert 0 < factor < control_factor < info.tiny
        assert control_factor.as_integer_ratio() == (1, 2**1073)
        expected = 100 * math.log(1.1) * 2.0**-537
        control_expected = 100 * math.log(1.1) * math.sqrt(2) * 2.0**-537
    assert factor.as_integer_ratio() == exact.as_integer_ratio()
    assert Fraction(*control_factor.as_integer_ratio()) != exact
    if exact == Fraction(3, 2**1076):
        assert float(exact) == control_factor
    pool = offline_pool(make_frame(closes=[100.0, 110.0, 100.0], flat=True))

    with np.errstate(all=policy):
        before = dict(np.geterr())
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always')
            if warm:
                control = pool.HV(period=2, bars_per_year=control_factor)
                assert control.hv[-1] == pytest.approx(control_expected, rel=1e-12, abs=0)
            first = pool.HV(period=2, bars_per_year=factor)
            initial_cache = {key: value for key, value in pool.cache.items() if key[0] == 'HV'}
            assert len(initial_cache) == 1 + warm
            second = pool.HV(period=2, bars_per_year=factor)
            equivalent = pool.HV(period=2, bars_per_year=exact)
            assert len([key for key in pool.cache if key[0] == 'HV']) == 1 + warm
            control = pool.HV(period=2, bars_per_year=control_factor)
            distinct_cache = {key: value for key, value in pool.cache.items() if key[0] == 'HV'}
            assert len(distinct_cache) == 2
            assert all(distinct_cache[key] is cached for key, cached in initial_cache.items())
            final = pool.HV(period=2, bars_per_year=factor)
            control_repeat = pool.HV(period=2, bars_per_year=control_factor)
            assert len([key for key in pool.cache if key[0] == 'HV']) == 2
            assert all(pool.cache[key] is cached for key, cached in distinct_cache.items())
        assert np.geterr() == before

    assert np.isnan(first.hv[:2]).all()
    assert np.isnan(control.hv[:2]).all()
    assert first.hv[-1] == pytest.approx(expected, rel=1e-12, abs=0)
    assert control.hv[-1] == pytest.approx(control_expected, rel=1e-12, abs=0)
    np.testing.assert_array_equal(first.hv, second.hv)
    np.testing.assert_array_equal(first.hv, equivalent.hv)
    np.testing.assert_array_equal(first.hv, final.hv)
    np.testing.assert_array_equal(control.hv, control_repeat.hv)
    assert not [w for w in caught if issubclass(w.category, RuntimeWarning)]


def test_hv_outlier_leaves_after_three_known_returns_across_distinct_gaps():
    closes = [1.0, 2.0, 128.0, math.nan, 64.0, 128.0, 256.0, 0.0,
              128.0, 256.0, 512.0, 1024.0]
    frame = make_frame(closes=closes, nan_at=(3,), flat=True)
    pool = offline_pool(frame, restore_empty_bars=False)
    np.testing.assert_array_equal(column_of(offline_ohlcv(pool)), closes)
    actual = pool.HV(period=3, bars_per_year=1).hv
    np.testing.assert_array_equal(np.isnan(actual), [True] * 5 + [False] * 7)
    # The only exceptional return is 6*ln(2) at index 2. The NaN and zero kill
    # two different pairs each. The third later known return arrives at index 9.
    scale = 100.0 * math.log(2.0)
    plateau = scale * statistics.pstdev([1.0, 6.0, 1.0])
    np.testing.assert_allclose(actual[5:], [plateau] * 4 + [0.0] * 3, rtol=1e-12, atol=0)
