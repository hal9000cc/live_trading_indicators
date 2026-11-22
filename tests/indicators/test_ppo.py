"""Independent TASK-044 Percentage Price Oscillator (PPO) checks written from the approved
contract only.

Two heterogeneous oracles back every number:

* the verbatim contract vector: close [10,10,30,10] with (1,2,2) and both types sma must give
  ppo [NaN,0,50,-50], signal [NaN,NaN,25,0], hist [NaN,NaN,25,-50], plus three more hand-built
  tables (zero slow denominator, a price gap with restore off, an early ema0 seed);
* an independent pure Python scalar oracle: complete-window ``math.fsum`` means, EMA recursions
  with the seeded alpha 2/(N+1) (and 1/N for mma), WMA weights 1..N, all applied per maximal run
  of defined values, then the percent ratio once, then the signal average of the finished percent
  row. LTI code is never the expected value.

Contract semantics under test (kanon TASK-044, docs/tasks/percentage-price-oscillator.md):

- ppo = 100*(fast-slow)/slow with fast/slow MA of the selected OHLCV field on the FULL history;
  normalization happens BEFORE smoothing, the factor is applied exactly once; a zero slow or an
  undefined input gives NaN (masked NumPy division, local errstate, the caller's np.geterr is
  untouched). signal = MA(ppo), hist = ppo - signal.
- Every PPO smoothing restarts its warmup on the next defined run after a gap, and the gap bar
  itself is NaN - this overrides the global carry semantics of the old kernels (wma carries across
  gaps, bare ema sticks at NaN).
- Integer periods 1 <= period_short < period_long and period_signal >= 0 validated BEFORE the
  cache lookup (MOM/BBW/AC convention): bools, floats, zeros/negatives, unhashable int/str
  subclasses and np.timedelta64 (an np.integer subclass whose dtype.kind is 'm') are rejected as
  LTIExceptionBadParameterValue; signed/unsigned NumPy integers and plain ints are kept without
  poisoning the cache key; huge periods answer all-NaN of their own length without overflow.
- period_signal=0 creates the ppo row only (no signal/hist arrays, no extra layers, no extra
  metadata series; the legacy output_series stays the static potential-rows declaration, the
  ADL/BBW convention); a positive period_signal always gives all three rows, even all-NaN ones.
- Slices keep the prehistory (full calculation before the trim); short segments keep their length
  and NaN instead of raising TooLittleData; ema/mma use the SMA seed, ema0/mma0 the first-known
  seed; ppo and signal draw as lines, hist as bars, one shared percent panel with a zero level.

Baseline split on the approved base (no PPO module yet): the oracle, control, hazard and
online-harness tests below are green; every public PPO call raises
LTIExceptionIndicatorNotFound (or a ModuleNotFoundError on the DRAWING import) and the two strict
catalog tests fail on the missing module - that split is recorded in the task evidence.

Limits: LTI sums windows in its own order (np.convolve), so oracle-derived finite values are
compared with an absolute tolerance of 1e-9 (plus 1e-12 relative); dtype, length, time axis and
the NaN mask must match bit-exactly. Bitwise equality is used only where any implementation of
the spec must agree: the dyadic contract vector, x-x zeros (period_signal=1, hist after an equal
signal), power-of-two scale invariance of a ratio and slice-versus-full answers.
"""
import itertools
import math
import warnings

import matplotlib
matplotlib.use('Agg', force=True)
from matplotlib.dates import date2num
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource

SYMBOL = 'ppo/test'
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'

# Verbatim vectors of the approved acceptance criteria.
CLOSES_MANUAL = (10., 10., 30., 10.)
PPO_MANUAL = (math.nan, 0., 50., -50.)
SIGNAL_MANUAL = (math.nan, math.nan, 25., 0.)
HIST_MANUAL = (math.nan, math.nan, 25., -50.)

# Hand-built tables (derivations in API.md of the task evidence).
VOLUME_ZERO_TAPE = (4., 2., 0., 0., 6., 8., 4., 2.)
GAP_CLOSES = (10., 20., math.nan, 30., 50., 20.)
EMA0_CLOSES = (10., 20., 30.)

DEFAULTS = (12, 26, 9)
PERIOD_NAMES = ('period_short', 'period_long', 'period_signal')
PPO_PARAMETERS = (*PERIOD_NAMES, 'ma_type', 'ma_type_signal', 'value')
ROW_NAMES = ('ppo', 'signal', 'hist')
MA_TYPES = ('ema', 'sma', 'mma', 'ema0', 'mma0', 'wma')


# ------------------------------------------------------------------------------- oracle

def _runs(values):
    """Maximal runs of defined values: (start_index, [values])."""
    result, current, start = [], [], None
    for index, value in enumerate(values):
        if math.isnan(value):
            if current:
                result.append((start, current))
            current, start = [], None
        else:
            if start is None:
                start = index
            current.append(float(value))
    if current:
        result.append((start, current))
    return result


def _ma_run(values, period, ma_type):
    """The MA of one NaN-free run: warmup stays NaN, a run shorter than the window stays NaN."""
    out = [math.nan] * len(values)
    if ma_type in ('sma', 'ema', 'mma') and period > len(values):
        return out
    if ma_type == 'sma':
        for index in range(period - 1, len(values)):
            out[index] = math.fsum(values[index - period + 1:index + 1]) / period
    elif ma_type == 'wma':
        divisor = period * (period + 1) / 2
        for index in range(period - 1, len(values)):
            window = values[index - period + 1:index + 1]
            out[index] = math.fsum(weight * value
                                   for weight, value in enumerate(window, start=1)) / divisor
    elif ma_type in ('ema', 'mma', 'ema0', 'mma0'):
        alpha = 2.0 / (period + 1) if ma_type in ('ema', 'ema0') else 1.0 / period
        first = period - 1
        if ma_type in ('ema', 'mma'):  # seeded by the first complete SMA window
            out[first] = math.fsum(values[:period]) / period
        else:  # ema0/mma0: the first known value is the seed, no window is required
            out[0] = values[0]
            first = 0
        for index in range(first + 1, len(values)):
            out[index] = values[index] * alpha + out[index - 1] * (1.0 - alpha)
    else:
        raise ValueError(ma_type)
    return out


def _ma_segments(values, period, ma_type):
    """MA over maximal defined runs: gap bars are NaN and every next run re-warms up."""
    out = [math.nan] * len(values)
    for start, run in _runs(values):
        for offset, value in enumerate(_ma_run(run, period, ma_type)):
            out[start + offset] = value
    return out


def ppo_oracle(source, period_short, period_long, period_signal,
               ma_type='ema', ma_type_signal='ema'):
    """Percent ratio first, smoothing second; zero slow divides to NaN; signal over percents."""
    source = [float(value) for value in source]
    fast = _ma_segments(source, period_short, ma_type)
    slow = _ma_segments(source, period_long, ma_type)
    ppo = [math.nan if math.isnan(fast[index]) or math.isnan(slow[index]) or slow[index] == 0.0
           else 100.0 * (fast[index] - slow[index]) / slow[index]
           for index in range(len(source))]
    if period_signal == 0:
        return ppo, None, None
    signal = _ma_segments(ppo, period_signal, ma_type_signal)
    hist = [math.nan if math.isnan(ppo[index]) or math.isnan(signal[index])
            else ppo[index] - signal[index] for index in range(len(source))]
    return ppo, signal, hist


def arr(values):
    return np.array(values, dtype=np.float64)


# --------------------------------------------------------------------------- comparators

def vector_problems(actual, expected):
    """Exact comparison of dtype, shape, NaN mask and bit-identical finite values."""
    if not isinstance(actual, np.ndarray):
        return [f'type={type(actual).__name__} expected numpy.ndarray']
    problems = []
    if actual.dtype != np.dtype('float64'):
        problems.append(f'dtype={actual.dtype} expected float64')
        if actual.dtype.kind not in 'iufc':
            return problems  # not even numeric: no NaN mask can be read from it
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
    """Same structure as vector_problems; finite values may differ by the summation order."""
    expected = np.asarray(expected, dtype=np.float64)
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        first = int(np.flatnonzero(np.isnan(actual) != np.isnan(expected))[0])
        return [f'nan_mask index={first} differs']
    finite = ~np.isnan(expected)
    if not finite.any():
        return []
    delta = float(np.max(np.abs(actual[finite] - expected[finite])
                         - 1e-12 * np.abs(expected[finite])))
    return [] if delta <= atol else [f'delta={delta!r} exceeds atol={atol!r}']


