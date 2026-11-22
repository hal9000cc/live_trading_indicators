"""Independent TASK-045 Choppiness Index (CHOP) checks written from the approved
contract only (canonical TASK-045.json, base 8f3a087f94a9b407a1a2cf129f581b4e361fd191).

Two heterogeneous oracles back every number:

* the verbatim contract vectors with period=2, offset=0: bars [10,11] close 11 and
  [11,12] close 12 give 0 on the last bar; two bars [12,13] close 12 give 100; with a
  flat bar high=low=close=10 in front the last bar has S=3+1=4, R=1 and gives 200
  (values above 100 are kept, never clipped);
* an independent pure Python scalar oracle: TR rebuilt from raw high/low/previous close
  with the ATR(smooth=1, ma_type='sma') rule (first TR is high-low), then math.fsum of
  the window, max/min of the window bars for R, and math.log10 for the index. NaN is
  propagated explicitly (Python max/min order would silently swallow a NaN), so any
  missing tr/high/low member poisons exactly the windows that use it. LTI code is never
  the expected value; the public ATR is used only as a passive reuse control of the TR
  series, not as an oracle.

Contract semantics under test:

- chop = 100*log10(S/R)/log10(N); N=period is an integer >= 2, offset is any integer
  number of bars; the window covers the N consecutive bars ending at the current one.
  S <= 0, R == 0 or a missing value inside the used rows give NaN, and the calculation
  resumes once the bad bars leave the window. The full warmup is N-1 NaN rows.
- Integer validation happens BEFORE the cache lookup (MOM/BBW/Donchian/PPO convention):
  bools, floats, period < 2, unhashable int/str subclasses and np.timedelta64 (an
  np.integer subclass whose dtype.kind is 'm') are rejected as
  LTIExceptionBadParameterValue; signed/unsigned NumPy integers are normalized to plain
  ints without poisoning the key; huge periods/offsets answer all-NaN of their own
  length without overflow and without period-sized allocations.
- offset follows the Donchian rule on the full history: out[i] = base[i - offset], NaN
  outside the axis (no wraparound), |offset| >= len gives only NaN, and the shift runs
  before any subrange trim (a slice keeps its prehistory, bit-exact to the full answer).
- Exactly one float64 row `chop` on the OHLCV time axis; drawing declares one line on a
  panel of its own plus the 38.2 and 61.8 levels; no axis limit clips the plot to 100
  (a drawn 200 must stay visible).

Baseline split on the approved base (no CHOP module yet): the oracle, control, hazard
and online-harness tests below are green; every public CHOP call raises
LTIExceptionIndicatorNotFound (or a ModuleNotFoundError on the DRAWING import) and the
two strict catalog tests in test_legacy_compatibility.py fail on the missing module -
that split is recorded in the task evidence.

Limits: LTI sums windows in its own order, so oracle-derived finite values are compared
with an absolute tolerance of 1e-9 (plus 1e-12 relative); dtype, length, time axis and
the NaN mask must match bit-exactly. Bitwise equality is used only where any
implementation of the spec must agree: the dyadic contract vectors (log10 of exact
ratios 1, 2 and 4 over log10(2)), power-of-two scale invariance of the S/R ratio, the
shift applied to identical rows and slice-versus-full answers. Plots keep a strong
reference to their owning Indicators pool for their whole lifetime (the known weakref
lifetime defect is CMF's own baseline issue, not part of this task).
"""
import importlib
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
from support.source import LocalSource, SOURCE_ID

MODULE = 'live_trading_indicators.indicators_set.CHOP'
SYMBOL = 'chop/test'
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
ATOL = 1e-9
ROW = 'chop'
LEVELS = (38.2, 61.8)

# The acceptance vectors of the approved contract, verbatim (period=2, offset=0).
# Vector A: ranges [10,11] close 11, then [11,12] close 12 -> last bar CHOP = 0.
HIGH_A = (11., 12.)
LOW_A = (10., 11.)
CLOSE_A = (11., 12.)
CHOP_A = (math.nan, 0.)
# Vector B: two bars with range [12,13] and close 12 -> last bar CHOP = 100.
HIGH_B = (13., 13.)
LOW_B = (12., 12.)
CLOSE_B = (12., 12.)
CHOP_B = (math.nan, 100.)
# Vector C: a flat bar high=low=close=10 before vector B -> S = 3+1 = 4, R = 1,
# so the last bar keeps CHOP = 200 (values above 100 are returned, not clipped).
HIGH_C = (10., 13., 13.)
LOW_C = (10., 12., 12.)
CLOSE_C = (10., 12., 12.)
CHOP_C = (math.nan, 0., 200.)

# Hand-built tables (derivations in API.md of the task evidence).
FLAT_ZERO_HIGH = (5., 5., 5., 6., 6.)      # constant 5, then a rising bar twice
FLAT_ZERO_LOW = (5., 5., 5., 5., 5.)
FLAT_ZERO_CLOSE = (5., 5., 5., 6., 6.)     # S = 0 windows -> NaN, then 0.0 and 100.0
FLAT_ZERO_CHOP = (math.nan, math.nan, math.nan, 0., 100.)
R_ZERO_HIGH = (5., 11., 11., 12.)          # a jump, two identical flat bars, a step
R_ZERO_LOW = (5., 11., 11., 12.)
R_ZERO_CLOSE = (5., 11., 11., 12.)
R_ZERO_CHOP = (math.nan, 0., math.nan, 0.)  # the R == 0 window is NaN and recovers
GAP_HIGH = (11., 12., math.nan, 13., 14., 15.)   # one empty bar inside the history
GAP_LOW = (10., 11., math.nan, 12., 13., 14.)
GAP_CLOSE = (11., 12., math.nan, 12., 14., 15.)
GAP_NAN_MASK = (True, False, True, True, True, False)  # tr of the bar AFTER a gap is NaN too

DEFAULTS = (14, 0)


# ------------------------------------------------------------------------------- oracle

def tr_scalar(high, low, close):
    """True range from raw bars with NaN propagation: first bar high-low, then
    max(high-low, |prev_close-high|, |prev_close-low|). A NaN member poisons the bar
    instead of being swallowed by Python's comparison-ordered max."""
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    close = [float(value) for value in close]
    out = []
    for index in range(len(high)):
        if index == 0:
            out.append(high[0] - low[0])
            continue
        parts = (high[index] - low[index],
                 abs(close[index - 1] - high[index]),
                 abs(close[index - 1] - low[index]))
        out.append(math.nan if any(math.isnan(part) for part in parts) else max(parts))
    return out


def chop_base_oracle(high, low, close, period):
    """The unshifted index on the full history: windows of `period` consecutive bars
    ending at the current bar. math.fsum for S, window max(high)-min(low) for R,
    100*math.log10(S/R)/math.log10(period); NaN before the first full window, at
    R == 0, S <= 0 and at any missing member of the used rows."""
    tr = tr_scalar(high, low, close)
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    result = [math.nan] * len(high)
    for index in range(period - 1, len(high)):
        window_tr = tr[index - period + 1:index + 1]
        window_high = high[index - period + 1:index + 1]
        window_low = low[index - period + 1:index + 1]
        if (any(math.isnan(value) for value in window_tr)
                or any(math.isnan(value) for value in window_high)
                or any(math.isnan(value) for value in window_low)):
            continue
        total = math.fsum(window_tr)
        span = max(window_high) - min(window_low)
        if span == 0.0 or total <= 0.0:
            continue
        result[index] = 100.0 * math.log10(total / span) / math.log10(period)
    return result


def index_shift(base, offset):
    """Autonomous index-shift reference: out[i] = base[i - offset], index outside the
    full axis is NaN (no wraparound). offset may be any Python int."""
    size = len(base)
    result = []
    for index in range(size):
        source = index - offset
        result.append(base[source] if 0 <= source < size else math.nan)
    return result


def chop_oracle(high, low, close, period, offset=0):
    """Full-history index first, then the signed shift; never the other way round."""
    return index_shift(chop_base_oracle(high, low, close, period), offset)


def chop_range_variant(high, low, close, period):
    """Wrong-rule variant used ONLY by the negative controls: S sums high-low instead
    of the true range (the exact contract risk, never an expected value)."""
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    tr = [value_high - value_low for value_high, value_low in zip(high, low)]
    result = [math.nan] * len(high)
    for index in range(period - 1, len(high)):
        total = math.fsum(tr[index - period + 1:index + 1])
        span = max(high[index - period + 1:index + 1]) - min(low[index - period + 1:index + 1])
        if span == 0.0 or total <= 0.0:
            continue
        result[index] = 100.0 * math.log10(total / span) / math.log10(period)
    return result


