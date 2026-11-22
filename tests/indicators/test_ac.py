"""Independent TASK-043 Accelerator Oscillator (AC) checks written from the approved contract only.

Two heterogeneous oracles back every number:

* the verbatim contract vector: median prices [10,12,11,15,14,16] with (2,3,2) must give
  [NaN,NaN,NaN,-1/12,5/12,-7/12], with OHLC bars whose close differs from the candle mid
  and is not a constant offset of it;
* an independent pure Python scalar oracle: complete-window ``math.fsum`` means of the
  candle mid (high+low)/2 for the fast and slow legs, then the signal mean of the finished
  awesome row, subtracted. LTI code is never the expected value; the existing public
  Awesome is only a passive reuse check, never the sole oracle.

The same checks flag normalized-AO, close-instead-of-mid, warmup-shift, wrong-signal and
trimmed-output answers through the oracle self-controls below, which are green on the base.

On the approved base ``d37042e`` the AC module does not exist: every AC-dependent test
fails with ``LTIExceptionIndicatorNotFound`` (or a ModuleNotFoundError on the DRAWING
import), while the oracle, fixture, control and public-Awesome compatibility checks stay
green; that split is recorded in the task evidence.

Coverage of the approved requirements:

- ac = awesome - SMA(awesome, period_signal), awesome from the public Awesome with
  plain SMAs, normalized=False, source (high+low)/2, over the full available history.
- Positive integer period_fast < period_slow, positive integer period_signal; defaults
  5/34/5; first finite bar period_slow + period_signal - 2 (default index 37); everything
  before stays NaN, including short history where a standalone Awesome raises
  TooLittleData; slices keep the prehistory; no finite values are invented around NaN.
- One float64 output ``ac`` in original price units, own panel histogram with
  color_by='increment' and a zero level; period_signal=1 gives a warmed AC of zero.
- Cache-safe validation: invalid bools/floats/strings/None/zeros/negatives/unhashables
  and fast >= slow raise LTIExceptionBadParameterValue before any cache entry is touched;
  huge positive periods give an all-NaN output of its own without Numba overflow while
  metadata keeps the full period.

Limits: LTI sums SMA windows in its own order (np.convolve), so finite values derived
from the fsum oracle are compared with an absolute tolerance of 1e-9 (1e-12 for the
six-bar contract vector), while dtype, length, time axis and the NaN mask must match
bit-exactly. Bitwise equality is used only where any implementation of the spec must
agree: ``x - x`` zeros for period_signal=1, invariances, slice versus full and repeated
calls on identical inputs.
"""
import itertools
import math

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import (LTIExceptionBadParameterValue,
                                                LTIExceptionTooLittleData)
from support.source import LocalSource

SYMBOL = 'ac/test'
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'

# Verbatim vector of the approved acceptance criteria.
MEDIANS_MANUAL = (10., 12., 11., 15., 14., 16.)
EXPECTED_MANUAL = (math.nan, math.nan, math.nan, -1 / 12, 5 / 12, -7 / 12)
DEFAULTS = (5, 34, 5)
PERIOD_NAMES = ('period_fast', 'period_slow', 'period_signal')


# ------------------------------------------------------------------------------ oracles

def sma_oracle(values, period):
    """Independent SMA: complete windows summed with math.fsum, rounded once by the divide."""
    source = [float(value) for value in values]
    return [math.nan if index < period - 1
            else math.fsum(source[index - period + 1:index + 1]) / period
            for index in range(len(source))]


def ao_oracle(medians, fast, slow):
    """Awesome from the candle mids: fast mean minus slow mean, no LTI code."""
    med = [float(value) for value in medians]
    return [math.nan if index < slow - 1 else
            math.fsum(med[index - fast + 1:index + 1]) / fast
            - math.fsum(med[index - slow + 1:index + 1]) / slow
            for index in range(len(med))]


def ac_from_ao_oracle(ao, signal):
    """ac = ao - SMA(ao, signal) over the finished row; NaN windows propagate to NaN."""
    row = [float(value) for value in ao]
    return np.array([math.nan if index < signal - 1 else
                     row[index] - math.fsum(row[index - signal + 1:index + 1]) / signal
                     for index in range(len(row))], dtype=np.float64)


def ac_oracle(medians, fast, slow, signal):
    return ac_from_ao_oracle(ao_oracle(medians, fast, slow), signal)


def normalized_ac_oracle(medians, fast, slow, signal):
    """Wrong answer used as a control: normalize the awesome by the median before the signal."""
    med = [float(value) for value in medians]
    ao = ao_oracle(med, fast, slow)
    scaled = [math.nan if math.isnan(value) else value / med[index]
              for index, value in enumerate(ao)]
    return ac_from_ao_oracle(scaled, signal)


# --------------------------------------------------------------------------- comparators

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