def same_values(left, right):
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def first_finite(values):
    positions = np.flatnonzero(np.isfinite(values))
    return None if positions.size == 0 else int(positions[0])


def numeric_rows(result):
    return {key for key, value in result.data.items()
            if isinstance(value, np.ndarray) and value.dtype.kind in 'iufc'}


def as_float_axis(values):
    values = np.asarray(values)
    if np.issubdtype(values.dtype, np.datetime64):
        values = date2num(values)
    return np.asarray(values, dtype=np.float64)


# ------------------------------------------------------------------------------ fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def price_frame(closes, *, volumes=None, nan_rows=()):
    """Valid bars with open=high=low=close; controlled empty rows stay empty (restore off)."""
    closes = np.asarray(closes, dtype=np.float64)
    count = closes.size
    frame = pd.DataFrame({
        'time': pd.date_range(START, periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': closes, 'high': closes, 'low': closes, 'close': closes,
        'volume': (np.asarray(volumes, dtype=np.float64) if volumes is not None
                   else np.full(count, 5.0)),
    })
    for row in nan_rows:
        frame.loc[row, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[row, 'volume'] = 0.0
    return frame


def distinct_fields(index):
    """Five OHLCV fields with independent shapes, so a hard-coded column cannot pass as value."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_frame(count=60):
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return pd.DataFrame({'time': pd.date_range(START, periods=count,
                                               freq=pd.to_timedelta(MINUTE)), **fields})


def scaled_frame(frame, factor):
    scaled = frame.copy(deep=True)
    for column in ('open', 'high', 'low', 'close', 'volume'):
        scaled[column] = scaled[column] * factor
    return scaled


def volume_frame(volumes, *, ohlc=100.0):
    """Positive constant OHLC around an explicit volume tape for value='volume' checks."""
    volumes = np.asarray(volumes, dtype=np.float64)
    count = volumes.size
    return pd.DataFrame({
        'time': pd.date_range(START, periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': np.full(count, ohlc), 'high': np.full(count, ohlc + 3.0),
        'low': np.full(count, ohlc - 2.0), 'close': np.full(count, ohlc + 1.0),
        'volume': volumes,
    })


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def ppo_parameters(result):
    return dict(result.parameters or {})


def assert_ppo_rows(result, source, periods, types, *, time_axis, label, value='close',
                    bit_exact=False):
    """Shared contract of every PPO answer: oracle rows, axis, length, dtype, parameters."""
    short, long_, signal = periods
    ma_type, ma_type_signal = types
    expected = ppo_oracle(source, short, long_, signal, ma_type, ma_type_signal)
    compare = vector_problems if bit_exact else tolerance_problems
    problems = list(compare(result.ppo, arr(expected[0])))
    if signal:
        problems += list(compare(result.signal, arr(expected[1])))
        problems += list(compare(result.hist, arr(expected[2])))
    if len(result) != len(source):
        problems.append(f'length={len(result)} expected {len(source)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = ppo_parameters(result)
    assert set(parameters) == set(PPO_PARAMETERS), f'{label}: parameters={sorted(parameters)}'
    for name, expected_value in zip(PPO_PARAMETERS, (*periods, *types, value)):
        if parameters[name] != expected_value:
            problems.append(f'parameter {name}={parameters[name]!r} expected {expected_value!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def metadata_panels(metadata):
    """Resolve every drawn layer's panel exactly the way the plot layout does."""
    series = metadata['series']
    panels = {}
    for layer in metadata['layers']:
        if layer['kind'] in ('line', 'bars'):
            field = layer['field']
            panels[field] = (layer.get('panel') or series[field]['scale']
                             or layer.get('group') or 'price')
        elif layer['kind'] == 'level':
            panels[f"level:{layer['value']!r}"] = layer['scale']
    return panels


# ---------------------------------------------------------- base-green oracle self checks

def test_oracle_reproduces_the_contract_vector():
    ppo, signal, hist = ppo_oracle(CLOSES_MANUAL, 1, 2, 2, 'sma', 'sma')
    assert vector_problems(arr(ppo), arr(PPO_MANUAL)) == []
    assert vector_problems(arr(signal), arr(SIGNAL_MANUAL)) == []
    assert vector_problems(arr(hist), arr(HIST_MANUAL)) == []


def test_oracle_reproduces_the_hand_built_tables():
    # Zero slow denominator: every source bar is defined, NaN comes only from the division.
    ppo, signal, hist = ppo_oracle(VOLUME_ZERO_TAPE, 1, 2, 2, 'sma', 'sma')
    assert np.array_equal(np.isnan(ppo), [1, 0, 0, 1, 0, 0, 0, 0])
    assert ppo[2] == -100.0 and ppo[4] == 100.0  # dyadic: bit-exact
    for index, value in ((1, -100 / 3), (5, 100 / 7), (6, -100 / 3), (7, -100 / 3)):
        assert abs(ppo[index] - value) < 1e-9, (index, ppo[index])
    assert np.array_equal(np.isnan(signal), [1, 1, 0, 1, 1, 0, 0, 0])
    for index, value in ((2, -200 / 3), (5, 400 / 7), (6, -200 / 21), (7, -100 / 3)):
        assert abs(signal[index] - value) < 1e-9, (index, signal[index])
    assert hist[7] == 0.0 and abs(hist[2] + 100 / 3) < 1e-9 and abs(hist[5] + 300 / 7) < 1e-9

    # A price gap (empty bar with restore off): the next run re-warms from scratch.
    ppo, signal, hist = ppo_oracle(GAP_CLOSES, 2, 3, 2, 'sma', 'sma')
    assert np.array_equal(np.isnan(ppo), [1, 1, 1, 1, 1, 0])
    assert abs(ppo[5] - 5.0) < 1e-9, '100*(35 - 100/3) / (100/3) is 5 percent'
    assert all(math.isnan(value) for value in signal + hist)

    # ema0 seeds at the first known bar, no SMA warmup is imposed on it.
    ppo, signal, hist = ppo_oracle(EMA0_CLOSES, 1, 2, 2, 'ema0', 'ema0')
    assert ppo[0] == 0.0 and signal[0] == 0.0 and hist[0] == 0.0
    assert abs(ppo[1] - 20.0) < 1e-9 and abs(ppo[2] - 400 / 23) < 1e-9
    assert abs(signal[1] - 40 / 3) < 1e-9


def test_oracle_default_landmarks_and_short_runs():
    prices = [100.0 + 4.0 * math.sin(index / 3.0) + 0.25 * (index % 7) for index in range(80)]
    ppo, signal, hist = ppo_oracle(prices, 12, 26, 9)
    assert first_finite(arr(ppo)) == 25, 'the first ppo is the 26th bar'
    assert first_finite(arr(signal)) == 33, 'the first signal/hist is the 34th bar'
    assert first_finite(arr(hist)) == 33
    # A history shorter than the full slow window never warms up.
    ppo, signal, hist = ppo_oracle(prices[:25], 12, 26, 9)
    assert all(math.isnan(value) for value in ppo + signal + hist)
    # period_signal=0 answers the percent row only.
    only, no_signal, no_hist = ppo_oracle(prices, 12, 26, 0)
    assert no_signal is None and no_hist is None
    assert vector_problems(arr(only), arr(ppo_oracle(prices, 12, 26, 9)[0])) == []
    # period 1 is the identity of every kernel kind.
    for ma_type in MA_TYPES:
        ppo, signal, hist = ppo_oracle(VOLUME_ZERO_TAPE, 1, 2, 1, 'sma', ma_type)
        for index, value in enumerate(ppo):
            assert (math.isnan(signal[index]) if math.isnan(value)
                    else signal[index] == value and hist[index] == 0.0), ma_type
    # A period beyond the history keeps the run NaN without any allocation-time explosion.
    ppo, signal, hist = ppo_oracle(prices[:12], 5, 2 ** 64, 9)
    assert all(math.isnan(value) for value in ppo + signal + hist)


# ----------------------------------------------------------- base-green mutation controls

def test_control_catches_wrong_denominator_and_missing_normalization():
    prices = [100.0 + 4.0 * math.sin(index / 3.0) + 0.25 * (index % 7) for index in range(60)]
    correct = arr(ppo_oracle(prices, 12, 26, 9)[0])
    fast = _ma_segments(prices, 12, 'ema')
    slow = _ma_segments(prices, 26, 'ema')
    by_fast = arr([math.nan if math.isnan(f) or math.isnan(s) or f == 0.0 else 100.0 * (f - s) / f
                   for f, s in zip(fast, slow)])
    assert tolerance_problems(by_fast, correct), 'dividing by the fast average is indistinguishable'
    unnormalized = arr([math.nan if math.isnan(f) or math.isnan(s) else f - s
                        for f, s in zip(fast, slow)])  # MACD-style: price difference, no /slow
    assert tolerance_problems(unnormalized, correct), 'an unnormalized difference is indistinguishable'
    scaled = arr([8.0 * value if not math.isnan(value) else math.nan for value in unnormalized])
    assert tolerance_problems(scaled, correct), 'a scale-dependent percent row is indistinguishable'


def test_control_catches_normalization_after_smoothing_and_double_hundred():
    prices = [100.0 + 4.0 * math.sin(index / 3.0) + 0.25 * (index % 7) for index in range(60)]
    correct_ppo, correct_signal, correct_hist = map(arr, ppo_oracle(prices, 12, 26, 9))
    fast = _ma_segments(prices, 12, 'ema')
    slow = _ma_segments(prices, 26, 'ema')
    raw = [math.nan if math.isnan(f) or math.isnan(s) else f - s for f, s in zip(fast, slow)]
    # smoothing the price difference and normalizing the SMOOTHED row afterwards
    signal_after = _ma_segments(raw, 9, 'ema')
    wrong_signal = arr([math.nan if math.isnan(s) or math.isnan(v) or v == 0.0
                        else 100.0 * s / v for s, v in zip(signal_after, slow)])
    assert tolerance_problems(wrong_signal, correct_signal), \
        'normalizing after the signal smoothing is indistinguishable'
    assert tolerance_problems(arr(_ma_segments(prices, 9, 'ema')), correct_signal), \
        'smoothing a price average is indistinguishable from smoothing the percents'
    doubled = arr([value * 100.0 if not math.isnan(value) else math.nan
                   for value in correct_ppo])  # the factor applied twice
    assert tolerance_problems(doubled, correct_ppo), 'a double 100 is indistinguishable'
    assert tolerance_problems(correct_hist, correct_ppo), 'hist equals ppo on this fixture'


def _ppo_only(prices, short, long_, ma_type):
    fast = _ma_segments(prices, short, ma_type)
    slow = _ma_segments(prices, long_, ma_type)
    return [math.nan if math.isnan(f) or math.isnan(s) or s == 0.0 else 100.0 * (f - s) / s
            for f, s in zip(fast, slow)]


def test_control_catches_wrong_seed_alpha_and_off_by_one():
    prices = [100.0 + 4.0 * math.sin(index / 3.0) + 0.25 * (index % 7) for index in range(60)]
    correct_ppo = arr(ppo_oracle(prices, 12, 26, 9)[0])
    # a wrong EMA alpha (1/N instead of 2/(N+1)) on both legs
    assert tolerance_problems(arr(_ppo_only(prices, 12, 26, 'mma')), correct_ppo), \
        'the mma alpha is indistinguishable from ema'
    # ema0 early seed is a different row, not the default warmup
    ema0 = arr(ppo_oracle(prices, 12, 26, 9, 'ema0', 'ema0')[0])
    assert tolerance_problems(ema0, correct_ppo), 'ema0 cannot be distinguished from seeded ema'
    assert first_finite(correct_ppo) == 25
    early = correct_ppo.copy()
    early[24] = 0.5  # warming up one bar too early
    assert vector_problems(early, correct_ppo), 'an early first ppo went unnoticed'
    late = correct_ppo.copy()
    late[25] = math.nan  # waiting one bar too long
    assert vector_problems(late, correct_ppo), 'a missing first ppo bar went unnoticed'
    # the mma signal (alpha 1/N) differs from the ema signal over the same percents
    _, signal_ema, _ = ppo_oracle(prices, 12, 26, 9)
    _, signal_mma, _ = ppo_oracle(prices, 12, 26, 9, 'ema', 'mma')
    assert tolerance_problems(arr(signal_mma), arr(signal_ema)), \
        'the signal alpha is indistinguishable'


def test_control_catches_carry_instead_of_warmup_restart():
    # The gap table under the contract's re-warm rule vs three plausible wrong global rules.
    spec_ppo = arr(ppo_oracle(GAP_CLOSES, 2, 3, 2, 'sma', 'sma')[0])
    assert np.array_equal(np.isnan(spec_ppo), [1, 1, 1, 1, 1, 0])
    # a global rule that still lands a number one bar after the gap (no re-warmup)
    carried = spec_ppo.copy()
    carried[4] = 33.3
    assert vector_problems(carried, spec_ppo), 'a missing gap re-warmup went unnoticed'
    # treating the empty bar as if it carried the previous price
    filled = arr(ppo_oracle([10., 20., 20., 30., 50., 20.], 2, 3, 2, 'sma', 'sma')[0])
    assert vector_problems(filled, spec_ppo), 'a gap bar filled from the previous price'
    # sticky NaN wider than the contract's poison zone (on the volume table, bar 4 is defined)
    volume_spec = arr(ppo_oracle(VOLUME_ZERO_TAPE, 1, 2, 2, 'sma', 'sma')[0])
    sticky = volume_spec.copy()
    sticky[4] = math.nan
    assert vector_problems(sticky, volume_spec), 'a too wide hole went unnoticed'
    # the segmented wma answer across a gap differs from the kernel's global carry answer:
    # a carried bar 3 would be 100*(26.67-23.33)/23.33, bar 4 100*(43.33-38.33)/38.33
    ppo_wma = arr(ppo_oracle(GAP_CLOSES, 2, 3, 2, 'wma', 'wma')[0])
    assert np.array_equal(np.isnan(ppo_wma), [1, 1, 1, 1, 1, 0]), \
        'the segmented wma oracle no longer restarts warmups'


def test_control_catches_slice_warmup_reset():
    prices = [100.0 + 4.0 * math.sin(index / 3.0) + 0.25 * (index % 7) for index in range(60)]
    full = arr(ppo_oracle(prices, 12, 26, 9)[0])
    # a slice computed from scratch resets the ema warmup and loses the prehistory
    from_scratch = arr(ppo_oracle(prices[30:], 12, 26, 9)[0])
    assert vector_problems(from_scratch, full[30:]), 'a warmup reset at a slice start is invisible'
    assert first_finite(from_scratch) == 25 and first_finite(full[30:]) == 0
    trimmed = full[~np.isnan(full)]  # dropping the NaN prefix instead of keeping it
    assert vector_problems(trimmed, full), 'a trimmed output kept the same shape'
    assert tolerance_problems(trimmed, full), 'trimming was not detected by tolerance checks'


def test_control_catches_mask_dtype_and_signal0_leak_mutations():
    expected = arr(PPO_MANUAL)
    flipped = np.where(np.isnan(expected), 0.0, expected)  # NaN rows became numbers
    assert vector_problems(flipped, expected), 'an inverted NaN mask is indistinguishable'
    shorter = expected[1:]
    assert vector_problems(shorter, expected), 'a shorter answer kept the same shape'
    typed = np.asarray([str(value) for value in expected])
    assert vector_problems(typed, expected), 'a non-float answer is indistinguishable'
    # the signal=0 switch must be structurally distinguishable from the full result
    with_signal = {'ppo', 'signal', 'hist'}
    only_ppo = {'ppo'}
    assert only_ppo < with_signal
    # an input-frame mutation is visible to the equality helper the public tests use
    frame = price_frame(CLOSES_MANUAL)
    mutated = frame.copy(deep=True)
    mutated.loc[1, 'close'] = 12.5
    with pytest.raises(AssertionError):
        pd.testing.assert_frame_equal(frame, mutated)


def test_raw_cache_key_collision_hazard_is_real():
    """The pool cache keys raw keyword arguments, so True, 2.0, np.int64(2) and 2 are ONE key
    until the indicator normalizes them; unhashable objects explode on the lookup itself."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')

    def kwargs(**overrides):
        values = {'period_short': 2, 'period_long': 3, 'period_signal': 2,
                  'ma_type': 'ema', 'ma_type_signal': 'ema', 'value': 'close'}
        values.update(overrides)
        return values

    warmed = key('PPO', None, timeframe, kwargs(period_short=3, period_signal=1))
    cache = {warmed: 'warmed (3, 3, 1) result'}
    for alias in (3.0, np.int64(3), np.uint64(3)):
        candidate = key('PPO', None, timeframe, kwargs(period_short=alias, period_signal=1))
        assert candidate == warmed and hash(candidate) == hash(warmed)
        assert cache.get(candidate) == 'warmed (3, 3, 1) result'
    # bool hashes and compares as its integer value: period_signal True is the key of signal=1
    bool_key = key('PPO', None, timeframe, kwargs(period_short=3, period_signal=True))
    assert bool_key == warmed and cache.get(bool_key) == 'warmed (3, 3, 1) result'
    assert key('PPO', None, timeframe, kwargs(period_short=2, period_signal=1)) \
        != warmed, 'a genuinely different period must be a different key'
    with pytest.raises(TypeError):
        cache[key('PPO', None, timeframe, kwargs(period_signal=[2]))] = 'never'


def test_numpy_timedelta_integer_hazard_is_real():
    # np.timedelta64 IS an np.integer subclass: an isinstance gate alone would accept it and
    # poison the cache key; only the dtype.kind in ('i','u') gate separates it from true ints.
    assert isinstance(np.timedelta64(2, 'm'), np.integer)
    assert np.timedelta64(2, 'm').dtype.kind == 'm'
    for value in (np.int64(2), np.int16(2), np.uint64(2), np.uint8(2)):
        assert isinstance(value, np.integer) and value.dtype.kind in ('i', 'u')


# ------------------------------------------------------------- public API: the contract

def test_manual_contract_vector_via_public_api():
    frame = price_frame(CLOSES_MANUAL)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.PPO(period_short=1, period_long=2, period_signal=2,
                      ma_type='sma', ma_type_signal='sma')
    problems = vector_problems(result.ppo, arr(PPO_MANUAL))
    problems += vector_problems(result.signal, arr(SIGNAL_MANUAL))
    problems += vector_problems(result.hist, arr(HIST_MANUAL))
    if len(result) != 4:
        problems.append(f'length={len(result)} expected 4')
    if result.ppo.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.ppo.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = ppo_parameters(result)
    if (parameters.get('period_short'), parameters.get('period_long'),
            parameters.get('period_signal')) != (1, 2, 2):
        problems.append(f'parameters={parameters}')
    assert not problems, 'manual vector: ' + '; '.join(problems)
    # the source table survives the call untouched
    pd.testing.assert_frame_equal(frame, untouched)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    assert np.array_equal(np.asarray(ohlcv.data['close'], dtype=np.float64), arr(CLOSES_MANUAL))


def test_default_parameters_and_landmark_bars():
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    result = pool.PPO()
    assert_ppo_rows(result, frame.close.to_numpy(dtype=np.float64), DEFAULTS, ('ema', 'ema'),
                    time_axis=time_of(frame), label='defaults')
    assert first_finite(result.ppo) == 25, 'the first ppo must be the 26th bar'
    assert first_finite(result.signal) == 33, 'the first signal must be the 34th bar'
    assert first_finite(result.hist) == 33, 'the first hist must be the 34th bar'
    parameters = ppo_parameters(result)
    assert parameters['ma_type'] == 'ema' and parameters['ma_type_signal'] == 'ema'
    assert parameters['value'] == 'close'
    # the default source is the close column, not volume: the volume row is a different answer
    volume_only = pool.PPO(value='volume')
    volume_expected = ppo_oracle(frame.volume.to_numpy(dtype=np.float64), *DEFAULTS)[0]
    assert tolerance_problems(volume_only.ppo, arr(volume_expected)) == []
    assert vector_problems(volume_only.ppo, result.ppo), 'close and volume are the same row here'


@pytest.mark.parametrize('value', ('open', 'high', 'low', 'close', 'volume'))
def test_selected_value_field_drives_both_moving_averages(value):
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = pool.PPO(period_short=3, period_long=9, period_signal=4,
                      ma_type='ema0', ma_type_signal='wma', value=value)
    assert ppo_parameters(result)['value'] == value
    expected = ppo_oracle(frame[value].to_numpy(dtype=np.float64), 3, 9, 4, 'ema0', 'wma')
    problems = tolerance_problems(result.ppo, arr(expected[0]))
    problems += tolerance_problems(result.signal, arr(expected[1]))
    problems += tolerance_problems(result.hist, arr(expected[2]))
    assert not problems, f'value={value}: ' + '; '.join(problems)
    # every field is a distinguishable answer on this fixture
    rows = {other: pool.PPO(period_short=3, period_long=9, period_signal=4,
                            ma_type='ema0', ma_type_signal='wma', value=other).ppo
            for other in ('open', 'high', 'low', 'close', 'volume')}
    for left, right in itertools.combinations(rows, 2):
        assert vector_problems(rows[left], rows[right]), f'{left} and {right} gave one answer'


def test_zero_slow_volume_recovers_ppo_and_signal():
    frame = volume_frame(VOLUME_ZERO_TAPE)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.PPO(period_short=1, period_long=2, period_signal=2,
                      ma_type='sma', ma_type_signal='sma', value='volume')
    assert_ppo_rows(result, np.asarray(VOLUME_ZERO_TAPE), (1, 2, 2), ('sma', 'sma'),
                    time_axis=time_of(frame), label='zero slow', value='volume')
    assert np.array_equal(np.isnan(result.ppo), [1, 0, 0, 1, 0, 0, 0, 0]), \
        'the zero-slow bar is NaN and the neighbors recover'
    assert result.ppo[2] == -100.0 and result.ppo[4] == 100.0
    # conditional signal NaN: the zero denominator poisons the signal, not the source
    assert np.array_equal(np.isnan(result.signal), [1, 1, 0, 1, 1, 0, 0, 0]), \
        'the signal must re-warm after the zero-slow hole'
    assert math.isnan(result.signal[4]), 'the first bar after the hole is still signal warmup'
    assert abs(result.signal[5] - 400 / 7) < 1e-9
    assert result.hist[7] == 0.0
    pd.testing.assert_frame_equal(frame, untouched)


def test_price_gap_restarts_warmup_without_toolittledata():
    frame = price_frame(GAP_CLOSES, nan_rows=(2,))
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    assert math.isnan(float(ohlcv.data['close'][2])), 'the controlled empty bar must survive'
    result = pool.PPO(period_short=2, period_long=3, period_signal=2,
                      ma_type='sma', ma_type_signal='sma')
    assert_ppo_rows(result, np.asarray(ohlcv.data['close'], dtype=np.float64),
                    (2, 3, 2), ('sma', 'sma'), time_axis=time_of(frame), label='price gap')
    assert np.array_equal(np.isnan(result.ppo), [1, 1, 1, 1, 1, 0]), \
        'the gap bar and the re-warming next run stay NaN until both windows complete'
    assert abs(result.ppo[5] - 5.0) < 1e-9
    assert np.all(np.isnan(result.signal)) and np.all(np.isnan(result.hist))
    assert numeric_rows(result) == set(ROW_NAMES), 'positive period_signal keeps all three rows'
    # the conditional hole of a zero denominator is a different shape than a missing price
    slow_zero = offline_pool(volume_frame((4., 2., 0., 0., 6., 8.))).PPO(
        period_short=1, period_long=2, period_signal=2, ma_type='sma', ma_type_signal='sma',
        value='volume')
    assert not np.array_equal(np.isnan(slow_zero.ppo), np.isnan(result.ppo)), \
        'price gaps and zero-slow holes must produce distinguishable masks'


def test_ema0_seeds_from_the_first_known_bar():
    frame = price_frame(EMA0_CLOSES)
    pool = offline_pool(frame)
    result = pool.PPO(period_short=1, period_long=2, period_signal=2,
                      ma_type='ema0', ma_type_signal='ema0')
    assert_ppo_rows(result, np.asarray(EMA0_CLOSES), (1, 2, 2), ('ema0', 'ema0'),
                    time_axis=time_of(frame), label='ema0 seed')
    assert result.ppo[0] == 0.0, 'ema0 is defined on the very first bar'
    assert result.signal[0] == 0.0 and result.hist[0] == 0.0
    assert abs(result.ppo[1] - 20.0) < 1e-9
    # the default seeded ema needs a full slow window: its first bar is still NaN
    seeded = pool.PPO(period_short=1, period_long=2, period_signal=2)
    assert math.isnan(seeded.ppo[0]) and math.isfinite(seeded.ppo[1])
    assert abs(seeded.ppo[2] - 20.0) < 1e-12, 'ema2 of [10,20,30]: seed 15, then 25, so 20 percent'
    assert vector_problems(result.ppo, seeded.ppo), 'ema0 answered like the seeded ema'


@pytest.mark.parametrize('ma_type, ma_type_signal, case', [
    pytest.param('ema', 'sma', 'prices', id='ema-signal-sma'),
    pytest.param('sma', 'ema', 'prices', id='sma-signal-ema'),
    pytest.param('ema0', 'wma', 'prices', id='ema0-signal-wma'),
    pytest.param('mma', 'mma0', 'prices', id='mma-signal-mma0'),
    pytest.param('wma', 'ema', 'prices', id='wma-signal-ema'),
    pytest.param('wma', 'wma', 'gap', id='wma-restart-not-carry'),
    pytest.param('ema', 'ema', 'gap', id='ema-restart-not-sticky'),
])
def test_ma_type_pairings_follow_the_oracle(ma_type, ma_type_signal, case):
    if case == 'gap':
        periods = (2, 3, 2)
        frame = price_frame(GAP_CLOSES, nan_rows=(2,))
        pool = offline_pool(frame, restore_empty_bars=False)
        column = np.asarray(
            pool.OHLCV.full_data(None, pool.offline_timeframe).data['close'], dtype=np.float64)
    else:
        periods = (3, 7, 3)
        frame = distinct_frame(70)
        pool = offline_pool(frame)
        column = frame.close.to_numpy(dtype=np.float64)
    result = pool.PPO(period_short=periods[0], period_long=periods[1],
                      period_signal=periods[2], ma_type=ma_type, ma_type_signal=ma_type_signal)
    assert_ppo_rows(result, column, periods, (ma_type, ma_type_signal),
                    time_axis=time_of(frame), label=f'{ma_type}/{ma_type_signal}/{case}')
    if case == 'gap':
        # both old global rules would answer numbers inside the re-warming run
        assert np.array_equal(np.isnan(result.ppo), [1, 1, 1, 1, 1, 0]), \
            'the next defined run must re-warm instead of carrying or sticking'
        # wma: 100*(30 - 190/6)/(190/6) = -100/19; ema: 100*(80/3 - 100/3)/(100/3) = -20
        expected_last = -100 / 19 if ma_type == 'wma' else -20.0
        assert abs(result.ppo[5] - expected_last) < 1e-9
        assert np.all(np.isnan(result.signal)) and np.all(np.isnan(result.hist))


def test_period_signal_one_repeats_ppo_exactly():
    frame = distinct_frame(50)
    pool = offline_pool(frame)
    result = pool.PPO(period_short=4, period_long=10, period_signal=1)
    assert numeric_rows(result) == set(ROW_NAMES)
    assert same_values(result.signal, result.ppo), 'signal must repeat the ppo row'
    defined = ~np.isnan(result.ppo)
    assert np.all(result.hist[defined] == 0.0), 'x - x is exactly zero on defined rows'
    assert np.all(np.isnan(result.hist[~defined]))
    # the same on a row with conditional NaN holes
    holed = offline_pool(volume_frame(VOLUME_ZERO_TAPE)).PPO(
        period_short=1, period_long=2, period_signal=1,
        ma_type='sma', ma_type_signal='sma', value='volume')
    assert same_values(holed.signal, holed.ppo)
    assert np.all(holed.hist[~np.isnan(holed.ppo)] == 0.0)


def test_period_signal_zero_returns_only_ppo():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = pool.PPO(period_signal=0)
    assert numeric_rows(result) == {'ppo'}, sorted(result.data)
    assert 'signal' not in result.data and 'hist' not in result.data
    expected = ppo_oracle(frame.close.to_numpy(dtype=np.float64), 12, 26, 0)[0]
    assert tolerance_problems(result.ppo, arr(expected)) == []
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['ppo'], metadata['series']
    kinds = {layer['kind'] for layer in metadata['layers']}
    assert kinds == {'line', 'level'}, metadata['layers']
    assert [layer['field'] for layer in metadata['layers'] if layer['kind'] == 'line'] == ['ppo']
    zero = next(layer for layer in metadata['layers'] if layer['kind'] == 'level')
    assert zero['value'] == 0
    assert zero['scale'] == metadata['series']['ppo']['scale']
    # the legacy tuple keeps the potential rows (ADL/BBW convention) while runtime rows do not
    module = _ppo_module()
    for view, label in ((result, 'result'), (result[:5], 'slice'), (result.copy(), 'copy')):
        assert view.data['output_series'] == module.OUTPUT_SERIES, label
        assert list(view.drawing_metadata()['series']) == ['ppo'], label


@pytest.mark.parametrize('count, ppo_finite, signal_finite', [
    pytest.param(5, 0, 0, id='tiny-history'),
    pytest.param(25, 0, 0, id='one-bar-before-the-first-ppo'),
    pytest.param(26, 1, 0, id='first-ppo-only'),
    pytest.param(33, 8, 0, id='before-the-first-signal'),
    pytest.param(34, 9, 1, id='first-signal-and-hist'),
])
def test_short_history_keeps_length_nan_and_all_three_rows(count, ppo_finite, signal_finite):
    frame = distinct_frame(count)
    pool = offline_pool(frame)  # defaults 12/26/9: nothing here raises TooLittleData
    result = pool.PPO()
    assert numeric_rows(result) == set(ROW_NAMES), 'a positive period_signal keeps all three rows'
    for name in ROW_NAMES:
        row = np.asarray(getattr(result, name), dtype=np.float64)
        assert row.shape == (count,) and row.dtype == np.dtype('float64'), name
    assert np.array_equal(time_of(result), time_of(frame))
    assert int(np.isfinite(result.ppo).sum()) == ppo_finite
    assert int(np.isfinite(result.signal).sum()) == signal_finite
    assert int(np.isfinite(result.hist).sum()) == signal_finite
    assert tolerance_problems(result.ppo,
                              arr(ppo_oracle(frame.close.to_numpy(dtype=np.float64),
                                             *DEFAULTS)[0])) == []
    assert 'signal' in result.drawing_metadata()['series'], 'all-NaN rows stay declared'


def test_constant_price_is_zero_within_rounding():
    frame = price_frame([100.0] * 60)
    pool = offline_pool(frame)
    result = pool.PPO()
    assert np.array_equal(np.isnan(result.ppo), np.arange(60) < 25)
    assert np.array_equal(np.isnan(result.signal), np.arange(60) < 33)
    warm = np.isfinite(result.ppo)
    assert np.abs(result.ppo[warm]).max() <= 1e-9, 'a constant price must not move the percent row'
    signal_warm = np.isfinite(result.signal)
    assert np.abs(result.signal[signal_warm]).max() <= 1e-9
    assert np.abs(result.hist[signal_warm]).max() <= 1e-9


def test_positive_scale_invariance():
    frame = distinct_frame(70)
    small = offline_pool(frame).PPO()
    scaled = offline_pool(scaled_frame(frame, 8.0)).PPO()
    for name in ROW_NAMES:
        assert same_values(getattr(scaled, name), getattr(small, name)), \
            f'{name} is not invariant to a positive price scale'
        difference_like = np.where(np.isnan(getattr(small, name)), np.nan,
                                   getattr(small, name)) * 8.0
        assert vector_problems(getattr(scaled, name), arr(difference_like)), \
            f'{name} scales with the price, so it is a difference and not a percent ratio'


def test_subrange_keeps_the_full_history_before_its_begin():
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    full = pool.PPO()
    begin = frame.time.iloc[45].to_datetime64().astype('datetime64[ms]')
    sliced = pool.PPO(begin)
    problems = vector_problems(sliced.ppo, full.ppo[45:])
    problems += vector_problems(sliced.signal, full.signal[45:])
    problems += vector_problems(sliced.hist, full.hist[45:])
    if not np.array_equal(time_of(sliced), time_of(frame)[45:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != 80 - 45:
        problems.append(f'slice length={len(sliced)} expected {80 - 45}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert math.isfinite(sliced.ppo[0]) and math.isfinite(sliced.signal[0]), \
        'the warmup must come from the history before the slice'
    early = pool.PPO(frame.time.iloc[10].to_datetime64().astype('datetime64[ms]'),
                     period_short=2, period_long=3, period_signal=2)
    early_full = pool.PPO(period_short=2, period_long=3, period_signal=2)
    assert same_values(early.ppo, early_full.ppo[10:])
    assert same_values(early.signal, early_full.signal[10:])
    assert math.isfinite(early.signal[0]), 'a warm slice must not reset the signal warmup'
    assert ppo_parameters(sliced) == ppo_parameters(full)


def test_signal_zero_and_signal_on_share_one_pool_in_both_orders():
    first = offline_pool(distinct_frame(60))
    off_a = first.PPO(period_signal=0)
    on_a = first.PPO(period_signal=9)
    second = offline_pool(distinct_frame(60))
    on_b = second.PPO(period_signal=9)
    off_b = second.PPO(period_signal=0)
    for result, label in ((off_a, '0-then-9'), (off_b, '9-then-0')):
        assert numeric_rows(result) == {'ppo'}, label
        assert list(result.drawing_metadata()['series']) == ['ppo'], label
        assert 'signal' not in result.data and 'hist' not in result.data, label
    for result, label in ((on_a, '0-then-9'), (on_b, '9-then-0')):
        assert numeric_rows(result) == set(ROW_NAMES), label
        assert set(result.drawing_metadata()['series']) == set(ROW_NAMES), label
    assert same_values(off_a.ppo, on_a.ppo) and same_values(off_b.ppo, on_b.ppo)
    assert same_values(on_a.ppo, on_b.ppo), 'the switch order changed the percent row'
    assert same_values(on_a.signal, second.PPO(period_signal=9).signal)
    assert same_values(off_a.ppo, second.PPO(period_signal=0).ppo)


# --------------------------------------------------- validation before the cache lookup

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(3.0, id='float-equal-three'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2 + 0j, id='complex-equal-two'),
    pytest.param('2', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-1, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-2), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(np.timedelta64(2, 'm'), id='timedelta64-is-not-an-integer'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
]

# the same invalid objects for the signal slot, but every zero is legal there (ppo only)
INVALID_SIGNALS = [parameter for parameter in INVALID_PERIODS
                   if parameter.id not in ('zero', 'numpy-zero', 'numpy-unsigned-zero')] + [
    pytest.param(-3, id='negative-signal'),
]


def _warmed_pool():
    frame = price_frame(CLOSES_MANUAL)
    pool = offline_pool(frame)
    warm = pool.PPO(period_short=1, period_long=2, period_signal=2,
                    ma_type='sma', ma_type_signal='sma')
    return pool, warm


def _valid_call(pool):
    return pool.PPO(period_short=1, period_long=2, period_signal=2,
                    ma_type='sma', ma_type_signal='sma')


@pytest.mark.parametrize('value', INVALID_PERIODS)
@pytest.mark.parametrize('name', ('period_short', 'period_long'))
def test_invalid_period_is_bad_parameter_value_with_warm_cache(name, value):
    pool, warm = _warmed_pool()
    kwargs = {'period_short': 1, 'period_long': 2, 'period_signal': 2,
              'ma_type': 'sma', 'ma_type_signal': 'sma', name: value}
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.PPO(**kwargs)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = _valid_call(pool)
    assert same_values(after.ppo, warm.ppo) and same_values(after.signal, warm.signal)


@pytest.mark.parametrize('value', INVALID_SIGNALS)
def test_invalid_period_signal_is_bad_parameter_value_with_warm_cache(value):
    pool, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.PPO(period_short=1, period_long=2, period_signal=value,
                 ma_type='sma', ma_type_signal='sma')
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert same_values(_valid_call(pool).ppo, warm.ppo)


@pytest.mark.parametrize('name', PERIOD_NAMES)
def test_invalid_period_never_reaches_the_cache_lookup(monkeypatch, name):
    pool, warm = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid period reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    for invalid in (True, False, 2.0, 0, -1, None, [2], np.timedelta64(2, 'm')):
        if name == 'period_signal' and invalid == 0 and not isinstance(invalid, bool):
            continue  # the integer zero is the legal ppo-only switch for period_signal only
        kwargs = {'period_short': 1, 'period_long': 2, 'period_signal': 2,
                  'ma_type': 'sma', 'ma_type_signal': 'sma', name: invalid}
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PPO(**kwargs)
    monkeypatch.undo()
    after = _valid_call(pool)
    assert same_values(after.ppo, warm.ppo) and same_values(after.signal, warm.signal)


def test_unhashable_int_subclass_period_is_rejected_before_the_cache(monkeypatch):
    class Period(int):
        __hash__ = None

    pool, warm = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unhashable period reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    for name in PERIOD_NAMES:
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PPO(**{'period_short': 1, 'period_long': 2, 'period_signal': 2,
                        'ma_type': 'sma', 'ma_type_signal': 'sma', name: Period(2)})
    monkeypatch.undo()
    assert same_values(_valid_call(pool).ppo, warm.ppo)


@pytest.mark.parametrize('short, long_, signal', [
    pytest.param(1, 1, 0, id='long-equals-short-signal-off'),
    pytest.param(2, 2, 1, id='long-equals-short'),
    pytest.param(26, 12, 9, id='defaults-swapped'),
    pytest.param(3, 2, 1, id='long-below-short'),
])
def test_period_relationship_is_enforced(short, long_, signal):
    pool, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(period_short=short, period_long=long_, period_signal=signal)
    assert same_values(_valid_call(pool).ppo, warm.ppo)


def test_zero_period_signal_is_the_legal_off_switch():
    pool, _ = _warmed_pool()
    result = pool.PPO(period_short=1, period_long=2, period_signal=0,
                      ma_type='sma', ma_type_signal='sma')
    assert vector_problems(result.ppo, arr(PPO_MANUAL)) == []
    assert numeric_rows(result) == {'ppo'}


INVALID_VALUES = [
    pytest.param('', id='empty-string'),
    pytest.param('Close', id='wrong-case'),
    pytest.param('vol', id='unknown-field'),
    pytest.param('open ', id='padded-field'),
    pytest.param(7, id='int-not-a-field'),
    pytest.param(None, id='none'),
    pytest.param(True, id='bool'),
    pytest.param(b'close', id='bytes'),
]


@pytest.mark.parametrize('value', INVALID_VALUES)
def test_invalid_value_is_rejected_before_the_cache(monkeypatch, value):
    pool, warm = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid value reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(period_short=1, period_long=2, period_signal=2, value=value)
    monkeypatch.undo()
    assert same_values(_valid_call(pool).ppo, warm.ppo)


def test_unhashable_str_subclass_value_is_rejected_before_the_cache(monkeypatch):
    class Field(str):
        __hash__ = None

    pool, warm = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unhashable value reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(period_short=1, period_long=2, period_signal=2, value=Field('close'))
    monkeypatch.undo()
    assert same_values(_valid_call(pool).ppo, warm.ppo)


@pytest.mark.parametrize('name', PERIOD_NAMES)
@pytest.mark.parametrize('flag', [True, False, np.bool_(True), np.bool_(False)])
def test_bool_scalars_are_rejected_before_the_cache(monkeypatch, name, flag):
    pool, _ = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('a bool reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(**{'period_short': 1, 'period_long': 2, 'period_signal': 2,
                    'ma_type': 'sma', 'ma_type_signal': 'sma', name: flag})


def test_numpy_integer_periods_are_accepted_and_do_not_poison_the_cache():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    reference = pool.PPO()
    for short in (np.int64(12), np.int16(12), np.uint64(12)):
        result = pool.PPO(period_short=short)
        assert same_values(result.ppo, reference.ppo), f'{type(short).__name__} period_short'
        assert ppo_parameters(result)['period_short'] == 12
    for long_ in (np.int64(26), np.uint64(26)):
        assert same_values(pool.PPO(period_long=long_).ppo, reference.ppo)
    for signal in (np.int64(9), np.int16(9), np.uint64(0)):
        result = pool.PPO(period_signal=signal)
        if int(signal) == 0:
            assert same_values(result.ppo, reference.ppo)
        else:
            assert same_values(result.signal, reference.signal), f'{type(signal).__name__}'
    # plain ints still answer identically after the numpy-key calls
    assert same_values(pool.PPO().ppo, reference.ppo)


@pytest.mark.parametrize('periods', [
    pytest.param((5, 2 ** 64, 9), id='long-beyond-uint64'),
    pytest.param((5, 34, 2 ** 64), id='signal-beyond-uint64'),
    pytest.param((2 ** 64, 2 ** 64 + 1, 9), id='both-ends-beyond-uint64'),
    pytest.param((5, np.uint64(2 ** 64 - 1), 9), id='long-uint64-max'),
    pytest.param((5, 2 ** 40, 9), id='long-bigger-than-any-history'),
])
def test_huge_valid_period_is_all_nan_without_overflow(periods):
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = pool.PPO(period_short=2, period_long=3, period_signal=2,
                    ma_type='sma', ma_type_signal='sma')
    result = pool.PPO(period_short=periods[0], period_long=periods[1],
                      period_signal=periods[2])
    assert numeric_rows(result) == set(ROW_NAMES)
    assert result.ppo.shape == (12,) and result.ppo.dtype == np.dtype('float64')
    assert np.all(np.isnan(result.ppo)), 'no history of this length may warm such periods'
    assert np.all(np.isnan(result.signal)) and np.all(np.isnan(result.hist))
    assert np.array_equal(time_of(result), time_of(frame))
    for name, value in zip(PERIOD_NAMES, periods):
        assert ppo_parameters(result)[name] == int(value), f'{name} lost the requested period'
    again = pool.PPO(period_short=2, period_long=3, period_signal=2,
                     ma_type='sma', ma_type_signal='sma')
    assert same_values(again.ppo, warm.ppo) and same_values(again.signal, warm.signal)


def test_huge_signal_keeps_the_ppo_row_and_leaves_the_signal_nan():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = pool.PPO(period_signal=2 ** 40)
    reference = pool.PPO()
    assert same_values(result.ppo, reference.ppo)
    assert np.all(np.isnan(result.signal)) and np.all(np.isnan(result.hist))
    assert numeric_rows(result) == set(ROW_NAMES)
    assert ppo_parameters(result)['period_signal'] == 2 ** 40


# -------------------------------------------------------------------------- float policy

def test_np_errstate_of_the_caller_is_untouched():
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    baseline = np.geterr()
    pool = offline_pool(volume_frame(VOLUME_ZERO_TAPE))
    try:
        np.seterr(**strict)
        # the zero denominator is the exact place a non-masked division would raise
        result = pool.PPO(period_short=1, period_long=2, period_signal=2,
                          ma_type='sma', ma_type_signal='sma', value='volume')
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == strict, 'PPO changed the caller float policy'
    assert np.array_equal(np.isnan(result.ppo), [1, 0, 0, 1, 0, 0, 0, 0])
    assert result.ppo[2] == -100.0 and result.ppo[4] == 100.0
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(period_short=True, period_long=2, period_signal=2)
    assert np.geterr() == baseline
    # the same masked division must not even warn under the default policy
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        offline_pool(volume_frame(VOLUME_ZERO_TAPE)).PPO(
            period_short=1, period_long=2, period_signal=2,
            ma_type='sma', ma_type_signal='sma', value='volume')


# --------------------------------------------------------------- catalog, help, drawing

def _ppo_module():
    return __import__('live_trading_indicators.indicators_set.PPO', fromlist=['DRAWING'])


def test_ppo_is_listed_and_documented():
    assert 'PPO' in lti.indicators_list()
    assert 'PPO(' in str(lti.help(2)), 'PPO is missing from the indicator help'


def test_drawing_declaration_and_runtime_metadata():
    module = _ppo_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series()
    assert [item['name'] for item in module.OUTPUT_SERIES] == list(ROW_NAMES)

    pool = offline_pool(distinct_frame(60))
    result = pool.PPO()
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == set(ROW_NAMES), metadata['series']
    scales = set()
    for name in ROW_NAMES:
        described = metadata['series'][name]
        assert described['unit'] == 'percent', (name, described)
        assert described['scale'] not in (None, 'price', 'volume'), described
        scales.add(described['scale'])
    assert len(scales) == 1, 'all three rows share one percent scale'
    scale = next(iter(scales))
    lines = {layer['field'] for layer in metadata['layers'] if layer['kind'] == 'line'}
    assert lines == {'ppo', 'signal'}, metadata['layers']
    bars = [layer for layer in metadata['layers'] if layer['kind'] == 'bars']
    assert [layer['field'] for layer in bars] == ['hist'], bars
    level = next(layer for layer in metadata['layers'] if layer['kind'] == 'level')
    assert level['value'] == 0 and level['scale'] == scale
    panels = metadata_panels(metadata)
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) not in (None, 'price', 'volume'), panels
    assert result.data['output_series'] == module.OUTPUT_SERIES
    for view, label in ((result[:5], 'slice'), (result.copy(), 'copy')):
        assert view.data['output_series'] == module.OUTPUT_SERIES, label
        assert set(view.drawing_metadata()['series']) == set(ROW_NAMES), label
    assert numeric_rows(result) == set(ROW_NAMES)


def _panel_lines(fig, field):
    return [(index, line) for index, axis in enumerate(fig.axes)
            for line in axis.lines if line.get_label() == field]


def test_plot_draws_lines_bars_and_the_zero_level_on_one_percent_panel():
    pool = offline_pool(distinct_frame(70))
    result = pool.PPO()
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 3, 'the three rows must share exactly one extra panel'
        expected_x = np.asarray(date2num(result.time), dtype=np.float64)
        for field, values in (('ppo', result.ppo), ('signal', result.signal)):
            holders = _panel_lines(fig, field)
            assert [index for index, _ in holders] == [2], f'{field} drawn on the wrong axes'
            _index, line = holders[0]
            # one assertion over the (date, height) pair of the same painter, not separate sorts
            xs = as_float_axis(line.get_xdata())
            ys = np.asarray(line.get_ydata(), dtype=np.float64)
            assert xs.shape == expected_x.shape and ys.shape == values.shape
            np.testing.assert_allclose(xs, expected_x, rtol=0, atol=1e-9)
            assert vector_problems(ys, values) == [], f'the drawn {field} row differs'
        ppo_color = _panel_lines(fig, 'ppo')[0][1].get_color()
        signal_color = _panel_lines(fig, 'signal')[0][1].get_color()
        assert ppo_color != signal_color, 'both lines collapsed onto one painter/color'

        panel = fig.axes[2]
        patches = list(panel.patches)
        assert len(patches) == len(result), 'the hist layer must answer one bar per row'
        centers = np.array([patch.get_x() + patch.get_width() / 2 for patch in patches])
        heights = np.array([patch.get_height() for patch in patches], dtype=np.float64)
        order = np.argsort(centers, kind='stable')
        assert np.array_equal(order, np.arange(len(patches))), 'the bars are not in time order'
        np.testing.assert_allclose(centers, expected_x, rtol=0, atol=1e-9)
        assert vector_problems(heights, result.hist) == [], 'the drawn bars differ from hist'
        colors = {patch.get_facecolor() for patch in patches}
        assert len(colors) == 1, f'the hist bars are not one uniform layer: {colors}'

        zero = [line for line in panel.lines
                if np.asarray(line.get_ydata()).size > 0
                and np.all(np.asarray(line.get_ydata()) == 0.0)]
        assert zero, 'the declared zero level was not drawn on the percent panel'
        for index, axis in enumerate(fig.axes[:2]):
            labels = {line.get_label() for line in axis.lines}
            assert labels.isdisjoint(set(ROW_NAMES)), f'a PPO row leaked onto axis {index}'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_honours_period_signal_zero_and_all_nan_rows():
    opened = set(plt.get_fignums())
    pool = offline_pool(distinct_frame(60))
    only = pool.PPO(period_signal=0)
    fig = only.plot()
    try:
        assert len(fig.axes) == 3
        assert [index for index, _ in _panel_lines(fig, 'ppo')] == [2]
        for field in ('signal', 'hist'):
            assert not _panel_lines(fig, field), f'disabled {field} was still drawn'
        assert not fig.axes[2].patches, 'the disabled hist histogram leaked into the panel'
        zero = [line for line in fig.axes[2].lines
                if np.asarray(line.get_ydata()).size > 0
                and np.all(np.asarray(line.get_ydata()) == 0.0)]
        assert zero, 'the zero level must stay with the percent panel'
    finally:
        plt.close(fig)

    # all-NaN rows (short history) must still be drawn on the shared panel
    tiny_pool = offline_pool(distinct_frame(5))
    tiny = tiny_pool.PPO()
    assert all(np.all(np.isnan(np.asarray(getattr(tiny, name)))) for name in ROW_NAMES)
    fig = tiny.plot()
    try:
        for field in ('ppo', 'signal'):
            holders = _panel_lines(fig, field)
            assert len(holders) == 1 and holders[0][0] == 2, f'the all-NaN {field} row vanished'
            assert np.all(np.isnan(np.asarray(holders[0][1].get_ydata(), dtype=np.float64)))
        assert len(fig.axes[2].patches) == 5, 'the all-NaN histogram must keep its bars'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


# ------------------------------------------------------------------ real online local path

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
    database = lti_environment.work / 'ppo-online.sqlite'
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


def online_closes(pool):
    """The close column of the table LTI produced from SQLite."""
    return np.asarray(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')).data['close'],
                      dtype=np.float64)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the harness itself (adapter -> LTI SQLite -> OHLCV reader); it does
    # not touch PPO and stays green on the base.
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    assert same_values(online_closes(pool), row_column(rows, 4))


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    result = pool.PPO(SYMBOL, '1m', START, START)
    problems = tolerance_problems(result.ppo, arr(ppo_oracle(online_closes(pool), *DEFAULTS)[0]))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    if first_finite(result.ppo) != 25 or first_finite(result.signal) != 33:
        problems.append('the online warmup landmarks moved')
    parameters = ppo_parameters(result)
    if tuple(parameters[name] for name in PERIOD_NAMES) != DEFAULTS:
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # the same numbers must follow from the adapter rows, not only from LTI's table
    assert tolerance_problems(result.ppo,
                              arr(ppo_oracle(row_column(rows, 4), *DEFAULTS)[0])) == []


def test_online_subrange_keeps_the_prehistory(online_pool):
    pool, _, rows = online_pool
    full = pool.PPO(SYMBOL, '1m', START, START)
    sliced = pool.PPO(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE)
    problems = vector_problems(sliced.ppo, full.ppo[720:])
    problems += vector_problems(sliced.signal, full.signal[720:])
    problems += vector_problems(sliced.hist, full.hist[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.signal[0]), 'warmup was reset at the slice boundary'


def test_online_repeated_invalid_and_switched_calls(online_pool):
    pool, source, rows = online_pool
    warm = pool.PPO(SYMBOL, '1m', START, START, period_short=3, period_long=7,
                    period_signal=3, ma_type='sma', ma_type_signal='sma')
    assert tolerance_problems(warm.ppo, arr(ppo_oracle(online_closes(pool), 3, 7, 3,
                                                       'sma', 'sma')[0])) == []
    requests_after_warm = len(source.requests)
    for invalid in (True, 7.0, np.bool_(True), -2, '2', np.timedelta64(2, 'm')):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PPO(SYMBOL, '1m', START, START, period_short=invalid, period_long=7,
                     period_signal=3)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.PPO(SYMBOL, '1m', START, START, period_short=7, period_long=7, period_signal=3)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    # the same percent row must answer with the signal switched off: every calculation
    # parameter is kept identical, only period_signal moves to the legal zero
    off = pool.PPO(SYMBOL, '1m', START, START, period_short=3, period_long=7, period_signal=0,
                   ma_type='sma')
    assert numeric_rows(off) == {'ppo'} and same_values(off.ppo, warm.ppo)
    numpy_int = pool.PPO(SYMBOL, '1m', START, START, period_short=np.int64(3),
                         period_long=np.uint64(7), period_signal=np.int64(3),
                         ma_type='sma', ma_type_signal='sma')
    assert same_values(numpy_int.ppo, warm.ppo)


@pytest.mark.parametrize('factor', [1.0, 1e307], ids=['ordinary', 'large-finite'])
@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_representable_percent_survives_large_positive_price_scaling(factor, policy):
    frame = price_frame(np.array([1.0, 1.0, 3.0, 1.0]) * factor)
    pool = offline_pool(frame)
    expected = {
        'ppo': np.array([np.nan, 0.0, 50.0, -50.0]),
        'signal': np.array([np.nan, np.nan, 25.0, 0.0]),
        'hist': np.array([np.nan, np.nan, 25.0, -50.0]),
    }
    with np.errstate(all=policy):
        before = np.geterr().copy()
        try:
            result = pool.PPO(period_short=1, period_long=2, period_signal=2,
                              ma_type='sma', ma_type_signal='sma')
        finally:
            assert np.geterr() == before
    np.testing.assert_array_equal(time_of(result), frame.time.to_numpy())
    for field, wanted in expected.items():
        actual = getattr(result, field)
        assert actual.dtype == np.float64
        np.testing.assert_array_equal(np.isnan(actual), np.isnan(wanted))
        np.testing.assert_allclose(actual, wanted, rtol=1e-12, atol=1e-9, equal_nan=True)


@pytest.mark.parametrize('name', ['ma_type', 'ma_type_signal'])
@pytest.mark.parametrize('warmed', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('kind', ['array', 'unhashable-str'])
def test_invalid_ma_type_is_rejected_before_result_cache(monkeypatch, name, warmed, kind):
    class UnhashableName(str):
        __hash__ = None

    pool = offline_pool(price_frame([1.0, 1.0, 3.0, 1.0]))
    kwargs = dict(period_short=1, period_long=2, period_signal=2,
                  ma_type='sma', ma_type_signal='sma')
    if warmed:
        pool.PPO(**kwargs)

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid MA type reached the result cache')

    invalid = np.array(['ema']) if kind == 'array' else UnhashableName('ema')
    with monkeypatch.context() as guard:
        guard.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.PPO(**{**kwargs, name: invalid})

    np.testing.assert_allclose(pool.PPO(**kwargs).ppo,
                               [np.nan, 0.0, 50.0, -50.0], equal_nan=True)
    for valid in MA_TYPES:
        result = pool.PPO(**{**kwargs, name: valid})
        assert result.parameters[name] == valid