def chop_first_bar_zero_close(high, low, close, period):
    """Wrong-rule variant used ONLY by the negative controls: pretends a zero close
    before the first bar (np.hstack zeros of a naive TR), breaking the contract's
    first TR = high - low rule."""
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    close = [float(value) for value in close]
    tr = [max(high[0] - low[0], abs(0.0 - high[0]), abs(0.0 - low[0]))]
    for index in range(1, len(high)):
        tr.append(max(high[index] - low[index], abs(close[index - 1] - high[index]),
                      abs(close[index - 1] - low[index])))
    result = [math.nan] * len(high)
    for index in range(period - 1, len(high)):
        total = math.fsum(tr[index - period + 1:index + 1])
        span = max(high[index - period + 1:index + 1]) - min(low[index - period + 1:index + 1])
        if span == 0.0 or total <= 0.0:
            continue
        result[index] = 100.0 * math.log10(total / span) / math.log10(period)
    return result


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


def tolerance_problems(actual, expected, atol=ATOL):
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


def bar_frame(high, low, close, *, nan_rows=()):
    """Valid bars: open is clamped inside [low, high] so the OHLCV validation accepts
    the table; controlled empty rows stay empty (pools using them set
    restore_empty_bars=False)."""
    high = np.asarray(high, dtype=np.float64)
    low = np.asarray(low, dtype=np.float64)
    close = np.asarray(close, dtype=np.float64)
    open_ = np.clip(close, low, high)
    frame = pd.DataFrame({
        'time': pd.date_range(START, periods=high.size, freq=pd.to_timedelta(MINUTE)),
        'open': open_, 'high': high, 'low': low, 'close': close,
        'volume': np.where(np.isnan(high) | np.isnan(low), 0.0, 4.0),
    })
    for row in nan_rows:
        frame.loc[row, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[row, 'volume'] = 0.0
    return frame


def distinct_fields(index):
    """Five OHLCV fields with independent shapes; the close sits strictly inside the
    bar so the true range keeps the close-driven gap distance visible."""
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


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def offline_columns(pool):
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    return {field: np.asarray(ohlcv.data[field], dtype=np.float64)
            for field in ('high', 'low', 'close')}


def assert_chop_row(result, expected, *, time_axis, period, offset, label, length,
                    bit_exact=False):
    """Shared contract of every CHOP answer: row, axis, length, dtype, parameters."""
    problems = list(vector_problems(result.chop, expected) if bit_exact
                    else tolerance_problems(result.chop, expected))
    if len(result) != length:
        problems = list(problems) + [f'length={len(result)} expected {length}']
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems = list(problems) + [f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                                     f'expected first={time_axis[0]!r}']
    parameters = dict(result.parameters or {})
    if set(parameters) != {'period', 'offset'}:
        problems = list(problems) + [f'parameters={sorted(parameters)} expected period+offset']
    if parameters.get('period') != int(period):
        problems = list(problems) + [f'parameters period={parameters.get("period")!r} '
                                     f'expected {int(period)!r}']
    if parameters.get('offset') != int(offset):
        problems = list(problems) + [f'parameters offset={parameters.get("offset")!r} '
                                     f'expected {int(offset)!r}']
    assert not problems, f'{label}: ' + '; '.join(map(str, problems))
    assert result.chop.dtype == np.dtype('float64'), (label, result.chop.dtype)


# ---------------------------------------------------------- base-green oracle self checks

def test_oracle_reproduces_the_three_contract_vectors():
    assert vector_problems(arr(chop_oracle(HIGH_A, LOW_A, CLOSE_A, 2)), arr(CHOP_A)) == []
    assert vector_problems(arr(chop_oracle(HIGH_B, LOW_B, CLOSE_B, 2)), arr(CHOP_B)) == []
    assert vector_problems(arr(chop_oracle(HIGH_C, LOW_C, CLOSE_C, 2)), arr(CHOP_C)) == []
    # Dyadic anchors are bit-exact under any log10-based implementation: the ratios
    # 2/2, 2/1 and 4/1 hit log10(1)=0, log10(2)/log10(2)=1 and log10(4)/log10(2)=2.
    assert 100.0 * math.log10(2.0 / 2.0) / math.log10(2.0) == 0.0
    assert 100.0 * math.log10(2.0 / 1.0) / math.log10(2.0) == 100.0
    assert 100.0 * math.log10(4.0 / 1.0) / math.log10(2.0) == 200.0
    assert 100.0 * float(np.log10(4.0)) / float(np.log10(2.0)) == 200.0


def test_oracle_true_range_rule_matches_the_contract_definition():
    # First bar of the history: TR = high - low only.
    assert tr_scalar([11, 12], [10, 11], [11, 12]) == [1.0, 1.0]
    # Later bars keep the gap distance from the previous close (the 4 here comes from
    # |close 10 - high 14|, larger than the bar range 2).
    assert tr_scalar([11, 14], [10, 12], [10, 13]) == [1.0, 4.0]
    # A NaN close at bar 1 poisons the TR of the NEXT bar (its own TR is still valid
    # because TR looks at the PREVIOUS close only).
    assert tr_scalar([11, 12, 13], [10, 11, 12], [11, math.nan, 13]) == [1.0, 1.0, math.nan]
    # The contract's vector C windows: tr = [0, 3, 1], so S = 3 + 1 = 4 and R = 1.
    assert tr_scalar(HIGH_C, LOW_C, CLOSE_C) == [0.0, 3.0, 1.0]


def test_oracle_hand_built_zero_and_gap_tables():
    # Constant price keeps S = 0 (and R = 0): every window is NaN until a real range.
    row = chop_oracle(FLAT_ZERO_HIGH, FLAT_ZERO_LOW, FLAT_ZERO_CLOSE, 2)
    assert vector_problems(arr(row), arr(FLAT_ZERO_CHOP)) == []
    # The flat-after-jump window has S = 6 but R = 0 -> NaN, and the very next window
    # that drops one of the flat bars recovers to a finite value.
    row = chop_oracle(R_ZERO_HIGH, R_ZERO_LOW, R_ZERO_CLOSE, 2)
    assert vector_problems(arr(row), arr(R_ZERO_CHOP)) == []
    # One empty bar poisons its own TR and the next bar's TR: four NaN rows around the
    # gap at period 2, then recovery with a finite value off the plain formula.
    row = arr(chop_oracle(GAP_HIGH, GAP_LOW, GAP_CLOSE, 2))
    assert np.array_equal(np.isnan(row), np.array(GAP_NAN_MASK, dtype=bool))
    assert row[1] == 0.0
    assert abs(row[5] - 100.0 * math.log10(3.0 / 2.0) / math.log10(2.0)) < 1e-12


def test_oracle_period_14_landmarks_and_short_history():
    fields_high, fields_low, fields_close = [], [], []
    for position in range(80):
        fields = distinct_fields(float(position))
        fields_high.append(fields['high'])
        fields_low.append(fields['low'])
        fields_close.append(fields['close'])
    row = arr(chop_oracle(fields_high, fields_low, fields_close, 14))
    assert first_finite(row) == 13, 'the first chop must be the 14th bar'
    assert np.isnan(row[:13]).all()
    # A history of exactly period bars has exactly one finite row; shorter is all NaN.
    assert first_finite(arr(chop_oracle(fields_high[:14], fields_low[:14],
                                        fields_close[:14], 14))) == 13
    assert all(math.isnan(value) for value in
               chop_oracle(fields_high[:13], fields_low[:13], fields_close[:13], 14))
    # Every finite value of an ordinary tape sits inside the natural (0, +inf) band and
    # a calm window sits below 100 (this fixture never reaches the gap case here).
    finite = row[np.isfinite(row)]
    assert finite.size == 80 - 13
    assert np.all(finite > 0.0) and np.all(finite < 100.0)


def test_oracle_index_shift_never_wraps_and_dies_at_the_edges():
    base = [float(value) for value in range(5)]
    shifted = index_shift(base, -2)
    assert shifted[:3] == [2., 3., 4.] and all(math.isnan(value) for value in shifted[3:])
    wrapped = arr([base[(index + 2) % 5] for index in range(5)])  # [2, 3, 4, 0, 1]
    assert vector_problems(wrapped, arr(index_shift(base, -2))), 'a wraparound must be distinguishable'
    wrapped_forward = arr([base[(index - 2) % 5] for index in range(5)])
    assert vector_problems(wrapped_forward, arr(index_shift(base, 2))), 'offset=2 wrapped unnoticed'
    for offset in (5, -5, 6, -6, 2 ** 63, -(2 ** 63), 10 ** 30):
        assert all(math.isnan(value) for value in index_shift(base, offset)), offset


# ----------------------------------------------------------- base-green mutation controls

def test_control_catches_high_low_instead_of_true_range():
    """The contract's first risk: a plain high-low sum cannot reproduce the vectors."""
    correct = arr(chop_oracle(HIGH_C, LOW_C, CLOSE_C, 2))
    plain = arr(chop_range_variant(HIGH_C, LOW_C, CLOSE_C, 2))
    assert vector_problems(plain, correct), 'S = sum(high-low) is indistinguishable'
    assert plain[2] == 100.0 and correct[2] == 200.0
    # The same discriminator on the ordinary tape with close gaps inside the bars.
    frame = distinct_frame(40)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    close = frame.close.to_numpy(dtype=np.float64)
    assert tolerance_problems(arr(chop_range_variant(high, low, close, 5)),
                              arr(chop_base_oracle(high, low, close, 5))), \
        'a close-blind TR window is indistinguishable on the ordinary tape'


def test_control_catches_zero_padded_first_close():
    """First TR must be high - low: pretending a zero previous close explodes V1."""
    correct = arr(chop_oracle(HIGH_A, LOW_A, CLOSE_A, 2))
    padded = arr(chop_first_bar_zero_close(HIGH_A, LOW_A, CLOSE_A, 2))
    assert vector_problems(padded, correct), 'a fabricated zero close for the first bar is invisible'


def test_control_catches_clipping_to_100():
    correct = arr(chop_oracle(HIGH_C, LOW_C, CLOSE_C, 2))
    clipped = np.minimum(correct, 100.0)
    assert vector_problems(clipped, correct), 'clamping the answer at 100 is indistinguishable'
    assert clipped[2] == 100.0 and correct[2] == 200.0


def test_control_catches_warmup_and_offset_off_by_one():
    high = [12., 16., 14., 13., 15., 11., 12., 17.]
    low = [8., 10., 9., 11., 12., 9., 10., 13.]
    close = [10., 12., 11., 12., 13., 10., 11., 15.]
    base = arr(chop_base_oracle(high, low, close, 3))
    early = base.copy()
    early[1] = 0.5  # publishing one bar before the window is complete
    assert vector_problems(early, base), 'an early first chop went unnoticed'
    late = base.copy()
    late[2] = math.nan  # waiting one bar too long
    assert vector_problems(late, base), 'a missing first chop bar went unnoticed'
    forward = arr(index_shift(base, 1))
    assert vector_problems(arr(index_shift(base, -1)), forward), 'a flipped shift passed'
    assert vector_problems(base, forward), 'an ignored shift passed'
    doubled = arr(index_shift(base, 2))
    assert vector_problems(doubled, forward), 'a doubled shift passed'


def test_control_catches_nan_zeroed_and_history_reset():
    row = arr(chop_oracle(FLAT_ZERO_HIGH, FLAT_ZERO_LOW, FLAT_ZERO_CLOSE, 2))
    zeroed = np.where(np.isnan(row), 0.0, row)
    assert vector_problems(zeroed, row), 'an inverted NaN mask is indistinguishable'
    inf_leak = row.copy()
    inf_leak[1] = -math.inf  # log10(0) allowed to escape instead of NaN
    assert vector_problems(inf_leak, row), 'a -inf leak passed the NaN mask check'
    # Recomputing a slice from its own begin drops the prehistory of every window.
    frame = distinct_frame(60)
    high = frame.high.to_numpy(dtype=np.float64)
    low = frame.low.to_numpy(dtype=np.float64)
    close = frame.close.to_numpy(dtype=np.float64)
    full = arr(chop_base_oracle(high, low, close, 5))
    from_scratch = arr(chop_base_oracle(high[30:], low[30:], close[30:], 5))
    assert vector_problems(from_scratch, full[30:]), 'a warmup reset at a slice start is invisible'
    assert first_finite(from_scratch) == 4 and first_finite(full[30:]) == 0
    trimmed = full[~np.isnan(full)]  # dropping the NaN prefix instead of keeping it
    assert vector_problems(trimmed, full), 'a trimmed output kept the same shape'


def test_raw_cache_key_collision_hazard_is_real():
    """The pool cache keys raw keyword arguments, so True, 1.0, np.int64(1) and 1 are
    ONE key until the indicator normalizes them; unhashable objects explode on the
    lookup itself. This control shows the public rejections below are reachable."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warmed = key('CHOP', None, timeframe, {'period': 3, 'offset': 1})
    cache = {warmed: 'warmed period=3 offset=1 result'}
    for alias in (1.0, np.int64(1), np.uint64(1), True):
        candidate = key('CHOP', None, timeframe, {'period': 3, 'offset': alias})
        assert candidate == warmed and hash(candidate) == hash(warmed)
        assert cache.get(candidate) == 'warmed period=3 offset=1 result'
    assert key('CHOP', None, timeframe, {'period': 2, 'offset': 1}) != warmed
    assert key('CHOP', None, timeframe, {'period': 3, 'offset': 0}) != warmed, \
        'a genuinely different offset must be a different key'
    with pytest.raises(TypeError):
        cache[key('CHOP', None, timeframe, {'period': [3], 'offset': 1})] = 'never'


def test_numpy_timedelta_integer_hazard_is_real():
    # np.timedelta64 IS an np.integer subclass: an isinstance gate alone would accept
    # it and poison the cache key; only dtype.kind in ('i','u') separates it from ints.
    assert isinstance(np.timedelta64(2, 'm'), np.integer)
    assert np.timedelta64(2, 'm').dtype.kind == 'm'
    for value in (np.int64(2), np.int16(2), np.uint64(2), np.uint8(2)):
        assert isinstance(value, np.integer) and value.dtype.kind in ('i', 'u')


def test_offline_pipeline_delivers_the_gap_pattern_unchanged():
    """Input boundary control (no CHOP module needed): with restore_empty_bars=False
    the controlled empty bar survives, otherwise every gap rule tested below would
    silently compare against a restored bar."""
    frame = bar_frame(GAP_HIGH, GAP_LOW, GAP_CLOSE)
    pool = offline_pool(frame, restore_empty_bars=False)
    columns = offline_columns(pool)
    # explicit per-field comparison against the fixture pattern
    for name, pattern in (('high', GAP_HIGH), ('low', GAP_LOW), ('close', GAP_CLOSE)):
        delivered = columns[name]
        expected = arr(pattern)
        assert np.array_equal(np.isnan(delivered), np.isnan(expected)), name
        finite = ~np.isnan(expected)
        assert np.array_equal(delivered[finite], expected[finite]), name
    # The default preparation restores the gap, so the rule tests must keep the pool
    # configured with restore_empty_bars=False.
    restored = offline_pool(frame)
    assert math.isfinite(offline_columns(restored)['high'][2]), \
        'the default preparation no longer restores interior gaps; revisit the gap tests'


# --------------------------------------------------------------------- public: the vectors

def test_contract_vector_a_via_public_api():
    frame = bar_frame(HIGH_A, LOW_A, CLOSE_A)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    assert numeric_rows(result) == {ROW}, sorted(result.data)
    assert vector_problems(result.chop, arr(CHOP_A)) == []
    assert len(result) == 2 and result.chop.dtype == np.dtype('float64')
    assert np.array_equal(time_of(result), time_of(frame))
    assert result.chop[1] == 0.0 and math.isnan(result.chop[0])
    assert_chop_row(result, arr(CHOP_A), time_axis=time_of(frame), period=2, offset=0,
                    label='vector A', length=2)
    pd.testing.assert_frame_equal(frame, untouched)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    assert np.array_equal(np.asarray(ohlcv.data['high'], dtype=np.float64), arr(HIGH_A))


def test_contract_vector_b_via_public_api():
    frame = bar_frame(HIGH_B, LOW_B, CLOSE_B)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    assert vector_problems(result.chop, arr(CHOP_B)) == []
    assert result.chop[1] == 100.0


def test_contract_vector_c_above_100_is_kept():
    frame = bar_frame(HIGH_C, LOW_C, CLOSE_C)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    problems = vector_problems(result.chop, arr(CHOP_C))
    assert not problems, 'vector C (S=4, R=1): ' + '; '.join(problems)
    assert result.chop[2] == 200.0, 'a gap-at-window-edge value above 100 must be kept'


def test_defaults_are_period_14_offset_0():
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = pool.CHOP()
    columns = offline_columns(pool)
    expected = arr(chop_oracle(columns['high'], columns['low'], columns['close'], 14, 0))
    assert_chop_row(result, expected, time_axis=time_of(frame), period=14, offset=0,
                    label='defaults', length=60)
    assert tolerance_problems(result.chop, expected) == []
    assert first_finite(result.chop) == 13, 'the first chop must be the 14th bar'


@pytest.mark.parametrize('period, offset', [
    pytest.param(2, 0, id='period-2'),
    pytest.param(3, 0, id='period-3'),
    pytest.param(5, 1, id='period-5-offset-1'),
    pytest.param(7, -2, id='period-7-offset-minus-2'),
    pytest.param(14, 0, id='period-14'),
    pytest.param(60, 0, id='period-equals-history'),
    pytest.param(61, 0, id='period-beyond-history'),
])
def test_scalar_oracle_matrix_on_the_ordinary_tape(period, offset):
    frame = distinct_frame(60)
    pool = offline_pool(frame)
    columns = offline_columns(pool)
    result = pool.CHOP(period=period, offset=offset)
    expected = arr(chop_oracle(columns['high'], columns['low'], columns['close'],
                               period, offset))
    assert_chop_row(result, expected, time_axis=time_of(frame), period=period,
                    offset=offset, label=f'period={period} offset={offset}', length=60)
    problems = tolerance_problems(result.chop, expected)
    assert not problems, f'period={period} offset={offset}: ' + '; '.join(problems)
    if period <= 60 and offset == 0:
        assert first_finite(result.chop) == period - 1, 'full warmup must be period-1 rows'
    if period > 60:
        assert np.isnan(result.chop).all(), 'a period beyond the history never warms up'


def test_flat_zero_window_recovers_without_inf_leak():
    """S = 0 (and R = 0) windows are NaN; chop never leaks the -inf of log10(0)."""
    frame = bar_frame(FLAT_ZERO_HIGH, FLAT_ZERO_LOW, FLAT_ZERO_CLOSE)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    problems = vector_problems(result.chop, arr(FLAT_ZERO_CHOP))
    assert not problems, 'flat zero: ' + '; '.join(problems)
    assert np.isfinite(result.chop[3]) and np.isfinite(result.chop[4])
    # log10(0) is -inf: any implementation without the S <= 0 guard leaks that value
    # into row 1/2 instead of the contract's NaN, which the mask above already rejects.


def test_r_zero_window_after_a_jump_is_nan_then_recovers():
    """S = 6 with R = 0 (two identical flat bars) is NaN; the window that drops a flat
    bar is finite again: the mask [NaN, 0.0, NaN, 0.0] is not any smoothing artifact."""
    frame = bar_frame(R_ZERO_HIGH, R_ZERO_LOW, R_ZERO_CLOSE)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    problems = vector_problems(result.chop, arr(R_ZERO_CHOP))
    assert not problems, 'R = 0: ' + '; '.join(problems)
    assert result.chop[1] == 0.0 and result.chop[3] == 0.0


def test_missing_bar_poisons_used_windows_and_the_history_recovers():
    """One empty bar (restore_empty_bars=False): its own TR and the NEXT bar's TR are
    undefined, so at period 2 exactly four rows are NaN and the row after that is
    finite again - recovery, not stickiness, and no zero-fill of the NaN holes."""
    frame = bar_frame(GAP_HIGH, GAP_LOW, GAP_CLOSE)
    pool = offline_pool(frame, restore_empty_bars=False)
    columns = offline_columns(pool)
    assert math.isnan(columns['close'][2]), 'the controlled empty bar must survive'
    result = pool.CHOP(period=2, offset=0)
    problems = tolerance_problems(result.chop, arr(chop_oracle(columns['high'], columns['low'],
                                                               columns['close'], 2)))
    assert not problems, 'gap: ' + '; '.join(problems)
    assert np.array_equal(np.isnan(result.chop), np.array(GAP_NAN_MASK, dtype=bool))
    assert result.chop[1] == 0.0
    assert abs(result.chop[5] - 100.0 * math.log10(1.5) / math.log10(2.0)) < 1e-9
    # A NaN in close only poisons the TR path, never R or the bar itself: on a frame
    # whose bar 2 keeps valid high/low, the close gap poisons the NEXT bar's TR instead.
    base = distinct_frame(30)
    close_gap = base.copy(deep=True)
    close_gap.loc[15, 'close'] = math.nan
    close_only = offline_pool(close_gap, restore_empty_bars=False)
    delivered = offline_columns(close_only)
    assert math.isnan(delivered['close'][15]) and math.isfinite(delivered['high'][15])
    close_result = close_only.CHOP(period=2, offset=0)
    expected_close = arr(chop_oracle(delivered['high'], delivered['low'], delivered['close'], 2))
    assert tolerance_problems(close_result.chop, expected_close) == []
    # contract mask: tr[15] still exists (its own bar is valid), tr[16] dies, so the
    # NaN rows are 16 and 17 while row 15 stays finite - the opposite of the full gap
    assert not np.isnan(close_result.chop[15]) and math.isnan(close_result.chop[16]) \
        and math.isnan(close_result.chop[17]) and math.isfinite(close_result.chop[18]), \
        f'close-gap mask={np.isnan(close_result.chop)}'


def test_old_extreme_exits_the_window():
    """A one-bar spike inflates R inside its windows and the index snaps back the very
    row the spike leaves the window - extrema come from the current bar window only."""
    high = [50., 10., 10., 10., 10.]
    low = [0., 9., 9., 9., 9.]
    close = [10., 9.5, 9.5, 9.5, 9.5]
    frame = bar_frame(high, low, close)
    pool = offline_pool(frame)
    result = pool.CHOP(period=3, offset=0)
    expected = arr(chop_oracle(high, low, close, 3))
    assert_chop_row(result, expected, time_axis=time_of(frame), period=3, offset=0,
                    label='old extreme', length=5)
    assert np.array_equal(np.isnan(result.chop), [1, 1, 0, 0, 0])
    # spike window [0..2]: S = 50+1+1 = 52, R = 50-0 = 50, so the index collapses
    assert abs(result.chop[2] - 100.0 * math.log10(52.0 / 50.0) / math.log10(3.0)) < 1e-9
    # rows 3 and 4: windows of three unit-range bars, S = 3, R = 1 -> exactly 100
    assert result.chop[3] == 100.0 and result.chop[4] == 100.0, \
        'the spike must leave the window exactly when its bar does'


def test_positive_scale_invariance():
    frame = distinct_frame(70)
    pool_small = offline_pool(frame)
    pool_large = offline_pool(scaled_frame(frame, 8.0))
    small = pool_small.CHOP(period=5, offset=0)
    large = pool_large.CHOP(period=5, offset=0)
    assert same_values(large.chop, small.chop), \
        'chop is a ratio of two lengths and must not move under a power-of-two scale'
    pool_three = offline_pool(scaled_frame(frame, 3.0))
    three = pool_three.CHOP(period=5, offset=0)
    assert tolerance_problems(three.chop, small.chop) == [], \
        'an ordinary positive scale changed the index beyond rounding'
    # control: a difference-shaped row would scale with the price
    difference_like = small.chop * 8.0
    assert vector_problems(large.chop, arr(difference_like)), \
        'the fixture cannot tell a scale-free index from a scaled difference'


# --------------------------------------------------------- public: offset and subrange

@pytest.mark.parametrize('offset', [
    pytest.param(0, id='offset-0'),
    pytest.param(1, id='offset-1'),
    pytest.param(-1, id='offset-minus-1'),
    pytest.param(2, id='offset-2'),
    pytest.param(-3, id='offset-minus-3'),
    pytest.param(7, id='offset-last-but-one'),
    pytest.param(-7, id='offset-minus-last-but-one'),
    pytest.param(8, id='offset-equals-length'),
    pytest.param(-8, id='offset-minus-length'),
    pytest.param(10 ** 30, id='offset-huge-positive'),
    pytest.param(-(10 ** 30), id='offset-huge-negative'),
])
def test_signed_offset_matrix_on_a_small_history(offset):
    high = (12., 16., 14., 13., 15., 11., 12., 17.)
    low = (8., 10., 9., 11., 12., 9., 10., 13.)
    close = (10., 12., 11., 12., 13., 10., 11., 15.)
    frame = bar_frame(high, low, close)
    pool = offline_pool(frame)
    result = pool.CHOP(period=3, offset=offset)
    expected = arr(chop_oracle(high, low, close, 3, offset))
    assert_chop_row(result, expected, time_axis=time_of(frame), period=3, offset=offset,
                    label=f'offset={offset}', length=8)
    problems = tolerance_problems(result.chop, expected)
    assert not problems, f'offset={offset}: ' + '; '.join(problems)
    assert np.array_equal(np.isnan(result.chop), np.isnan(expected)), 'shifted NaN mask moved'
    if abs(offset) >= 8:
        assert np.isnan(result.chop).all(), f'|offset|={abs(offset)} >= length must be all NaN'


def test_default_offset_is_zero():
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    columns = offline_columns(pool)
    default = pool.CHOP(period=3)
    explicit = pool.CHOP(period=3, offset=0)
    assert same_values(default.chop, explicit.chop), 'the default offset is not 0'
    expected = arr(chop_oracle(columns['high'], columns['low'], columns['close'], 3, 0))
    assert tolerance_problems(default.chop, expected) == []


def test_slices_keep_the_full_history_and_the_shift_runs_first():
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    columns = offline_columns(pool)
    axis = time_of(frame)
    full = pool.CHOP(period=14, offset=0)
    for start in (6, 14, 45, 79):
        sliced = pool.CHOP(axis[start], period=14, offset=0)
        problems = vector_problems(sliced.chop, full.chop[start:])
        if not np.array_equal(time_of(sliced), axis[start:]):
            problems = list(problems) + ['the slice axis is not the requested range']
        if len(sliced) != 80 - start:
            problems = list(problems) + [f'slice length={len(sliced)} expected {80 - start}']
        assert not problems, f'slice at {start}: ' + '; '.join(problems)
        if start >= 13:
            assert math.isfinite(sliced.chop[0]), 'the warmup was reset at the slice boundary'
    # shift BEFORE trim: a negative offset loses its row at the end of the FULL axis,
    # so the last full-axis row must be NaN even inside a warm slice.
    for offset in (1, -1, 2):
        sliced = pool.CHOP(axis[45], period=14, offset=offset)
        expected = arr(chop_oracle(columns['high'], columns['low'], columns['close'],
                                   14, offset))
        assert vector_problems(sliced.chop, expected[45:]) == [], f'slice offset={offset}'
        full_shifted = pool.CHOP(period=14, offset=offset)
        assert vector_problems(sliced.chop, full_shifted.chop[45:]) == [], \
            'the slice was shifted after the trim'
    tail = pool.CHOP(axis[-1], axis[-1], period=14, offset=-1)
    assert len(tail) == 1 and math.isnan(tail.chop[0]), \
        'the last full-axis row shifted by -1 must be NaN inside a 1-bar slice'
    # a subrange with an end also trims on the right
    inner = pool.CHOP(axis[5], axis[15], period=14, offset=0)
    assert len(inner) == 11
    assert vector_problems(inner.chop, full.chop[5:16]) == []


# --------------------------------------------------------- public: parameters and cache

def test_parameters_report_the_effective_integer_pair():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = pool.CHOP(period=3, offset=-2)
    parameters = dict(result.parameters or {})
    assert parameters == {'period': 3, 'offset': -2}, parameters
    assert type(parameters['period']) is int and type(parameters['offset']) is int


INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(2.0, id='float-equal-two'),
    pytest.param(3.0, id='float-equal-three'),
    pytest.param(np.float64(3.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param(2 + 0j, id='complex-equal-two'),
    pytest.param('2', id='digit-string'),
    pytest.param(b'2', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(1, id='one-is-below-the-minimum'),
    pytest.param(-2, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(1), id='numpy-one'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(np.uint64(1), id='numpy-unsigned-one'),
    pytest.param(np.timedelta64(2, 'm'), id='timedelta64-is-not-an-integer'),
    pytest.param(np.timedelta64(2, 'D'), id='timedelta64-days'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
]

INVALID_OFFSETS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(False), id='numpy-bool'),
    pytest.param(0.0, id='float-equal-zero'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(np.float64(-1.0), id='numpy-float'),
    pytest.param(-1.5, id='non-integer-float'),
    pytest.param('1', id='digit-string'),
    pytest.param(b'1', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param([1], id='unhashable-list'),
    pytest.param({1}, id='unhashable-set'),
    pytest.param(np.array([1]), id='unhashable-array'),
    pytest.param(np.array(1), id='zero-dimensional-array'),
    pytest.param(np.timedelta64(1, 'm'), id='timedelta64-is-not-an-integer'),
]


def _warmed_pool():
    """One pool warmed with two distinct entries: (2, +1) and (3, +1).

    A bool or float alias of 1 must be rejected even though the offset=+1 entries
    exist, otherwise a warm True/1.0 request would silently return a cached answer.
    """
    frame = bar_frame(HIGH_C, LOW_C, CLOSE_C)
    pool = offline_pool(frame)
    warm = pool.CHOP(period=2, offset=1)
    other = pool.CHOP(period=3, offset=1)
    default = pool.CHOP(period=2, offset=0)
    return pool, {name: getattr(row, ROW).copy() for name, row in
                  (('warm', warm), ('other', other), ('default', default))}


def _valid_call(pool):
    return pool.CHOP(period=2, offset=1)


@pytest.mark.parametrize('value', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(value):
    pool, arrays = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.CHOP(period=value, offset=1)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = _valid_call(pool)
    assert same_values(after.chop, arrays['warm'])
    assert same_values(pool.CHOP(period=3, offset=1).chop, arrays['other'])


@pytest.mark.parametrize('value', INVALID_OFFSETS)
def test_invalid_offset_is_bad_parameter_value_with_warm_cache(value):
    pool, arrays = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.CHOP(period=2, offset=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = _valid_call(pool)
    assert same_values(after.chop, arrays['warm'])
    assert same_values(pool.CHOP(period=2, offset=0).chop, arrays['default'])


@pytest.mark.parametrize('parameter', ('period', 'offset'))
def test_invalid_alias_never_returns_a_cached_answer(monkeypatch, parameter):
    pool, arrays = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid alias reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for alias in (True, 1.0, np.bool_(True), '1'):
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.CHOP(**({'period': alias, 'offset': 1} if parameter == 'period'
                             else {'period': 2, 'offset': alias}))
    # A valid but different answer must not be served from the warm entries either.
    zero = pool.CHOP(period=2, offset=0)
    assert not same_values(zero.chop, arrays['warm']), 'offset=0 returned the offset=1 cache'
    assert same_values(zero.chop, arrays['default'])


@pytest.mark.parametrize('parameter', ('period', 'offset'))
def test_unhashable_int_subclass_is_rejected_before_the_cache(monkeypatch, parameter):
    class Period(int):
        __hash__ = None

    pool, arrays = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError(f'an unhashable {parameter} reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CHOP(**({'period': Period(2), 'offset': 1} if parameter == 'period'
                         else {'period': 2, 'offset': Period(1)}))
    assert same_values(_valid_call(pool).chop, arrays['warm'])


def test_unhashable_non_integer_is_rejected_before_the_cache(monkeypatch):
    class Field(str):
        __hash__ = None

    pool, _ = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unsupported unhashable parameter reached the cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CHOP(period=Field('2'), offset=1)


@pytest.mark.parametrize('warmed', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('parameter', ('period', 'offset'))
@pytest.mark.parametrize('unit', ('ns', 'D'))
def test_numpy_durations_are_rejected_before_the_cache(monkeypatch, warmed, parameter, unit):
    pool, _ = _warmed_pool() if warmed else (offline_pool(bar_frame(HIGH_C, LOW_C, CLOSE_C)), None)
    lookups = []
    original = pool.get_indicator_out_cached

    def observed(*args, **kwargs):
        lookups.append(args[0])
        return original(*args, **kwargs)

    arguments = {'period': 2, 'offset': 1}
    arguments[parameter] = np.timedelta64(arguments[parameter], unit)
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', observed)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CHOP(**arguments)
    assert lookups == [], 'a duration reached the indicator result cache'


def test_numpy_integer_period_and_offset_are_accepted_without_poisoning_the_cache():
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    columns = offline_columns(pool)
    reference = pool.CHOP(period=3, offset=1)
    expected = arr(chop_oracle(columns['high'], columns['low'], columns['close'], 3, 1))
    assert tolerance_problems(reference.chop, expected) == []
    for period in (np.int64(3), np.int16(3), np.uint64(3), 3):
        for offset in (np.int64(1), np.int8(1), np.uint64(1), 1):
            result = pool.CHOP(period=period, offset=offset)
            assert same_values(result.chop, reference.chop), \
                f'{type(period).__name__}/{type(offset).__name__} gave another answer'
            parameters = dict(result.parameters or {})
            assert parameters['period'] == 3 and parameters['offset'] == 1
            assert type(parameters['period']) is int and type(parameters['offset']) is int
    negative = pool.CHOP(period=np.int64(4), offset=np.int64(-2))
    assert tolerance_problems(negative.chop, arr(chop_oracle(columns['high'], columns['low'],
                                                             columns['close'], 4, -2))) == []
    zero = pool.CHOP(period=np.uint64(2), offset=np.uint64(0))
    assert tolerance_problems(zero.chop, arr(chop_oracle(columns['high'], columns['low'],
                                                         columns['close'], 2, 0))) == []
    # plain ints still answer identically after the numpy-key calls
    assert same_values(pool.CHOP(period=3, offset=1).chop, reference.chop)


@pytest.mark.parametrize('period', [
    pytest.param(2 ** 64, id='beyond-uint64'),
    pytest.param(2 ** 64 + 7, id='far-beyond-uint64'),
    pytest.param(np.uint64(2 ** 64 - 1), id='uint64-max'),
    pytest.param(np.int64(2 ** 63 - 1), id='int64-max'),
])
def test_huge_period_is_all_nan_of_its_own_length(period):
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = pool.CHOP(period=2, offset=1)
    result = pool.CHOP(period=period, offset=1)
    assert result.chop.shape == (12,) and result.chop.dtype == np.dtype('float64')
    assert np.isnan(result.chop).all(), 'no history of this length may warm such a period'
    assert np.array_equal(time_of(result), time_of(frame))
    parameters = dict(result.parameters or {})
    assert parameters['period'] == int(period), (period, parameters)
    assert type(parameters['period']) is int, parameters
    assert same_values(pool.CHOP(period=2, offset=1).chop, warm.chop)


@pytest.mark.parametrize('offset', [
    pytest.param(2 ** 64, id='beyond-uint64'),
    pytest.param(-(2 ** 64), id='below-int64'),
    pytest.param(np.uint64(2 ** 64 - 1), id='uint64-max'),
    pytest.param(np.int64(2 ** 63 - 1), id='int64-max'),
    pytest.param(np.int64(-(2 ** 63)), id='int64-min'),
    pytest.param(10 ** 30, id='python-huge'),
])
def test_huge_offset_is_all_nan_without_overflow(offset):
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = pool.CHOP(period=2, offset=1)
    result = pool.CHOP(period=2, offset=offset)
    assert result.chop.shape == (12,) and result.chop.dtype == np.dtype('float64')
    assert np.isnan(result.chop).all(), f'offset={offset} wrapped into the axis'
    parameters = dict(result.parameters or {})
    assert parameters['offset'] == int(offset), (offset, parameters)
    assert type(parameters['offset']) is int, parameters
    assert same_values(pool.CHOP(period=2, offset=1).chop, warm.chop)


def test_short_history_keeps_length_and_dtype_without_raising():
    frame = distinct_frame(13)  # one bar below the default period 14
    pool = offline_pool(frame)
    result = pool.CHOP()
    assert numeric_rows(result) == {ROW}
    assert len(result) == 13 and result.chop.shape == (13,)
    assert result.chop.dtype == np.dtype('float64')
    assert np.isnan(result.chop).all(), 'a history below the period never warms up'
    assert np.array_equal(time_of(result), time_of(frame))
    assert 'chop' in result.drawing_metadata()['series'], 'the all-NaN row stays declared'


def test_np_errstate_of_the_caller_is_untouched():
    """The R == 0 and S == 0 windows are the exact places a non-masked division or a
    log10(0) would raise; the caller's policy must survive and no warning may leak."""
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    baseline = np.geterr()
    frame = bar_frame(R_ZERO_HIGH, R_ZERO_LOW, R_ZERO_CLOSE)
    pool = offline_pool(frame)
    try:
        np.seterr(**strict)
        result = pool.CHOP(period=2, offset=0)
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == strict, 'CHOP changed the caller float policy'
    assert vector_problems(result.chop, arr(R_ZERO_CHOP)) == []
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        offline_pool(bar_frame(GAP_HIGH, GAP_LOW, GAP_CLOSE),
                     restore_empty_bars=False).CHOP(period=2, offset=0)
        offline_pool(bar_frame(FLAT_ZERO_HIGH, FLAT_ZERO_LOW, FLAT_ZERO_CLOSE)).CHOP(
            period=2, offset=0)


# ------------------------------------------------------------------ passive ATR reuse check

def test_public_atr_tr_row_matches_the_same_scalar_truth():
    """Passive control (green on the base, no CHOP needed): the contract reuses the
    ATR(smooth=1, ma_type='sma') tr row, so THAT series must equal the scalar TR the
    CHOP oracle builds from the raw table. This pins the TR semantics both indicators
    share without ever using LTI code as a CHOP expected value."""
    frame = distinct_frame(50)
    pool = offline_pool(frame)
    atr = pool.ATR(smooth=1, ma_type='sma')
    expected = tr_scalar(frame.high.to_numpy(dtype=np.float64),
                         frame.low.to_numpy(dtype=np.float64),
                         frame.close.to_numpy(dtype=np.float64))
    assert tolerance_problems(np.asarray(atr.tr, dtype=np.float64), arr(expected)) == []
    assert same_values(atr.atr, atr.tr), 'ATR with smooth=1 must answer the TR itself'
    # the same on the vector C table where the first-bar rule matters
    small = offline_pool(bar_frame(HIGH_C, LOW_C, CLOSE_C)).ATR(smooth=1, ma_type='sma')
    assert same_values(small.tr, [0.0, 3.0, 1.0])


# --------------------------------------------------------------- catalog, help, drawing

def _chop_module():
    return importlib.import_module(MODULE)


def test_chop_is_listed_and_documented():
    assert 'CHOP' in lti.indicators_list()
    assert 'CHOP(' in str(lti.help(2)), 'CHOP is missing from the indicator help'


def test_module_help_states_the_offset_and_the_above_100_rule():
    doc = str(_chop_module().__doc__ or '').lower()
    assert 'chop(' in doc, 'the module docstring must show the public signature'
    assert 'offset' in doc, 'the public help never explains offset'
    assert 'nan' in doc, 'the help must state when NaN is returned'
    assert '100' in doc, 'the formula/levels anchor of the contract is missing from the help'


def _resolve_panels(metadata):
    """Resolve drawing panels the way plotting._plot_layout does."""
    series = metadata['series']
    resolved = {}
    for layer in metadata['layers']:
        kind = layer['kind']
        if kind == 'line':
            field = layer['field']
            resolved[field] = layer.get('panel') or series[field]['scale'] \
                or layer.get('group') or 'price'
        elif kind == 'level':
            resolved[f"level:{layer['value']!r}"] = layer['scale']
    return resolved


def test_drawing_declaration_and_runtime_metadata():
    module = _chop_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series()
    assert [item['name'] for item in module.OUTPUT_SERIES] == [ROW]

    frame = distinct_frame(60)
    pool = offline_pool(frame)
    result = pool.CHOP()
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == {ROW}, metadata['series']
    described = metadata['series'][ROW]
    assert described['scale'] not in (None, 'price', 'volume'), described
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    levels = [layer for layer in metadata['layers'] if layer['kind'] == 'level']
    assert [layer['field'] for layer in lines] == [ROW], metadata['layers']
    assert sorted(layer['value'] for layer in levels) == sorted(LEVELS), levels
    for layer in levels:
        assert layer['scale'] == described['scale'], layer
    forbidden = [layer for layer in metadata['layers'] if layer['kind'] == 'axis_limits']
    assert not forbidden, f'an axis limit would clamp the plot away from the data: {forbidden}'
    panels = _resolve_panels(metadata)
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) == described['scale'], panels
    assert result.data['output_series'] == module.OUTPUT_SERIES
    for view, label in ((result[:5], 'slice'), (result.copy(), 'copy')):
        assert view.data['output_series'] == module.OUTPUT_SERIES, label
        assert set(view.drawing_metadata()['series']) == {ROW}, label
    assert numeric_rows(result) == {ROW}