def tolerance_problems(actual, expected, atol=1e-9):
    """Same structure as vector_problems; finite values may differ up to the summation order."""
    expected = np.asarray(expected, dtype=np.float64)
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        first = int(np.flatnonzero(np.isnan(actual) != np.isnan(expected))[0])
        return [f'nan_mask index={first} differs']
    finite = ~np.isnan(expected)
    delta = float(np.abs(actual[finite] - expected[finite]).max()) if finite.any() else 0.0
    return [] if delta <= atol else [f'delta={delta!r} exceeds atol={atol!r}']


def same_values(left, right):
    """array_equal with NaN equal to NaN: accelerator arrays carry a warmup of NaN."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def first_finite(values):
    positions = np.flatnonzero(np.isfinite(values))
    return None if positions.size == 0 else int(positions[0])


# ------------------------------------------------------------------------------ fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def medians_series(count, *, start=90.0):
    """Deterministic mids on the 0.25 grid over an amplitude of 37."""
    return [start + (index * 7) % 37 + 0.25 * ((index * 5) % 4) for index in range(count)]


def build_frame(medians, *, volumes=None, nan_at=(), scale=1.0):
    """OHLCV whose candle mid is bit-exactly ``medians`` while close is not mid + const.

    high = mid + 2*scale and low = mid - 2*scale with mid on the 0.25 grid make
    (high + low) / 2 exact in binary floating point. Closes alternate between
    mid + 0.75*scale and mid + 1.5*scale: never the mid, never a constant shift of it.
    """
    medians = np.asarray(medians, dtype=np.float64) * scale
    count = medians.size
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': medians - 0.5 * scale,
        'high': medians + 2.0 * scale,
        'low': medians - 2.0 * scale,
        'close': medians + np.where(np.arange(count) % 2 == 0, 0.75, 1.5) * scale,
        'volume': (np.asarray(volumes, dtype=np.float64) if volumes is not None
                   else 5.0 + (np.arange(count) * 13) % 23) * scale,
    })
    for index in nan_at:
        frame.loc[index, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[index, 'volume'] = 0.0
    return frame


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def offline_ohlcv(pool):
    """The whole source table through the public OHLCV proxy of an offline pool."""
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def mids_of(frame_or_ohlcv):
    """The candle mids exactly as any spec implementation must derive them."""
    return ((np.asarray(frame_or_ohlcv.high, dtype=np.float64)
             + np.asarray(frame_or_ohlcv.low, dtype=np.float64)) / 2.0)


def assert_ac(result, medians, periods, *, time_axis, label):
    """The shared contract of every AC answer: oracle, axis, length, dtype, parameters."""
    fast, slow, signal = periods
    problems = tolerance_problems(result.ac, ac_oracle(medians, fast, slow, signal))
    if len(result) != len(medians):
        problems.append(f'length={len(result)} expected {len(medians)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = dict(result.parameters or {})
    assert parameters.keys() == set(PERIOD_NAMES), \
        f'{label}: parameters={sorted(parameters)}'
    for name, value in zip(PERIOD_NAMES, periods):
        if parameters.get(name) != value:
            problems.append(f'parameters {name}={parameters.get(name)!r} expected {value!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


# ---------------------------------------------------------------- base-green self checks

def test_scalar_oracle_reproduces_the_contract_vector():
    actual = ac_oracle(MEDIANS_MANUAL, 2, 3, 2)
    expected = np.array(EXPECTED_MANUAL)
    assert not tolerance_problems(actual, expected, atol=1e-12)
    assert first_finite(actual) == 3, 'the first finite bar must be slow + signal - 2'
    assert math.isclose(actual[3], -1 / 12, abs_tol=1e-12)
    assert math.isclose(actual[4], 5 / 12, abs_tol=1e-12)
    assert math.isclose(actual[5], -7 / 12, abs_tol=1e-12)


def test_scalar_oracle_first_finite_follows_the_formula():
    medians = medians_series(80)
    for fast, slow, signal in [(5, 34, 5), (2, 3, 2), (1, 2, 1), (5, 34, 1), (5, 34, 9),
                               (3, 10, 4), (2, 6, 5), (33, 34, 5)]:
        actual = ac_oracle(medians, fast, slow, signal)
        assert first_finite(actual) == slow + signal - 2, (fast, slow, signal)
        assert np.all(np.isnan(actual[:slow + signal - 2]))


def test_fixture_medians_are_exact_and_close_is_never_the_mid():
    medians = medians_series(40)
    frame = build_frame(medians)
    derived = mids_of(frame)
    assert np.array_equal(derived, np.asarray(medians, dtype=np.float64)), \
        'the frame mid must be bit-exactly the requested median'
    close = frame.close.to_numpy(dtype=np.float64)
    assert np.all(close != derived), 'close must differ from the candle mid'
    assert np.all((frame.low.to_numpy() <= close) & (close <= frame.high.to_numpy()))
    # The close column is also not a constant offset of the mid: a close-based
    # implementation therefore computes different awesome values on this fixture.
    assert np.unique(close - derived).size > 1
    pool = offline_pool(frame)
    ohlcv = offline_ohlcv(pool)
    assert np.array_equal(mids_of(ohlcv), np.asarray(medians, dtype=np.float64))


def test_control_catches_close_instead_of_median():
    medians = medians_series(40)
    frame = build_frame(medians)
    correct = ac_oracle(medians, 2, 3, 2)
    wrong = ac_oracle(frame.close.to_numpy(dtype=np.float64), 2, 3, 2)
    assert tolerance_problems(wrong, correct, atol=1e-12), \
        'a close-sourced AC is indistinguishable from the mid-sourced one'


def test_control_catches_normalized_ao():
    medians = medians_series(40)
    correct = ac_oracle(medians, 2, 3, 2)
    wrong = normalized_ac_oracle(medians, 2, 3, 2)
    assert tolerance_problems(wrong, correct, atol=1e-12), 'the normalized control equals AC'
    # A normalized AO is scale invariant while the approved price-unit AC is not.
    scaled = ac_oracle([8.0 * value for value in medians], 2, 3, 2)
    assert not tolerance_problems(scaled, 8.0 * correct, atol=1e-9)
    assert tolerance_problems(scaled, correct, atol=1e-12), 'AC did not react to the price scale'
    assert not tolerance_problems(normalized_ac_oracle([8.0 * value for value in medians],
                                                       2, 3, 2), wrong, atol=1e-12)


def test_control_catches_wrong_warmup_and_trimmed_output():
    medians = medians_series(60)
    expected = ac_oracle(medians, 5, 34, 5)
    early = expected.copy()
    early[36] = 0.5  # an implementation that warms up one bar too early
    assert vector_problems(early, expected), 'a warmup reset at index 36 went unnoticed'
    late = expected.copy()
    late[37] = math.nan  # an implementation that waits one bar too long
    assert vector_problems(late, expected), 'a missing first bar at index 37 went unnoticed'
    trimmed = expected[~np.isnan(expected)]  # dropping the NaN prefix instead of keeping it
    assert vector_problems(trimmed, expected), 'a trimmed output kept the same shape'
    assert tolerance_problems(trimmed, expected), 'trimming was not detected by tolerance checks'


def test_control_catches_wrong_signal_and_wrong_periods():
    medians = medians_series(60)
    expected = ac_oracle(medians, 5, 34, 5)
    for signal in (1, 3, 4, 6, 9):
        assert tolerance_problems(ac_oracle(medians, 5, 34, signal), expected), \
            f'period_signal={signal} substitution went unnoticed'
    for fast, slow in [(4, 34), (5, 35), (6, 34), (1, 34)]:
        assert tolerance_problems(ac_oracle(medians, fast, slow, 5), expected), \
            f'periods ({fast}, {slow}) substitution went unnoticed'


def test_control_catches_nan_poisoning_and_invented_values():
    medians = medians_series(30)
    poisoned = [math.nan if index == 12 else value for index, value in enumerate(medians)]
    expected = ac_oracle(poisoned, 2, 3, 2)
    # The slow window (3) poisons the awesome row at bars 12..14, and the signal
    # window (2) stretches the AC hole to bars 12..15.
    assert [math.isnan(expected[t]) for t in (11, 12, 13, 14, 15, 16)] == \
        [False, True, True, True, True, False]
    invented = expected.copy()
    invented[13] = 0.25  # a NaN window mean replaced by a finite value
    assert vector_problems(invented, expected), 'a poisoned window was not detected'
    leaking = expected.copy()
    leaking[12] = medians[12]  # treating the empty bar as if it had the price
    assert vector_problems(leaking, expected), 'an empty bar that produced a number'
    early = expected.copy()
    early[16] = math.nan  # a hole wider than the spec windows invents missing data
    assert vector_problems(early, expected), 'an over-long NaN hole was not detected'


# ------------------------------------------------------------------- AC public contract

def test_positive_control_public_awesome_and_oracle_agree():
    # The existing public Awesome already equals the scalar oracle on this fixture, so
    # an AC failure below is about AC and not about the harness or the fixture data.
    medians = medians_series(40)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    mids = mids_of(offline_ohlcv(pool))
    awesome = pool.Awesome(period_fast=3, period_slow=10, ma_type_fast='sma',
                           ma_type_slow='sma', normalized=False).awesome
    assert not tolerance_problems(awesome, ao_oracle(mids, 3, 10))
    assert first_finite(awesome) == 9
    # The normalized variant is a demonstrably different row on this fixture: an AC
    # built on it cannot pass the checks below.
    normalized = pool.Awesome(period_fast=3, period_slow=10, ma_type_fast='sma',
                              ma_type_slow='sma', normalized=True).awesome
    assert tolerance_problems(normalized, ao_oracle(mids, 3, 10)), \
        'the normalized Awesome equals the price-unit Awesome on this fixture'


def test_manual_contract_vector_via_public_api():
    frame = build_frame(MEDIANS_MANUAL)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)

    result = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    expected = np.array(EXPECTED_MANUAL)
    problems = tolerance_problems(result.ac, expected, atol=1e-12)
    if len(result) != 6:
        problems.append(f'length={len(result)} expected 6')
    if result.ac.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.ac.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = dict(result.parameters or {})
    if (parameters.get('period_fast'), parameters.get('period_slow'),
            parameters.get('period_signal')) != (2, 3, 2):
        problems.append(f'parameters={parameters}')
    assert not problems, 'manual vector: ' + '; '.join(problems)

    # The source table survives the call, and AC read the candle mids of exactly that table.
    pd.testing.assert_frame_equal(frame, untouched)
    ohlcv = offline_ohlcv(pool)
    assert np.array_equal(mids_of(ohlcv), np.asarray(MEDIANS_MANUAL))


def test_default_periods_match_the_independent_oracle():
    medians = medians_series(60)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    result = pool.AC()
    assert_ac(result, mids_of(offline_ohlcv(pool)), DEFAULTS,
              time_axis=time_of(frame), label='defaults')
    assert first_finite(result.ac) == 37, 'the first finite bar must be index 37'
    assert np.all(np.isnan(result.ac[:37])), 'bars before index 37 must stay NaN'
    # The contract pins 37, not 36 and not 38.
    assert math.isnan(result.ac[36])
    assert math.isfinite(result.ac[37])


def test_period_signal_one_is_exactly_zero_after_the_warmup():
    medians = medians_series(45)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    result = pool.AC(period_fast=5, period_slow=34, period_signal=1)
    assert_ac(result, mids_of(offline_ohlcv(pool)), (5, 34, 1),
              time_axis=time_of(frame), label='signal=1')
    expected = np.zeros(len(frame))
    expected[:33] = math.nan  # period_slow + period_signal - 2 = 33
    # x - x is bit-exact +0.0 for every finite awesome value.
    assert vector_problems(result.ac, expected) == [], \
        'a warmed signal=1 AC must be bit-exact zero'


def test_constant_price_gives_zero_ac_within_rounding():
    frame = build_frame([100.0] * 45)
    pool = offline_pool(frame)
    result = pool.AC()
    assert np.array_equal(np.isnan(result.ac), np.arange(len(frame)) < 37)
    warm = ~np.isnan(result.ac)
    assert np.abs(result.ac[warm]).max() <= 1e-9, 'a constant price must not move the AC'
    assert first_finite(result.ac) == 37


@pytest.mark.parametrize('fast, slow, signal', [
    pytest.param(1, 2, 1, id='fast-one-minimum'),
    pytest.param(2, 3, 2, id='contract-parameters'),
    pytest.param(5, 6, 5, id='adjacent-periods'),
    pytest.param(33, 34, 5, id='slow-just-above-fast'),
    pytest.param(5, 34, 34, id='signal-equals-slow'),
])
def test_period_boundaries_follow_the_oracle(fast, slow, signal):
    medians = medians_series(90)  # covers the widest case: 34 + 34 - 2 = 66
    frame = build_frame(medians)
    pool = offline_pool(frame)
    result = pool.AC(period_fast=fast, period_slow=slow, period_signal=signal)
    assert_ac(result, mids_of(offline_ohlcv(pool)), (fast, slow, signal),
              time_axis=time_of(frame), label=f'({fast}, {slow}, {signal})')
    assert first_finite(result.ac) == slow + signal - 2


@pytest.mark.parametrize('count, finite_count, first_index', [
    pytest.param(2, 0, None, id='two-bars'),
    pytest.param(6, 0, None, id='contract-length'),
    pytest.param(36, 0, None, id='one-bar-before-37'),
    pytest.param(37, 0, None, id='still-before-37'),
    pytest.param(38, 1, 37, id='exactly-the-first-bar'),
])
def test_short_history_all_nan_of_its_own_length(count, finite_count, first_index):
    medians = medians_series(count)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    result = pool.AC()  # defaults (5, 34, 5): the first finite bar would be 37
    assert len(result) == count
    assert result.ac.shape == (count,)
    assert result.ac.dtype == np.dtype('float64')
    assert np.array_equal(time_of(result), time_of(frame))
    assert int(np.isfinite(result.ac).sum()) == finite_count
    if finite_count == 0:
        assert np.all(np.isnan(result.ac)), 'no finite value may be invented for short history'
    else:
        assert first_finite(result.ac) == first_index
        assert not tolerance_problems(result.ac, ac_oracle(mids_of(offline_ohlcv(pool)),
                                                           *DEFAULTS))


def test_short_history_needs_no_standalone_awesome():
    # A standalone public Awesome refuses this history; AC must answer all-NaN instead.
    frame = build_frame(medians_series(6))
    pool = offline_pool(frame)
    result = pool.AC()
    assert np.all(np.isnan(result.ac)) and len(result) == 6
    with pytest.raises(LTIExceptionTooLittleData):
        pool.Awesome(period_fast=5, period_slow=34, ma_type_fast='sma',
                     ma_type_slow='sma', normalized=False)
    # AC stayed usable afterwards: the same parameters still give the same all-NaN answer.
    assert same_values(pool.AC().ac, result.ac)


def test_nan_mid_bar_leaves_a_signal_shaped_hole_and_no_invented_values():
    medians = medians_series(30)
    frame = build_frame(medians, nan_at=(12,))
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    mids = mids_of(ohlcv)
    assert math.isnan(mids[12]), 'the controlled empty bar must survive without restore'

    result = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    assert_ac(result, mids, (2, 3, 2), time_axis=ohlcv.time, label='controlled NaN mid')
    # Slow window 3 poisons the awesome row at bars 12..14; signal window 2 stretches
    # the AC hole to bars 12..15. No bar outside this hole may lose or gain a number.
    assert [math.isnan(result.ac[t]) for t in (11, 12, 13, 14, 15, 16)] == \
        [False, True, True, True, True, False]

    # The same data through the default restore path is a different, also valid, answer.
    restored_pool = offline_pool(frame)
    restored_mids = mids_of(offline_ohlcv(restored_pool))
    assert math.isfinite(restored_mids[12]), 'the empty bar must be restored before AC'
    restored = restored_pool.AC(period_fast=2, period_slow=3, period_signal=2)
    assert not tolerance_problems(restored.ac, ac_oracle(restored_mids, 2, 3, 2))


def test_slices_keep_the_full_history_before_their_begin():
    medians = medians_series(60)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    full = pool.AC()
    oracle_full = ac_oracle(mids_of(offline_ohlcv(pool)), *DEFAULTS)

    begin = frame.time.iloc[45].to_datetime64().astype('datetime64[ms]')
    sliced = pool.AC(begin)
    problems = tolerance_problems(sliced.ac, oracle_full[45:])
    if not np.array_equal(time_of(sliced), time_of(frame)[45:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 45:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 45}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert same_values(sliced.ac, full.ac[45:]), 'the slice must be a view of the full answer'
    assert math.isfinite(sliced.ac[0]), 'the warmup must come from the history before the slice'

    # Early slices keep the answer of the full history instead of resetting the warmup.
    early = pool.AC(frame.time.iloc[10].to_datetime64().astype('datetime64[ms]'),
                    period_fast=2, period_slow=3, period_signal=2)
    early_expected = ac_oracle(mids_of(offline_ohlcv(pool)), 2, 3, 2)[10:]
    assert not tolerance_problems(early.ac, early_expected)
    assert same_values(early.ac, pool.AC(period_fast=2, period_slow=3, period_signal=2).ac[10:])
    assert math.isfinite(early.ac[0])


def test_close_and_volume_changes_alone_do_not_move_the_ac():
    medians = medians_series(24)
    frame = build_frame(medians)
    before = offline_pool(frame).AC(period_fast=2, period_slow=3, period_signal=2)
    assert np.isfinite(before.ac).any(), 'the fixture must produce a warmed AC'

    moved = frame.copy(deep=True)
    moved['close'] = moved.low  # every close changes and is still not the mid on odd bars
    moved['volume'] = moved.volume * 7.0 + 0.5
    after = offline_pool(moved).AC(period_fast=2, period_slow=3, period_signal=2)
    assert same_values(after.ac, before.ac), 'AC must depend on the candle mids only'

    # And the fixture really moved those columns while high/low stayed.
    assert not np.array_equal(moved.close.to_numpy(), frame.close.to_numpy())
    assert not np.array_equal(moved.volume.to_numpy(), frame.volume.to_numpy())
    assert np.array_equal(moved.high.to_numpy(), frame.high.to_numpy())
    assert np.array_equal(moved.low.to_numpy(), frame.low.to_numpy())


def test_ac_is_the_public_awesome_row_minus_its_signal_average():
    # Passive reuse check of the existing Awesome: sma/sma, normalized=False, and then
    # one signal SMA over the ready row. The scalar oracle above stays the expected value.
    medians = medians_series(70)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    awesome_params = {'period_fast': 3, 'period_slow': 10, 'ma_type_fast': 'sma',
                      'ma_type_slow': 'sma', 'normalized': False}
    awesome = pool.Awesome(**awesome_params).awesome
    result = pool.AC(period_fast=3, period_slow=10, period_signal=4)
    derived = awesome - np.asarray(sma_oracle(awesome, 4), dtype=np.float64)
    assert not tolerance_problems(result.ac, derived), 'AC is not Awesome minus its signal SMA'
    mids = mids_of(offline_ohlcv(pool))
    assert not tolerance_problems(result.ac, ac_oracle(mids, 3, 10, 4))
    # Neither indicator may disturb the other's cached answer.
    assert same_values(pool.Awesome(**awesome_params).awesome, awesome)
    assert same_values(pool.AC(period_fast=3, period_slow=10, period_signal=4).ac, result.ac)
    # A normalized awesome row would give a demonstrably different answer on this fixture,
    # and so would using the close instead of the candle mid.
    assert tolerance_problems(result.ac, normalized_ac_oracle(mids, 3, 10, 4)), \
        'AC cannot be distinguished from a normalized AO'
    assert tolerance_problems(result.ac, ac_oracle(frame.close.to_numpy(dtype=np.float64),
                                                   3, 10, 4)), 'AC cannot be distinguished from close'


def test_ac_is_in_price_units_not_a_ratio():
    medians = medians_series(60)
    small = offline_pool(build_frame(medians)).AC()
    large = offline_pool(build_frame(medians, scale=8.0)).AC()
    assert not tolerance_problems(large.ac, 8.0 * small.ac)
    assert vector_problems(large.ac, small.ac), 'a scale-invariant answer is a ratio, not price units'


# --------------------------------------------------------------- repeated calls and cache

def test_repeated_calls_with_different_parameters_on_one_pool():
    medians = medians_series(60)
    pool = offline_pool(build_frame(medians))
    mids = mids_of(offline_ohlcv(pool))
    axis = time_of(offline_ohlcv(pool))
    seen = {}
    for periods in [(5, 34, 5), (2, 3, 2), (3, 10, 4), (5, 34, 1), (5, 34, 5)]:
        result = pool.AC(period_fast=periods[0], period_slow=periods[1],
                         period_signal=periods[2])
        assert_ac(result, mids, periods, time_axis=axis, label=f'repeat {periods}')
        seen[periods] = result.ac.copy()
    for first, second in itertools.combinations(seen, 2):
        assert vector_problems(seen[first], seen[second]), \
            f'parameters {first} and {second} returned one cache answer'
    again = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    assert same_values(again.ac, seen[(2, 3, 2)]), 'a repeated valid call changed its answer'


def test_numpy_integer_periods_are_accepted():
    medians = medians_series(30)
    frame = build_frame(medians)
    pool = offline_pool(frame)
    reference = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    for fast in (np.int64(2), np.int16(2), np.uint64(2)):
        result = pool.AC(period_fast=fast, period_slow=3, period_signal=2)
        assert same_values(result.ac, reference.ac), f'numpy fast {type(fast).__name__}'
        assert result.parameters['period_fast'] == 2
    for slow in (np.int64(3), np.uint64(3)):
        assert same_values(pool.AC(period_fast=2, period_slow=slow, period_signal=2).ac,
                           reference.ac)
    for signal in (np.int64(2), np.int16(2)):
        assert same_values(pool.AC(period_fast=2, period_slow=3, period_signal=signal).ac,
                           reference.ac)


# ----------------------------------------------------- invalid parameters and cache safety

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(2.0, id='float-equal-two'),
    pytest.param(5.0, id='float-equal-five'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param('2', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-3, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
]


def _warmed_pool():
    frame = build_frame(medians_series(12))
    pool = offline_pool(frame)
    warm = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    return pool, frame, warm


@pytest.mark.parametrize('parameter', PERIOD_NAMES)
@pytest.mark.parametrize('value', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(parameter, value):
    pool, frame, warm = _warmed_pool()
    kwargs = {'period_fast': 2, 'period_slow': 3, 'period_signal': 2, parameter: value}
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.AC(**kwargs)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    # A rejected call must not reuse, and must not damage, the warmed result.
    after = pool.AC(period_fast=2, period_slow=3, period_signal=2)
    assert same_values(after.ac, warm.ac)
    assert not tolerance_problems(after.ac, ac_oracle(mids_of(offline_ohlcv(pool)), 2, 3, 2))


@pytest.mark.parametrize('fast, slow, signal', [
    pytest.param(5, 5, 5, id='fast-equals-slow'),
    pytest.param(3, 3, 2, id='adjacent-fast-slow-equal'),
    pytest.param(6, 5, 5, id='fast-above-slow'),
    pytest.param(34, 5, 5, id='defaults-swapped'),
])
def test_period_fast_must_stay_below_period_slow(fast, slow, signal):
    pool, _, _ = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.AC(period_fast=fast, period_slow=slow, period_signal=signal)


def test_invalid_alias_never_returns_a_cached_answer():
    pool, frame, warm = _warmed_pool()
    mids = mids_of(offline_ohlcv(pool))
    for alias in (True, 1.0, np.bool_(True), 0, -1, '2'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.AC(period_fast=alias, period_slow=3, period_signal=2)
    three = pool.AC(period_fast=2, period_slow=3, period_signal=3)
    assert not tolerance_problems(three.ac, ac_oracle(mids, 2, 3, 3))
    assert vector_problems(three.ac, warm.ac), 'signal=3 silently returned the signal=2 cache'


def test_unhashable_int_subclass_is_rejected_before_normalization_and_cache(monkeypatch):
    class Period(int):
        __hash__ = None

    pool, _, _ = _warmed_pool()
    warm = pool.AC(period_fast=2, period_slow=3, period_signal=2).ac.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('unhashable period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for parameter in PERIOD_NAMES:
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.AC(**{'period_fast': 2, 'period_slow': 3, 'period_signal': 2,
                           parameter: Period(2)})
    assert same_values(pool.AC(period_fast=2, period_slow=3, period_signal=2).ac, warm)


@pytest.mark.parametrize('parameter', PERIOD_NAMES)
@pytest.mark.parametrize('flag', [True, False, np.bool_(True), np.bool_(False)])
def test_bool_scalars_are_rejected_before_the_cache(monkeypatch, parameter, flag):
    # bool cannot be subclassed in Python. Exercise the actual public scalar types.
    pool, _, _ = _warmed_pool()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('unhashable period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.AC(**{'period_fast': 2, 'period_slow': 3, 'period_signal': 2,
                       parameter: flag})


# ------------------------------------------------------------------- huge periods

@pytest.mark.parametrize('periods', [
    pytest.param((5, 2 ** 64, 5), id='slow-beyond-uint64'),
    pytest.param((5, 34, 2 ** 64), id='signal-beyond-uint64'),
    pytest.param((2 ** 64, 2 ** 64 + 1, 5), id='both-ends-beyond-uint64'),
    pytest.param((5, 34, 2 ** 63), id='signal-int64-overflow-zone'),
    pytest.param((5, np.uint64(2 ** 64 - 1), 5), id='slow-uint64-max'),
    pytest.param((5, 2 ** 40, 5), id='slow-bigger-than-any-history'),
])
def test_huge_valid_period_is_all_nan_without_overflow(periods):
    medians = medians_series(12)
    pool = offline_pool(build_frame(medians))
    warm = pool.AC(period_fast=2, period_slow=3, period_signal=2).ac.copy()

    result = pool.AC(period_fast=periods[0], period_slow=periods[1], period_signal=periods[2])
    assert result.ac.shape == (len(medians),)
    assert result.ac.dtype == np.dtype('float64')
    assert np.all(np.isnan(result.ac)), 'no history of this length may warm such periods'
    assert np.array_equal(time_of(result), time_of(offline_ohlcv(pool)))
    for name, value in zip(PERIOD_NAMES, periods):
        stored = result.parameters[name]
        assert stored == int(value), f'{name}={stored!r} lost the requested period'
    assert same_values(pool.AC(period_fast=2, period_slow=3, period_signal=2).ac, warm)


def test_huge_period_on_long_history_still_has_no_finite_value():
    medians = medians_series(60)
    pool = offline_pool(build_frame(medians))
    result = pool.AC(period_fast=5, period_slow=34, period_signal=2 ** 40)
    assert np.all(np.isnan(result.ac))
    assert result.parameters['period_signal'] == 2 ** 40


# ------------------------------------------------------- declaration, help and catalog

def test_ac_is_listed_and_documented():
    assert 'AC' in lti.indicators_list()
    assert 'AC(' in str(lti.help(2)), 'AC is missing from the indicator help'


def _ac_module():
    return __import__('live_trading_indicators.indicators_set.AC', fromlist=['DRAWING'])


@pytest.mark.parametrize('periods', [
    pytest.param((2, 3, 2), id='contract'),
    pytest.param((5, 34, 5), id='defaults'),
])
def test_drawing_declares_one_ac_output_on_its_own_panel(periods):
    module = _ac_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'ac', \
        module.OUTPUT_SERIES

    frame = build_frame(medians_series(60))
    pool = offline_pool(frame)
    result = pool.AC(period_fast=periods[0], period_slow=periods[1], period_signal=periods[2])
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['ac'], metadata['series']
    scale = metadata['series']['ac']['scale']
    assert scale not in (None, 'price', 'volume'), 'AC must live on a panel of its own'

    histogram = next((layer for layer in metadata['layers']
                      if layer['kind'] == 'bars' and layer.get('field') == 'ac'), None)
    assert histogram is not None, f'the ac histogram layer is missing from {metadata["layers"]}'
    assert histogram.get('color_by') == 'increment', 'the spec pins the standard increment hint'
    assert (histogram.get('panel') or scale) not in (None, 'price', 'volume')
    zero_level = next((layer for layer in metadata['layers']
                       if layer['kind'] == 'level' and layer['value'] == 0
                       and layer.get('scale') == scale), None)
    assert zero_level is not None, f'no zero level on the ac panel: {metadata["layers"]}'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['ac'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'ac'}, numeric


def test_plot_draws_ac_histogram_on_its_own_panel():
    frame = build_frame(medians_series(60))
    pool = offline_pool(frame)
    result = pool.AC()
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'AC must add a panel of its own'
        # Increment coloring needs both this value and the preceding value.
        # The first warmed bar follows NaN and has no known increment to paint.
        finite = np.isfinite(result.ac)
        painted = finite & np.r_[True, finite[:-1]]
        heights = np.sort(result.ac[painted])
        assert heights.size > 0, 'the fixture needs drawable increments'

        def bar_heights(axis):
            # The accepted painter also creates an invisible NaN patch at time[0]
            # (its initial increment is zero). Judge only visible numeric bars.
            return np.sort(np.array([patch.get_height() for patch in axis.patches
                                     if np.isfinite(patch.get_height())], dtype=np.float64))

        holders = [axis for axis in fig.axes[2:]
                   if bar_heights(axis).shape == heights.shape
                   and np.array_equal(bar_heights(axis), heights, equal_nan=True)]
        assert holders, 'the ac histogram was not drawn on an extra panel'
        from matplotlib.dates import date2num
        expected_x = np.sort(date2num(result.time[painted]))
        for axis in holders:
            centers = np.sort([bar.get_x() + bar.get_width() / 2 for bar in axis.patches
                               if np.isfinite(bar.get_height())])
            assert sum(not np.isfinite(bar.get_height()) for bar in axis.patches) == int(not finite[0])
            np.testing.assert_allclose(centers, expected_x, rtol=0, atol=1e-9)
        for axis in fig.axes[:2]:
            assert not (bar_heights(axis).shape == heights.shape
                        and np.array_equal(bar_heights(axis), heights, equal_nan=True)), \
                'the ac histogram overlays the price or volume panel'
        zero_lines = [line for axis in holders for line in axis.lines
                      if np.asarray(line.get_ydata()).size > 0
                      and np.all(np.asarray(line.get_ydata()) == 0.0)]
        assert zero_lines, 'the declared zero level was not drawn on the ac panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


# ------------------------------------------------------------- real online local path

def distinct_fields(index):
    """Five OHLCV fields with independent shapes and non-constant mid offsets."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