# ------------------------------------------------------------------------- Agg plotting

def _panel_lines(fig, field):
    return [(index, line) for index, axis in enumerate(fig.axes)
            for line in axis.lines if line.get_label() == field]


def _level_lines(axis, value):
    return [line for line in axis.lines
            if np.asarray(line.get_ydata()).size > 0
            and np.all(np.asarray(line.get_ydata(), dtype=np.float64) == value)]


def test_plot_draws_the_line_and_both_levels_on_a_panel_of_its_own():
    frame = distinct_frame(70)
    pool = offline_pool(frame)
    result = pool.CHOP()
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 3, 'CHOP must add exactly one panel of its own'
        expected_x = np.asarray(date2num(result.time), dtype=np.float64)
        holders = _panel_lines(fig, ROW)
        assert [index for index, _ in holders] == [2], f'{ROW} drawn on the wrong axes'
        _index, line = holders[0]
        xs = as_float_axis(line.get_xdata())
        ys = np.asarray(line.get_ydata(), dtype=np.float64)
        assert xs.shape == expected_x.shape and ys.shape == result.chop.shape
        np.testing.assert_allclose(xs, expected_x, rtol=0, atol=1e-9)
        assert vector_problems(ys, result.chop) == [], 'the drawn chop row differs'
        for value in LEVELS:
            assert _level_lines(fig.axes[2], value), \
                f'the declared level {value} was not drawn on the chop panel'
        for index, axis in enumerate(fig.axes[:2]):
            labels = {line.get_label() for line in axis.lines}
            assert ROW not in labels, f'the chop line leaked onto axis {index}'
            for value in LEVELS:
                assert not _level_lines(axis, value), f'level {value} leaked onto axis {index}'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_shows_values_above_100_without_clamping():
    """The vector C answer 200 must be visible: no 0..100 axis limit may crop it."""
    frame = bar_frame(HIGH_C, LOW_C, CLOSE_C)
    pool = offline_pool(frame)
    result = pool.CHOP(period=2, offset=0)
    assert result.chop[2] == 200.0
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        panel = fig.axes[2]
        assert panel.get_ylim()[1] >= 200.0, \
            f'the panel clamped above 100: ylim={panel.get_ylim()}'
        assert panel.get_ylim()[0] <= 0.0, f'the panel cropped the zero end: {panel.get_ylim()}'
        holders = _panel_lines(fig, ROW)
        assert holders and holders[0][0] == 2
        ys = np.asarray(holders[0][1].get_ydata(), dtype=np.float64)
        assert ys[np.nanargmax(ys)] == 200.0
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_of_all_nan_rows_and_of_a_shifted_row_still_draws():
    opened = set(plt.get_fignums())
    tiny_pool = offline_pool(distinct_frame(5))
    tiny = tiny_pool.CHOP()
    assert np.all(np.isnan(tiny.chop))
    fig = tiny.plot()
    try:
        holders = _panel_lines(fig, ROW)
        assert len(holders) == 1 and holders[0][0] == 2, 'the all-NaN row vanished'
        assert np.all(np.isnan(np.asarray(holders[0][1].get_ydata(), dtype=np.float64)))
        for value in LEVELS:
            assert _level_lines(fig.axes[2], value), 'levels must stay with the panel'
    finally:
        plt.close(fig)

    frame = distinct_frame(40)
    pool = offline_pool(frame)
    shifted = pool.CHOP(period=3, offset=-1)
    fig = shifted.plot()
    try:
        holders = _panel_lines(fig, ROW)
        assert [index for index, _ in holders] == [2]
        ys = np.asarray(holders[0][1].get_ydata(), dtype=np.float64)
        assert vector_problems(ys, shifted.chop) == [], 'the plot drew the unshifted row'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


# ------------------------------------------------------------------ real online local path

BARS_PER_DAY = 1440


def minute_rows(count=BARS_PER_DAY):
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
    database = lti_environment.work / 'chop-online.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False)
    try:
        yield pool, source, rows, database
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def row_axis(rows, begin=0, stop=None):
    return np.array([row[0] for row in rows[begin:stop]], dtype='datetime64[ms]')


def row_column(rows, index):
    return np.array([row[index] for row in rows], dtype=np.float64)


def online_column(pool, field):
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the harness itself (adapter -> LTI SQLite -> OHLCV reader);
    # it does not touch CHOP and stays green on the base.
    pool, source, rows, _database = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, field in enumerate(('open', 'high', 'low', 'close', 'volume'), start=1):
        assert same_values(online_column(pool, field), row_column(rows, position)), field


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows, _database = online_pool
    high, low = row_column(rows, 2), row_column(rows, 3)
    close = row_column(rows, 4)
    for period, offset in ((14, 0), (2, 1), (5, -2)):
        result = pool.CHOP(SYMBOL, '1m', START, START, period=period, offset=offset)
        expected = arr(chop_oracle(high, low, close, period, offset))
        assert_chop_row(result, expected, time_axis=row_axis(rows), period=period,
                        offset=offset, label=f'online period={period} offset={offset}',
                        length=BARS_PER_DAY)
        problems = tolerance_problems(result.chop, expected)
        assert not problems, f'online period={period} offset={offset}: ' + '; '.join(problems)
        # the same numbers must follow from the adapter rows, not only from LTI's table
        assert tolerance_problems(result.chop, arr(chop_oracle(online_column(pool, 'high'),
                                                               online_column(pool, 'low'),
                                                               online_column(pool, 'close'),
                                                               period, offset))) == []
    assert first_finite(pool.CHOP(SYMBOL, '1m', START, START).chop) == 13