BARS_PER_DAY = 1440


def minute_rows(count=BARS_PER_DAY):
    """A complete UTC day of 1m bars: LTI gets a full grid, so nothing is restored."""
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return [(utc(START) + position * MINUTE,
             *(float(fields[value][position]) for value in
               ('open', 'high', 'low', 'close', 'volume')))
            for position in range(count)]


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'ac-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def row_axis(rows, begin=0, stop=None):
    return np.array([row[0] for row in rows[begin:stop]], dtype='datetime64[ms]')


def row_column(rows, index):
    return np.array([row[index] for row in rows], dtype=np.float64)


def online_mids(pool):
    """The candle mids of the table LTI produced from SQLite: AC's only allowed source."""
    return mids_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')))


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path (adapter -> LTI SQLite -> OHLCV reader): the
    # columns must arrive unchanged before any accelerator arithmetic is judged.
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    assert same_values(mids_of(ohlcv), (row_column(rows, 2) + row_column(rows, 3)) / 2.0)


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    result = pool.AC(SYMBOL, '1m', START, START)
    problems = tolerance_problems(result.ac, ac_oracle(online_mids(pool), *DEFAULTS))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    if first_finite(result.ac) != 37:
        problems.append(f'first finite bar={first_finite(result.ac)} expected 37')
    parameters = dict(result.parameters or {})
    if (parameters.get('period_fast'), parameters.get('period_slow'),
            parameters.get('period_signal')) != DEFAULTS:
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must also follow from the adapter rows, not only from LTI's table.
    adapter_mids = (row_column(rows, 2) + row_column(rows, 3)) / 2.0
    assert not tolerance_problems(result.ac, ac_oracle(adapter_mids, *DEFAULTS))


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    oracle_full = ac_oracle(online_mids(pool), 2, 3, 2)
    full = pool.AC(SYMBOL, '1m', START, START, period_fast=2, period_slow=3, period_signal=2)
    sliced = pool.AC(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                     period_fast=2, period_slow=3, period_signal=2)
    problems = tolerance_problems(sliced.ac, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.ac[0]), 'warmup was reset at the slice boundary'
    assert same_values(sliced.ac, full.ac[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    mids = online_mids(pool)
    warm = pool.AC(SYMBOL, '1m', START, START, period_fast=2, period_slow=3, period_signal=2)
    assert not tolerance_problems(warm.ac, ac_oracle(mids, 2, 3, 2))
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '2'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.AC(SYMBOL, '1m', START, START, period_fast=alias, period_slow=3,
                    period_signal=2)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.AC(SYMBOL, '1m', START, START, period_fast=3, period_slow=3, period_signal=2)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert same_values(pool.AC(SYMBOL, '1m', START, START, period_fast=2, period_slow=3,
                               period_signal=2).ac, warm.ac)
    other = pool.AC(SYMBOL, '1m', START, START, period_fast=2, period_slow=3, period_signal=3)
    assert not tolerance_problems(other.ac, ac_oracle(mids, 2, 3, 3))
    assert vector_problems(other.ac, warm.ac), 'different parameters returned one cache entry'
    numpy_int = pool.AC(SYMBOL, '1m', START, START, period_fast=np.int64(2), period_slow=3,
                        period_signal=np.uint64(2))
    assert same_values(numpy_int.ac, warm.ac)