def test_online_subrange_keeps_the_prehistory(online_pool):
    pool, _, rows, _database = online_pool
    full = pool.CHOP(SYMBOL, '1m', START, START, period=14, offset=0)
    sliced = pool.CHOP(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                       period=14, offset=0)
    assert vector_problems(sliced.chop, full.chop[720:]) == []
    assert np.array_equal(time_of(sliced), row_axis(rows, 720))
    assert len(sliced) == BARS_PER_DAY - 720
    assert math.isfinite(sliced.chop[0]), 'the warmup was reset at the online slice boundary'


def test_online_repeated_invalid_and_huge_calls(online_pool):
    pool, source, rows, _database = online_pool
    warm = pool.CHOP(SYMBOL, '1m', START, START, period=3, offset=1)
    requests_after_warm = len(source.requests)
    for alias in (True, 3.0, np.bool_(True), 1, 0, -2, '3', None, [3],
                  np.timedelta64(3, 'm')):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CHOP(SYMBOL, '1m', START, START, period=alias, offset=1)
    for alias in (True, 1.0, '1', None, [1], {1}):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CHOP(SYMBOL, '1m', START, START, period=3, offset=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'
    huge = pool.CHOP(SYMBOL, '1m', START, START, period=2 ** 64, offset=10 ** 30)
    assert np.isnan(huge.chop).all() and len(huge) == BARS_PER_DAY
    after = pool.CHOP(SYMBOL, '1m', START, START, period=3, offset=1)
    assert same_values(after.chop, warm.chop)


def test_online_reader_after_the_producer_closed_the_cache(online_pool):
    """The producer closes its SQLite handle; a separate pool reads the same file back.

    The restarted pool is built through the adapter id string, so it could ask the
    source for bars again; the request counter proves it read only what the producer
    stored, and the restarted answer is bit-identical to the produced one."""
    pool, source, _, database = online_pool
    result = pool.CHOP(SYMBOL, '1m', START, START, period=14, offset=0)
    produced = result.chop.copy()
    requests_before = len(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()

    restarted = lti.Indicators(SOURCE_ID, START, START, quotation_database=str(database),
                               print_log=False)
    try:
        reread = restarted.CHOP(SYMBOL, '1m', START, START, period=14, offset=0)
        assert vector_problems(reread.chop, produced) == []
    finally:
        restarted.source_data.sql_bars_cache.sl3base.close()
    assert len(source.requests) == requests_before, 'the reader asked the adapter for bars again'


# Public regressions from TASK-045 review: one live snapshot and finite logarithms.
@pytest.mark.parametrize('change', ['update-current', 'new-bar'])
def test_review_live_calculation_uses_one_source_snapshot(monkeypatch, lti_environment, change):
    from support.clock import Clock

    class ChangingSource(LocalSource):
        def bars_online_request(self, *args):
            result = super().bars_online_request(*args)
            self.select(1)
            return result

    times = [utc(START) + i * MINUTE for i in range(3)]
    original = [(t, 10., 11., 10., 10., 1.) for t in times]
    updated = [*original[:-1], (times[-1], 10., 14., 10., 10., 1.)]
    before, after = (original, updated) if change == 'update-current' else (original[:-1], original)
    source = ChangingSource([{(SYMBOL, '1m'): rows} for rows in (before, after)], history_start=START)
    Clock(str(times[-1] + np.timedelta64(5, 's'))).install(monkeypatch)
    pool = lti.Indicators(source.install(monkeypatch), START, with_incomplete_bar=True,
                          quotation_database=str(lti_environment.work / ('live-' + change + '.sqlite')),
                          print_log=False)
    try:
        first = pool.CHOP(SYMBOL, '1m', period=2)
        np.testing.assert_array_equal(first.time, row_axis(before))
        np.testing.assert_allclose(first.chop, [math.nan] + [100.] * (len(before) - 1),
                                   rtol=1e-12, atol=ATOL)
        assert len(source.requests) == 1, 'one CHOP calculation re-read the live source'

        # A new request may see the changed candle, but must use its entire snapshot.
        pool.reset()
        second = pool.CHOP(SYMBOL, '1m', period=2)
        expected = chop_oracle(row_column(after, 2), row_column(after, 3), row_column(after, 4), 2)
        np.testing.assert_array_equal(second.time, row_axis(after))
        np.testing.assert_allclose(second.chop, expected, rtol=1e-12, atol=ATOL)
        assert len(source.requests) == 2
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('scale', [1., float(2 ** 1021)], ids=['ordinary', 'overflowing-sum'])
def test_review_finite_chop_survives_unrepresentable_sum(policy, scale):
    pool = offline_pool(bar_frame([6 * scale] * 2, [scale] * 2, [4 * scale] * 2))
    with np.errstate(all=policy):
        original_policy = np.geterr().copy()
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            result = pool.CHOP(period=2)
        assert np.geterr() == original_policy
    # S/R = (5*scale + 5*scale)/(5*scale) = 2 without representing S itself.
    np.testing.assert_array_equal(np.isnan(result.chop), [True, False])
    np.testing.assert_array_equal(result.time, pool.OHLCV().time)
    np.testing.assert_allclose(result.chop[-1], 100., rtol=1e-12, atol=ATOL)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_review_finite_chop_survives_unrepresentable_ratio(policy):
    large, small, delta = 2. ** 450, 2. ** -550, 2. ** -600
    pool = offline_pool(bar_frame([large, small + delta, small + delta],
                                  [large, small, small], [large, small, small]))
    with np.errstate(all=policy):
        original_policy = np.geterr().copy()
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            result = pool.CHOP(period=2)
        assert np.geterr() == original_policy
    # Last S rounds to 2**450 and R is exactly 2**-600. log2(S/R) = 1050.
    np.testing.assert_array_equal(np.isnan(result.chop), [True, False, False])
    np.testing.assert_array_equal(result.time, pool.OHLCV().time)
    np.testing.assert_allclose(result.chop[-1], 105000., rtol=1e-12, atol=ATOL)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('case', ['atr-percent', 'atr-percent-gap', 'range', 'range-control',
                                  'true-range-recovery'])
def test_review_only_true_range_and_scaled_window_range_are_needed(policy, case):
    large = 2. ** 1023
    center = large / 16.
    if case == 'atr-percent':
        high, low, close = [large] * 2, [1.] * 2, [1.] * 2
        expected = [math.nan, 100.]
    elif case == 'atr-percent-gap':
        small, delta = 2. ** -550, 2. ** -600
        high, low, close = [2. ** 500, small + delta, small + delta], [2. ** 500, small, small], \
                           [2. ** 500, small, small]
        expected = [math.nan, 0., 110000.]
    elif case in ('range', 'range-control'):
        scale = 1. if case == 'range' else 0.25
        high, low, close = [center * scale, large * scale], [-large * scale, center * scale], \
                           [center * scale, large * scale]
        expected = [math.nan, 0.]
    else:
        high, low, close = [large, large, 11., 11., 11.], [-large, -large, 10., 10., 10.], \
                           [1., 1., 10., 10., 10.]
        # Each initial TR is 2*large. After both leave, S=10+1 and then 1+1.
        expected = [math.nan, 100., 0., 100. * math.log10(11.) / math.log10(2.), 100.]
    pool = offline_pool(bar_frame(high, low, close))
    raw = pool.OHLCV()
    np.testing.assert_array_equal(raw.high, high)
    np.testing.assert_array_equal(raw.low, low)
    np.testing.assert_array_equal(raw.close, close)
    with np.errstate(all=policy):
        original_policy = np.geterr().copy()
        with warnings.catch_warnings():
            warnings.simplefilter('error', RuntimeWarning)
            result = pool.CHOP(period=2)
        assert np.geterr() == original_policy
    np.testing.assert_array_equal(result.time, raw.time)
    np.testing.assert_array_equal(np.isnan(result.chop), np.isnan(expected))
    np.testing.assert_allclose(result.chop, expected, rtol=1e-12, atol=ATOL)


# TASK-045 FIX3: approved shared-TR scope and public ATR compatibility.
@pytest.mark.parametrize('case', ['ordinary', 'gap', 'missing'])
def test_atr_and_chop_use_one_true_range_function(monkeypatch, case):
    atr_module = importlib.import_module('live_trading_indicators.indicators_set.ATR')
    frame = distinct_frame(40)
    if case == 'gap':
        frame.loc[20:, ['open', 'high', 'low', 'close']] += 1000.0
    elif case == 'missing':
        frame.loc[20, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[20, 'volume'] = 0.0
    pool = offline_pool(frame, restore_empty_bars=False)
    raw = pool.OHLCV()
    expected_tr = np.asarray(tr_scalar(raw.high, raw.low, raw.close))
    original = atr_module.calc_true_range
    calls = []

    def observed(high, low, close):
        calls.append(tuple(np.array(a, copy=True) for a in (high, low, close)))
        return original(high, low, close)

    monkeypatch.setattr(atr_module, 'calc_true_range', observed)
    atr = pool.ATR(smooth=1, ma_type='sma')
    assert len(calls) == 1
    np.testing.assert_array_equal(atr.tr, expected_tr)
    # The accepted MA path supplies ATR and ATR% from the unchanged shared TR.
    from live_trading_indicators.move_average import ma_calculate, MA_Type
    expected_atr = ma_calculate(expected_tr, 1, MA_Type.sma)
    np.testing.assert_array_equal(atr.atr, expected_atr)
    np.testing.assert_array_equal(atr.atrp, expected_atr / raw.close * 100)
    chop = pool.CHOP(period=3)
    assert len(calls) == 2, 'CHOP must call the same ATR function once for this snapshot'
    for captured in calls:
        for actual, expected in zip(captured, (raw.high, raw.low, raw.close)):
            np.testing.assert_array_equal(actual, expected)
    np.testing.assert_allclose(chop.chop, chop_oracle(raw.high, raw.low, raw.close, 3),
                               rtol=1e-12, atol=ATOL, equal_nan=True)


@pytest.mark.parametrize('layout', ['contiguous', 'readonly', 'strided'])
def test_shared_atr_true_range_preserves_input_and_legacy_values(layout):
    atr_module = importlib.import_module('live_trading_indicators.indicators_set.ATR')
    high = np.array([11., 11., 31., 14., 15., 19.])
    low = high - np.array([1., 0., 2., 1., 3., 4.])
    close = high - np.array([0., 0., 1., 0., 2., 1.])
    arrays = [high, low, close]
    if layout == 'strided':
        arrays = [np.repeat(a, 2)[::2] for a in arrays]
    if layout == 'readonly':
        for a in arrays:
            a.flags.writeable = False
    before = [a.copy() for a in arrays]
    result = atr_module.calc_true_range(*arrays)
    np.testing.assert_array_equal(result, tr_scalar(*before))
    for actual, expected in zip(arrays, before):
        np.testing.assert_array_equal(actual, expected)
