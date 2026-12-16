"""Independent TASK-049 Stochastic RSI (StochRSI) checks written from the approved
contract only (canonical TASK-049.json, base e954d77462278ef9f434cbadde50a00ebdbc8312).

Two heterogeneous oracles back every number:

* the verbatim contract vector: close=[10,12,10,12,14,12,14] with (2,3,2,2) gives
  value_k=[NaN x5, 50, 225/7] and value_d=[NaN x6, 575/14]; the intermediate raw row
  (smooth_k=1) hits exactly 100 at the window upper bound and exactly 0 at the lower
  bound, so the normalization anchors are dyadic and implementation-order free;
* an independent pure-Python scalar oracle: Wilder smoothing straight from the price
  changes (seed = mean of the first `period_rsi` changes landing on bar `period_rsi`,
  then s = (s*(p-1)+x)/p), the documented baseline flat rule U+D == 0 -> RSI = 100
  (the known base RSI quirk, deliberately not "fixed" here: on a window that also
  holds moving RSI rows it is observable, on any all-flat window it is NaN either
  way), then consecutive full extrema windows and two strict consecutive SMAs.
  LTI code is never the expected value; the public RSI is only a passive reuse
  control of the input series that the contract reuses (it stays green on the base).

Contract semantics under test:

- raw = 100*(RSI - min)/(max - min) over the last `period_stoch` RSI rows including
  the current bar; before the window is complete and at max == min raw is NaN - the
  Stochastic oscillator's flat-window 0 substitution is explicitly rejected here.
- value_k = SMA(raw, smooth_k), value_d = SMA(value_k, smooth_d) over FULL
  CONSECUTIVE windows: a NaN poisons exactly the windows containing it and the next
  complete finite window recovers (unlike the project MA carry/skip-NaN rules).
  smooth_d = 0 disables the D calculation, the row, its metadata and its drawing;
  K is then identical to the D-on K in both request orders of one pool.
- period_rsi, period_stoch, smooth_k are positive integers, smooth_d is an integer
  >= 0; bool/float/complex/str/None/containers/unhashables/np.timedelta64/NaT are
  LTIExceptionBadParameterValue BEFORE the result cache is consulted; signed/unsigned
  NumPy ints normalize to plain ints without poisoning the key; huge ints answer
  all-NaN of the axis length with exact metadata; short history never raises.
- Rows are float64 on the full OHLCV axis (trim only after calculation); drawing
  declares one line per present output on its own 0..100 scale with the 20 and 80
  levels; the value parameter is exactly one of close/open/high/low/volume.

Baseline split on the approved base (no StochRSI module yet): the oracle, control,
hazard and online-harness tests below are green; every public StochRSI call raises
LTIExceptionIndicatorNotFound (or ModuleNotFoundError on the DRAWING import) and the
two strict catalog tests in test_legacy_compatibility.py fail on the missing module -
that split is recorded in the task evidence.

Limits: LTI sums its windows in its own order and its MA seed uses its own summation,
so oracle-derived finite values are compared with an absolute tolerance of 1e-9 (plus
1e-12 relative); dtype, length, time axis and the NaN mask must match bit-exactly.
Bitwise equality is used only where any implementation of the spec must agree: the
dyadic contract anchors (50, 0, 100 and the /2 halves of the monotone-then-mixed
table) and slice-versus-full answers. Plots keep a strong reference to their owning
Indicators pool for their whole lifetime (the known weakref lifetime defect is a base
issue outside this task).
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

MODULE = 'live_trading_indicators.indicators_set.StochRSI'
SYMBOL = 'stochrsi/test'
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
ATOL = 1e-9
K_ROW = 'value_k'
D_ROW = 'value_d'
LEVELS = (20, 80)
FIELDS = ('close', 'open', 'high', 'low', 'volume')
# adapter row layout is (time, open, high, low, close, volume)
ROW_COLUMNS = {name: position + 1 for position, name in
               enumerate(('open', 'high', 'low', 'close', 'volume'))}

# The acceptance vector of the approved contract, verbatim: (period_rsi, period_stoch,
# smooth_k, smooth_d) = (2, 3, 2, 2) over close = [10,12,10,12,14,12,14].
ACCEPT_CLOSE = (10., 12., 10., 12., 14., 12., 14.)
ACCEPT_K = (math.nan, math.nan, math.nan, math.nan, math.nan, 50., 225. / 7.)
ACCEPT_D = (math.nan, math.nan, math.nan, math.nan, math.nan, math.nan, 575. / 14.)
# With smooth_k = 1 the K row IS the raw normalization: exact 100 (RSI at the window
# upper bound), exact 0 (lower bound) and 450/7; smoothing K again by 2 gives the
# exact 50 and 225/7 anchors.
ACCEPT_K1 = (math.nan, math.nan, math.nan, math.nan, 100., 0., 450. / 7.)
ACCEPT_D1 = (math.nan, math.nan, math.nan, math.nan, math.nan, 50., 225. / 7.)

# Monotone rise keeps RSI at exactly 100 (a constant-RSI stretch -> NaN), then a mixed
# tail recovers; every finite raw lands on an exact 0, 60 or 100 (self-cancelling
# window extremes), so every K/D value below is bit-exact under any spec-following
# implementation: K = [NaN x6, 30, 30, 50, 50], D = [NaN x7, 30, 40, 50].
MONO_CLOSE = (10., 11., 12., 13., 14., 13., 14.5, 13.5, 15.5, 14.)
MONO_RAW = (math.nan, math.nan, math.nan, math.nan, math.nan, 0., 60., 0., 100., 0.)
MONO_K = (math.nan, math.nan, math.nan, math.nan, math.nan, math.nan, 30., 30., 50., 50.)
MONO_D = (math.nan,) * 7 + (30., 40., 50.)

FLAT_CLOSE = (12.,) * 18                       # constant price: RSI flat -> all NaN
RISE_CLOSE = (10., 11., 12., 13., 14., 15., 16.)    # constant RSI 100 -> all NaN
FALL_CLOSE = (16., 15., 14., 13., 12., 11., 10.)    # constant RSI 0 -> all NaN
# A flat prefix seeds Wilder with zeros; the base RSI flat rule then reads those
# U+D == 0 rows as 100, and a window that mixes that prefix with a moving RSI row is
# finite, not NaN. The public RSI passive control pins this input semantics on base.
FLAT_THEN_MOVE = (12., 12., 12., 12., 10., 12., 9., 13.)

DEFAULTS = (14, 14, 3, 3)


# -------------------------------------------------------------------------------- oracle

def wilder_rsi_oracle(values, period):
    """Standard Wilder RSI straight from the price changes: the seed is the mean of
    the first `period` changes and lands on bar `period`; then s=(s*(p-1)+x)/p.
    RSI = 100*U/(U+D), with the documented baseline rule U+D == 0 -> 100; rows before
    the seed bar are NaN. Nothing here reads LTI code."""
    values = [float(value) for value in values]
    size = len(values)
    result = [math.nan] * size
    if size < period + 1:
        return result
    gains, losses = [], []
    for index in range(1, size):
        delta = values[index] - values[index - 1]
        gains.append(delta if delta > 0 else 0.0)
        losses.append(-delta if delta < 0 else 0.0)
    gain = math.fsum(gains[:period]) / period
    loss = math.fsum(losses[:period]) / period
    for index in range(1, size):
        if index < period:
            continue
        if index > period:
            gain = (gain * (period - 1) + gains[index - 1]) / period
            loss = (loss * (period - 1) + losses[index - 1]) / period
        divider = gain + loss
        result[index] = 100.0 if divider == 0.0 else 100.0 * gain / divider
    return result


def strict_sma_oracle(values, period):
    """SMA over full CONSECUTIVE windows ending at the current bar: a window with any
    NaN is NaN and the next full finite window recovers (this is NOT the project MA
    carry/skip-NaN rule). period == 1 is the identity."""
    values = [float(value) for value in values]
    result = [math.nan] * len(values)
    for index in range(period - 1, len(values)):
        window = values[index - period + 1:index + 1]
        if any(math.isnan(value) for value in window):
            continue
        result[index] = math.fsum(window) / period
    return result


def stoch_rsi_oracle(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Full contract pipeline: Wilder RSI of the selected series, then
    raw = 100*(RSI-min)/(max-min) over the last period_stoch RSI rows including the
    current bar (NaN before the window is ready and at max == min - no 0
    substitution), then the two strict SMAs. Returns (raw, k, d or None)."""
    rsi = wilder_rsi_oracle(values, period_rsi)
    raw = [math.nan] * len(values)
    for index in range(period_stoch - 1, len(values)):
        window = rsi[index - period_stoch + 1:index + 1]
        if any(math.isnan(value) for value in window):
            continue
        low, high = min(window), max(window)
        if high == low:
            continue
        # Ratio first, then the percent factor: the contract's bound anchors then
        # cancel exactly (x/x == 1, 0/x == 0) in this reference. Multiplying first is
        # the same value on the dyadic tables and still inside the tests' tolerance.
        raw[index] = (window[-1] - low) / (high - low) * 100.0
    value_k = strict_sma_oracle(raw, smooth_k)
    value_d = strict_sma_oracle(value_k, smooth_d) if smooth_d else None
    return raw, value_k, value_d


def oracle_columns(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Rows (k, d or None) as float64 arrays, the shape every public test compares."""
    _, value_k, value_d = stoch_rsi_oracle(values, period_rsi, period_stoch, smooth_k, smooth_d)
    k_row = np.asarray(value_k, dtype=np.float64)
    d_row = None if value_d is None else np.asarray(value_d, dtype=np.float64)
    return k_row, d_row


# --------------------------------------------------------- wrong-rule variants (controls)

def variant_stochastic_flat_zero(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Wrong rule used ONLY by the negative controls: the existing Stochastic
    substitutes 0 when the window is flat (max == min). The contract forbids that
    substitution at the normalization stage."""
    rsi = wilder_rsi_oracle(values, period_rsi)
    raw = [math.nan] * len(values)
    for index in range(period_stoch - 1, len(values)):
        window = rsi[index - period_stoch + 1:index + 1]
        if any(math.isnan(value) for value in window):
            continue
        low, high = min(window), max(window)
        raw[index] = 0.0 if high == low else 100.0 * (window[-1] - low) / (high - low)
    value_k = strict_sma_oracle(raw, smooth_k)
    return value_k if not smooth_d else (value_k, strict_sma_oracle(value_k, smooth_d))


def variant_price_window(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Wrong rule used ONLY by the negative controls (the contract's first named
    risk): normalize over the window extrema of the PRICES instead of the RSI."""
    values = [float(value) for value in values]
    raw = [math.nan] * len(values)
    for index in range(period_stoch - 1, len(values)):
        window = values[index - period_stoch + 1:index + 1]
        low, high = min(window), max(window)
        if high == low:
            continue
        raw[index] = 100.0 * (values[index] - low) / (high - low)
    value_k = strict_sma_oracle(raw, smooth_k)
    return value_k if not smooth_d else (value_k, strict_sma_oracle(value_k, smooth_d))


def variant_carry_sma(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Wrong rule used ONLY by the negative controls: smoothing that averages the
    finite members of a window containing NaN (project MA carry/skip-NaN style)
    instead of poisoning the whole window."""
    raw, _, _ = stoch_rsi_oracle(values, period_rsi, period_stoch, smooth_k, smooth_d)

    def carry(row, period):
        result = [math.nan] * len(row)
        for index in range(period - 1, len(row)):
            window = [value for value in row[index - period + 1:index + 1]
                      if not math.isnan(value)]
            if window:
                result[index] = math.fsum(window) / len(window)
        return result

    value_k = carry(raw, smooth_k)
    return value_k, (carry(value_k, smooth_d) if smooth_d else None)


def variant_previous_window(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Wrong rule used ONLY by the negative controls: the window EXCLUDES the current
    bar (the contract includes it)."""
    rsi = wilder_rsi_oracle(values, period_rsi)
    raw = [math.nan] * len(values)
    for index in range(period_stoch, len(values)):
        window = rsi[index - period_stoch:index]
        low, high = min(window), max(window)
        if high == low:
            continue
        raw[index] = 100.0 * (rsi[index] - low) / (high - low)
    value_k = strict_sma_oracle(raw, smooth_k)
    return value_k if not smooth_d else (value_k, strict_sma_oracle(value_k, smooth_d))


def variant_zero_seed_rsi(values, period_rsi, period_stoch, smooth_k, smooth_d):
    """Wrong rule used ONLY by the negative controls: pretend a zero change before
    the first bar (shifting every RSI row one bar early)."""
    padded = [float(values[0])] + [float(value) for value in values]
    _, value_k, value_d = stoch_rsi_oracle(padded, period_rsi, period_stoch, smooth_k, smooth_d)
    return value_k[1:], (value_d[1:] if value_d else None)


# ---------------------------------------------------------------------------- comparators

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
    """Same structure as vector_problems; finite values may differ by summation order."""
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


def problems_report(label, problems):
    assert not problems, f'{label}: ' + '; '.join(map(str, problems))


# ------------------------------------------------------------------------------- fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def close_frame(closes):
    """Valid zero-range bars around a close path (open=high=low=close), the tables the
    contract fixes are one-dimensional; volume is a flat 5.0 so a stray volume path
    cannot silently drive the close-driven expectations."""
    closes = np.asarray(closes, dtype=np.float64)
    return pd.DataFrame({
        'time': pd.date_range(START, periods=closes.size, freq=pd.to_timedelta(MINUTE)),
        'open': closes, 'high': closes, 'low': closes, 'close': closes,
        'volume': np.full(closes.size, 5.0),
    })


def distinct_fields(position):
    """Five OHLCV fields with mutually different shapes; every consecutive close and
    volume change is non-zero (verified by the oracle self-check below)."""
    opening = 100.0 + (position * 3) % 17
    closing = opening + 2.0 + 0.25 * (position % 9)
    return {
        'open': opening,
        'high': max(opening, closing) + 1.0 + 0.125 * (position % 11),
        'low': min(opening, closing) - 1.0 - 0.0625 * (position % 9),
        'close': closing,
        'volume': 5.0 + (position * 13) % 23,
    }


def distinct_columns(count=80):
    fields = [distinct_fields(float(position)) for position in range(count)]
    return {name: np.array([field[name] for field in fields], dtype=np.float64)
            for name in FIELDS}


def distinct_frame(count=80, factor=1.0):
    columns = distinct_columns(count)
    return pd.DataFrame({
        'time': pd.date_range(START, periods=count, freq=pd.to_timedelta(MINUTE)),
        **{name: values * factor for name, values in columns.items()},
    })


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def offline_field(pool, field):
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def assert_stoch_result(result, expected_k, expected_d, *, label, length,
                        parameters, bit_exact=False, time_axis=None):
    """Shared contract of every StochRSI answer: rows, axis, dtype, length, metadata."""
    comparator = vector_problems if bit_exact else tolerance_problems
    rows = {K_ROW: result.value_k}
    problems = list(comparator(result.value_k, expected_k))
    if expected_d is None:
        if D_ROW in result.data:
            problems = list(problems) + ['value_d must not exist when smooth_d == 0']
    else:
        rows[D_ROW] = result.value_d
        problems = problems + list(comparator(result.value_d, expected_d))
    if len(result) != length:
        problems = list(problems) + [f'length={len(result)} expected {length}']
    for name, row in rows.items():
        if row.dtype != np.dtype('float64'):
            problems = list(problems) + [f'{name} dtype={row.dtype} expected float64']
    if time_axis is not None and not np.array_equal(time_of(result),
                                                    np.asarray(time_axis,
                                                               dtype='datetime64[ms]')):
        problems = list(problems) + ['the answer axis is not the requested time axis']
    got_rows = numeric_rows(result)
    expected_rows = {K_ROW} if expected_d is None else {K_ROW, D_ROW}
    if got_rows != expected_rows:
        problems = list(problems) + [f'numeric rows={sorted(got_rows)} expected '
                                     f'{sorted(expected_rows)}']
    reported = dict(result.parameters or {})
    if reported != dict(parameters):
        problems = list(problems) + [f'parameters={reported} expected {dict(parameters)}']
    problems_report(label, problems)


def make_parameters(period_rsi=14, period_stoch=14, smooth_k=3, smooth_d=3, value='close'):
    return {'period_rsi': int(period_rsi), 'period_stoch': int(period_stoch),
            'smooth_k': int(smooth_k), 'smooth_d': int(smooth_d), 'value': str(value)}


# ------------------------------------------------------- base-green oracle self-checks

def test_oracle_reproduces_the_contract_vector_exactly():
    raw, value_k, value_d = stoch_rsi_oracle(ACCEPT_CLOSE, 2, 3, 2, 2)
    assert value_k[5] == 50.0 and value_k[6] == 225.0 / 7.0
    assert value_d[6] == 575.0 / 14.0
    assert [value if value == value else None for value in value_k] == \
           [None, None, None, None, None, 50., 225.0 / 7.0]
    assert [value if value == value else None for value in value_d] == \
           [None] * 6 + [575.0 / 14.0]
    # The raw row (smooth_k = 1) hits the exact normalization anchors.
    assert raw[4] == 100.0 and raw[5] == 0.0 and raw[6] == 450.0 / 7.0
    # The Wilder input itself is the hand-derived dyadic series (seed = mean of the
    # first two changes at bar 2, then the recursion).
    assert wilder_rsi_oracle(ACCEPT_CLOSE, 2) == [math.nan, math.nan, 50., 75., 87.5, 43.75, 71.875]


def test_oracle_wilder_seed_rule_by_hand():
    # period 2 on [+2,+2,+2,...]: seed = mean = 2, no losses -> RSI stays 100 exactly.
    assert wilder_rsi_oracle([10, 12, 14, 16], 2) == [math.nan, math.nan, 100., 100.]
    # A pure fall keeps the smoothed gain at 0: RSI sits at exactly 0 from the seed bar.
    assert wilder_rsi_oracle([16, 14, 12, 10], 2) == [math.nan, math.nan, 0., 0.]
    # Seed bar is `period`: period 3 needs four bars for the first RSI row.
    assert all(math.isnan(v) for v in wilder_rsi_oracle([10, 12, 14], 3))
    assert not math.isnan(wilder_rsi_oracle([10, 12, 14, 13], 3)[3])
    # The flat rule is the documented baseline: constant prices read as RSI = 100.
    assert wilder_rsi_oracle([12, 12, 12, 12], 2) == [math.nan, math.nan, 100., 100.]


def test_oracle_strict_sma_poisons_and_recovers():
    row = [math.nan, math.nan, 1., 2., math.nan, 4., 6.]
    assert strict_sma_oracle(row, 2) == [math.nan, math.nan, math.nan, 1.5, math.nan,
                                         math.nan, 5.0]
    # period 1 is the identity; the first complete window lands at index period-1.
    assert strict_sma_oracle(row, 1) == row
    assert strict_sma_oracle([1., 2., 3.], 3) == [math.nan, math.nan, 2.0]
    # A NaN poisons exactly `period` consecutive windows, then the answer recovers.
    poisoned = strict_sma_oracle([1., 1., math.nan, 1., 1., 1.], 3)
    assert [value if value == value else None for value in poisoned] == \
           [None, None, None, None, None, 1.0]


def test_oracle_monotone_and_flat_tables_are_bit_exact():
    raw, value_k, value_d = stoch_rsi_oracle(MONO_CLOSE, 2, 3, 2, 2)
    def cleaned(row):
        return [None if math.isnan(value) else value for value in row]
    assert cleaned(raw) == cleaned(list(MONO_RAW))
    assert cleaned(value_k) == cleaned(list(MONO_K))
    assert cleaned(value_d) == cleaned(list(MONO_D))
    # smooth_k = 1 exposes the raw row: the lower bound of a non-flat window is 0.
    assert cleaned(stoch_rsi_oracle(MONO_CLOSE, 2, 3, 1, 0)[0]) == cleaned(list(MONO_RAW))
    # smooth_d = 1 makes D answer K.
    _, same_k, same_d = stoch_rsi_oracle(MONO_CLOSE, 2, 3, 2, 1)
    assert cleaned(same_d) == cleaned(same_k)
    # Constant RSI (flat prices, pure rise, pure fall) gives an all-NaN answer.
    for closes in (FLAT_CLOSE, RISE_CLOSE, FALL_CLOSE):
        _, k_row, d_row = stoch_rsi_oracle(closes, 2, 3, 2, 2)
        assert all(math.isnan(value) for value in k_row), closes
        assert all(math.isnan(value) for value in d_row), closes


def test_oracle_flat_prefix_then_move_is_finite_after_the_prefix():
    # The documented baseline flat rule makes the moved window finite and exact at the
    # bounds: raw = [NaN x4, 0, ~2/3*100, 1/3*100, 100] (see the constant-RSI comment).
    raw, value_k, _ = stoch_rsi_oracle(FLAT_THEN_MOVE, 2, 3, 1, 1)
    assert [value if value == value else None for value in raw[:4]] == [None] * 4
    assert raw[4] == 0.0 and raw[7] == 100.0
    assert 66.0 < raw[5] < 67.0 and 33.0 < raw[6] < 34.0
    cleaned = lambda row: [None if math.isnan(value) else value for value in row]
    assert cleaned(raw) == cleaned(value_k)  # smooth_k = 1 is the identity


def test_oracle_default_warmup_and_short_history():
    columns = distinct_columns(80)
    close = columns['close']
    _, value_k, value_d = stoch_rsi_oracle(close, 14, 14, 3, 3)
    first_k = first_finite(np.asarray(value_k))
    first_d = first_finite(np.asarray(value_d))
    assert first_k == 29 and first_d == 31, 'defaults: raw@27, K@29, D@31'
    # One bar below any warmup is all NaN of the same length.
    _, short_k, short_d = stoch_rsi_oracle(close[:13], 14, 14, 3, 3)
    assert len(short_k) == 13 and all(math.isnan(v) for v in short_k)
    assert len(short_d) == 13 and all(math.isnan(v) for v in short_d)
    # Two bars cannot even seed a period-2 RSI: all NaN, no exception path.
    _, k2, d2 = stoch_rsi_oracle(ACCEPT_CLOSE[:2], 2, 3, 2, 2)
    assert all(math.isnan(v) for v in k2) and all(math.isnan(v) for v in d2)


def test_oracle_fields_are_pairwise_distinguishable():
    columns = distinct_columns(80)
    rows = {name: oracle_columns(columns[name], 5, 4, 2, 2)[0] for name in FIELDS}
    names = list(FIELDS)
    for index in range(len(names)):
        for other in range(index + 1, len(names)):
            left, right = rows[names[index]], rows[names[other]]
            assert vector_problems(left, right), f'{names[index]} == {names[other]}'
    # No consecutive equal close or volume keeps the window tests free of flat noise.
    for name in ('close', 'volume'):
        values = columns[name]
        assert np.all(values[1:] != values[:-1]), name


# ------------------------------------------------------- base-green negative controls

def test_control_flat_zero_stochastic_substitution_is_rejected():
    # The contract's named risk: reusing the Stochastic flat-window rule would emit
    # exact 0 rows instead of NaN on constant-RSI stretches.
    contract_k = np.asarray(stoch_rsi_oracle(FLAT_CLOSE, 2, 3, 2, 2)[1], dtype=np.float64)
    variant_k, _ = variant_stochastic_flat_zero(FLAT_CLOSE, 2, 3, 2, 2)
    variant_k = np.asarray(variant_k, dtype=np.float64)
    assert np.all(np.isnan(contract_k))
    assert vector_problems(variant_k, contract_k), 'a flat 0 substitution is indistinguishable'
    moved_mask = ~np.isnan(variant_k)
    assert moved_mask.any(), 'the variant must actually differ somewhere'
    assert np.all(variant_k[moved_mask] == 0.0), 'the variant must publish the forbidden 0'
    # The same substitution on the monotone-then-mixed table shifts every K row.
    mono_variant, _ = variant_stochastic_flat_zero(MONO_CLOSE, 2, 3, 2, 2)
    assert vector_problems(np.asarray(mono_variant, dtype=np.float64),
                           np.asarray(MONO_K, dtype=np.float64))


def test_control_price_window_normalization_is_rejected():
    # The contract's first named risk: normalizing over price extremes instead of the
    # RSI window cannot reproduce the acceptance numbers.
    correct_k, correct_d = oracle_columns(ACCEPT_CLOSE, 2, 3, 2, 2)
    variant = variant_price_window(ACCEPT_CLOSE, 2, 3, 2, 2)
    assert vector_problems(np.asarray(variant[0], dtype=np.float64), correct_k)
    assert vector_problems(np.asarray(variant[1], dtype=np.float64), correct_d)


def test_control_carry_sma_is_rejected():
    # Skip-NaN/carry smoothing finishes windows the contract leaves NaN: on the
    # monotone-then-mixed table it would publish K one or more bars early.
    correct_k = np.asarray(MONO_K, dtype=np.float64)
    variant = variant_carry_sma(MONO_CLOSE, 2, 3, 2, 2)[0]
    variant = np.asarray(variant, dtype=np.float64)
    assert vector_problems(variant, correct_k), 'a carry/skip-NaN SMA is indistinguishable'
    assert first_finite(variant) < first_finite(correct_k)


def test_control_previous_window_and_zero_seed_are_rejected():
    correct_k, correct_d = oracle_columns(ACCEPT_CLOSE, 2, 3, 2, 2)
    previous_k, previous_d = variant_previous_window(ACCEPT_CLOSE, 2, 3, 2, 2)
    assert vector_problems(np.asarray(previous_k, dtype=np.float64), correct_k), \
        'a window that ignores the current bar is indistinguishable'
    assert vector_problems(np.asarray(previous_d, dtype=np.float64), correct_d)
    zero_k, zero_d = variant_zero_seed_rsi(ACCEPT_CLOSE, 2, 3, 2, 2)
    assert vector_problems(np.asarray(zero_k, dtype=np.float64), correct_k), \
        'a fabricated zero change before the first bar is invisible'
    assert vector_problems(np.asarray(zero_d, dtype=np.float64), correct_d)


# ------------------------------------------------------------------- base-green hazards

def test_raw_cache_key_collision_hazard_is_real():
    """The pool cache keys raw keyword arguments, so True, 1.0, np.int64(1) and 1 are
    ONE key until the indicator normalizes them; unhashable objects explode on the
    lookup itself. This control shows the public rejections below are reachable."""
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warmed = key('StochRSI', None, timeframe,
                 {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1,
                  'value': 'close'})
    cache = {warmed: 'warmed answer'}
    for alias in (1.0, np.int64(1), np.uint64(1), True):
        candidate = key('StochRSI', None, timeframe,
                        {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': alias,
                         'value': 'close'})
        assert candidate == warmed and hash(candidate) == hash(warmed)
        assert cache.get(candidate) == 'warmed answer'
    assert key('StochRSI', None, timeframe,
               {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 0,
                'value': 'close'}) != warmed, 'smooth_d=0 must be a different key'
    with pytest.raises(TypeError):
        cache[key('StochRSI', None, timeframe,
                  {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': [1],
                   'value': 'close'})] = 'never'


def test_numpy_timedelta_integer_hazard_is_real():
    # np.timedelta64 IS an np.integer subclass: an isinstance gate alone would accept
    # it and poison the cache key; only dtype.kind in ('i','u') separates it from ints.
    assert isinstance(np.timedelta64(2, 'm'), np.integer)
    assert np.timedelta64(2, 'm').dtype.kind == 'm'
    assert isinstance(np.datetime64('NaT', 'ms'), np.datetime64)
    assert not isinstance(np.datetime64('NaT', 'ms'), np.integer)
    for value in (np.int64(2), np.int16(2), np.uint64(2), np.uint8(2)):
        assert isinstance(value, np.integer) and value.dtype.kind in ('i', 'u')


def test_public_rsi_matches_the_scalar_wilder_oracle():
    """Passive reuse control (green on the base, no StochRSI needed): the contract
    defines StochRSI on top of the standard LTI Wilder RSI, so THAT input series must
    equal the scalar oracle straight from the price changes. This pins the reused
    semantics without ever using the public RSI as a K/D expected value."""
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    for field in ('close', 'volume'):
        delivered = offline_field(pool, field)
        for period in (2, 3, 5, 14):
            got = np.asarray(pool.RSI(period=period, ma_type='mma', value=field).rsi,
                             dtype=np.float64)
            expected = np.asarray(wilder_rsi_oracle(delivered, period), dtype=np.float64)
            assert np.array_equal(np.isnan(got), np.isnan(expected)), (field, period)
            finite = ~np.isnan(expected)
            np.testing.assert_allclose(got[finite], expected[finite], rtol=1e-12, atol=1e-12)


def test_public_rsi_flat_prefix_rule_is_the_baseline_100():
    """Documented base quirk, deliberately NOT re-litigated here (outside TASK-049):
    a flat prefix seeds Wilder with zeros and reads U+D == 0 as RSI = 100. The
    StochRSI contract stays NaN on all-flat windows either way, and the public RSI
    pins which value the mixed windows inherit."""
    frame = close_frame(FLAT_THEN_MOVE)
    pool = offline_pool(frame)
    got = np.asarray(pool.RSI(period=2, ma_type='mma').rsi, dtype=np.float64)
    expected = np.asarray(wilder_rsi_oracle(FLAT_THEN_MOVE, 2), dtype=np.float64)
    assert np.array_equal(np.isnan(got), np.isnan(expected))
    np.testing.assert_allclose(got, expected, rtol=1e-12, atol=1e-12)
    assert got[2] == 100.0 and got[3] == 100.0 and got[4] == 0.0


# ------------------------------------------------------------------ public: the vectors

def test_contract_vector_via_public_api_bit_exact():
    frame = close_frame(ACCEPT_CLOSE)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
    expected_k, expected_d = oracle_columns(ACCEPT_CLOSE, 2, 3, 2, 2)
    problems = vector_problems(result.value_k, np.asarray(ACCEPT_K, dtype=np.float64))
    problems += vector_problems(result.value_d, np.asarray(ACCEPT_D, dtype=np.float64))
    problems_report('contract vector', problems)
    assert result.value_k[5] == 50.0
    assert abs(result.value_k[6] - 225.0 / 7.0) <= 1e-9   # 450/7 is not dyadic
    assert abs(result.value_d[6] - 575.0 / 14.0) <= 1e-9
    assert same_values(result.value_k, expected_k) and same_values(result.value_d, expected_d)
    assert len(result) == 7
    assert np.array_equal(time_of(result), time_of(frame))
    assert numeric_rows(result) == {K_ROW, D_ROW}
    assert_stoch_result(result, np.asarray(ACCEPT_K, dtype=np.float64),
                        np.asarray(ACCEPT_D, dtype=np.float64),
                        label='vector', length=7,
                        parameters=make_parameters(2, 3, 2, 2, 'close'), bit_exact=True)
    pd.testing.assert_frame_equal(frame, untouched)


def test_smooth_k_one_exposes_exact_raw_bounds():
    pool = offline_pool(close_frame(ACCEPT_CLOSE))
    result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=1, smooth_d=2)
    problems = vector_problems(result.value_k, np.asarray(ACCEPT_K1, dtype=np.float64))
    problems += [f'value_d: {problem}' for problem in
                 vector_problems(result.value_d, np.asarray(ACCEPT_D1, dtype=np.float64))]
    problems_report('smooth_k=1', problems)
    assert result.value_k[4] == 100.0, 'the RSI at the window upper bound must be exactly 100'
    assert result.value_k[5] == 0.0, 'the RSI at the lower bound of a non-flat window must be 0'
    assert abs(result.value_k[6] - 450.0 / 7.0) <= 1e-9


def test_smooth_d_zero_returns_only_k_everywhere():
    pool = offline_pool(close_frame(ACCEPT_CLOSE))
    off = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=0)
    on = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
    assert D_ROW not in off.data and D_ROW not in off.data_keys()
    assert numeric_rows(off) == {K_ROW}
    assert same_values(off.value_k, on.value_k), 'the K row changed when D was switched off'
    assert vector_problems(off.value_k, np.asarray(ACCEPT_K, dtype=np.float64)) == []
    metadata = off.drawing_metadata()
    assert set(metadata['series']) == {K_ROW}, metadata['series']
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert [layer['field'] for layer in lines] == [K_ROW], metadata['layers']
    assert 'value_d' not in repr(metadata['layers'])
    levels = [layer for layer in metadata['layers'] if layer['kind'] == 'level']
    assert sorted(layer['value'] for layer in levels) == [float(v) for v in LEVELS]
    assert_stoch_result(off, np.asarray(ACCEPT_K, dtype=np.float64), None,
                        label='smooth_d=0', length=7,
                        parameters=make_parameters(2, 3, 2, 0, 'close'), bit_exact=True)


def test_smooth_d_one_makes_d_answer_k():
    pool = offline_pool(close_frame(ACCEPT_CLOSE))
    result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1)
    assert same_values(result.value_d, result.value_k)


# ------------------------------------------------------- public: warmup, NaN, recovery

def test_defaults_use_period_14_14_3_3_and_warm_up_late():
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    close = offline_field(pool, 'close')
    default = pool.StochRSI()
    explicit = pool.StochRSI(period_rsi=14, period_stoch=14, smooth_k=3, smooth_d=3,
                             value='close')
    assert same_values(default.value_k, explicit.value_k)
    assert same_values(default.value_d, explicit.value_d)
    expected_k, expected_d = oracle_columns(close, 14, 14, 3, 3)
    assert_stoch_result(default, expected_k, expected_d, label='defaults', length=80,
                        parameters=make_parameters(14, 14, 3, 3, 'close'))
    problems = tolerance_problems(default.value_k, expected_k) \
        + tolerance_problems(default.value_d, expected_d)
    problems_report('defaults', problems)
    assert first_finite(default.value_k) == 29, 'the first K must be the 30th bar'
    assert first_finite(default.value_d) == 31, 'the first D must be the 32nd bar'


def test_constant_price_is_all_nan_without_zero_substitution():
    for pool in (offline_pool(close_frame(FLAT_CLOSE)),
                 offline_pool(close_frame(RISE_CLOSE)),
                 offline_pool(close_frame(FALL_CLOSE))):
        result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
        length = len(result)
        zeros = np.zeros(length, dtype=np.float64)
        assert vector_problems(result.value_k, zeros) != [], 'a flat window emitted 0, not NaN'
        expected = np.full(length, np.nan, dtype=np.float64)
        assert vector_problems(result.value_k, expected) == []
        assert vector_problems(result.value_d, expected) == []
    # The same on the default parameters with a shorter tape.
    short = offline_pool(close_frame(FLAT_CLOSE[:15])).StochRSI()
    assert len(short) == 15
    assert np.isnan(short.value_k).all() and np.isnan(short.value_d).all()


def test_monotone_stretch_holds_nan_then_the_mixed_tail_recovers():
    pool = offline_pool(close_frame(MONO_CLOSE))
    result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
    problems = vector_problems(result.value_k, np.asarray(MONO_K, dtype=np.float64))
    problems += [f'value_d: {p}' for p in
                 vector_problems(result.value_d, np.asarray(MONO_D, dtype=np.float64))]
    problems_report('monotone then mixed', problems)
    # The constant-RSI stretch (bars 0..5) stays NaN; K recovers at bar 6 with the
    # exact halves, D one bar later. The lower bound at smooth_k=1 is exactly 0.
    raw_row = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=1, smooth_d=0)
    assert vector_problems(raw_row.value_k, np.asarray(MONO_RAW, dtype=np.float64)) == []
    assert raw_row.value_k[5] == 0.0 and raw_row.value_k[8] == 100.0


def test_flat_prefix_mixed_windows_are_finite_not_zero():
    """The window that mixes the flat-RSI prefix with a moving row normalizes to the
    exact bounds (0 and 100), and no window on a non-flat table is a 0 substitution."""
    pool = offline_pool(close_frame(FLAT_THEN_MOVE))
    result = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=1, smooth_d=1)
    expected_k, _ = oracle_columns(FLAT_THEN_MOVE, 2, 3, 1, 1)
    problems_report('flat prefix', tolerance_problems(result.value_k, expected_k))
    assert np.array_equal(np.isnan(result.value_k), [True] * 4 + [False] * 4)
    # The lower bound cancels to an exact 0 in every legitimate operation order; the
    # upper anchor is asserted at tolerance (100*num/den can land one ulp high).
    assert result.value_k[4] == 0.0
    assert abs(result.value_k[7] - 100.0) <= ATOL
    assert same_values(result.value_d, result.value_k)


PERIOD_MATRIX = [
    pytest.param(2, 3, 2, 2, id='contract-shape'),
    pytest.param(3, 2, 1, 1, id='uneven'),
    pytest.param(1, 3, 2, 3, id='rsi-1-d3'),
    pytest.param(2, 1, 1, 1, id='stoch-1-window-is-one-row'),
    pytest.param(5, 4, 3, 2, id='mid'),
    pytest.param(14, 14, 3, 3, id='defaults'),
    pytest.param(60, 60, 3, 3, id='rsi-and-stoch-equal-history'),
    pytest.param(2, 60, 1, 1, id='stoch-equals-history-minus-21'),
    pytest.param(7, 2, 1, 0, id='d-off-mid'),
    pytest.param(79, 2, 1, 1, id='rsi-nearly-history'),
]


@pytest.mark.parametrize('period_rsi, period_stoch, smooth_k, smooth_d', PERIOD_MATRIX)
def test_period_matrix_on_the_ordinary_tape(period_rsi, period_stoch, smooth_k, smooth_d):
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    close = offline_field(pool, 'close')
    result = pool.StochRSI(period_rsi=period_rsi, period_stoch=period_stoch,
                           smooth_k=smooth_k, smooth_d=smooth_d)
    expected_k, expected_d = oracle_columns(close, period_rsi, period_stoch, smooth_k, smooth_d)
    assert_stoch_result(result, expected_k, expected_d,
                        label=f'({period_rsi},{period_stoch},{smooth_k},{smooth_d})',
                        length=80,
                        parameters=make_parameters(period_rsi, period_stoch, smooth_k,
                                                   smooth_d, 'close'))
    problems = tolerance_problems(result.value_k, expected_k)
    if expected_d is not None:
        problems += tolerance_problems(result.value_d, expected_d)
    problems_report(f'({period_rsi},{period_stoch},{smooth_k},{smooth_d})', problems)
    assert first_finite(result.value_k) == first_finite(expected_k)
    if period_stoch == 1:
        assert np.isnan(result.value_k).all(), 'a one-row window always has max == min'


def test_short_history_is_all_nan_of_its_own_length_without_exceptions():
    """The reused RSI raises LTIExceptionTooLittleData below its own warmup on the
    base; StochRSI must guard that and answer all-NaN rows of the OHLCV length."""
    for count in (2, 3, 13):
        pool = offline_pool(distinct_frame(count))
        result = pool.StochRSI()
        assert len(result) == count and numeric_rows(result) == {K_ROW, D_ROW}
        assert result.value_k.shape == (count,) and result.value_k.dtype == np.float64
        assert np.isnan(result.value_k).all() and np.isnan(result.value_d).all()
        assert np.array_equal(time_of(result), time_of(pool.OHLCV()))
    # period_rsi alone cannot be seeded (RSI needs period_rsi+1 bars) - still all NaN.
    tight = offline_pool(distinct_frame(4)).StochRSI(period_rsi=4, period_stoch=2,
                                                     smooth_k=1, smooth_d=1)
    assert len(tight) == 4 and np.isnan(tight.value_k).all()
    # Exactly the warmup length: a single finite K row.
    edge = offline_pool(close_frame(ACCEPT_CLOSE[:5])).StochRSI(period_rsi=2, period_stoch=3,
                                                                smooth_k=1, smooth_d=0)
    assert vector_problems(edge.value_k, np.array([math.nan] * 4 + [100.0], dtype=np.float64)) == []


@pytest.mark.parametrize('factor', [8.0, 3.0], ids=['x8', 'x3'])
def test_rows_are_scale_free_of_the_price_magnitudes(factor):
    """StochRSI is a ratio of RSI rows: multiplying every field by a constant must not
    move the answer beyond rounding. Bit-exactness is NOT claimed because LTI's own
    seed summation order can drift by ulps with the magnitude."""
    frame = distinct_frame(80)
    small = offline_pool(frame).StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
    large = offline_pool(distinct_frame(80, factor=factor)).StochRSI(
        period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
    assert tolerance_problems(large.value_k, small.value_k) == []
    assert tolerance_problems(large.value_d, small.value_d) == []
    # control: a difference-shaped row would scale with the price
    assert vector_problems(large.value_k, small.value_k * factor) != []


# ------------------------------------------------------------------- public: value field

@pytest.mark.parametrize('field', FIELDS)
def test_every_value_field_drives_the_rsi_source(field):
    frame = distinct_frame(80)
    pool = offline_pool(frame)
    delivered = offline_field(pool, field)
    result = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2, value=field)
    expected_k, expected_d = oracle_columns(delivered, 5, 4, 2, 2)
    assert_stoch_result(result, expected_k, expected_d, label=f'value={field}', length=80,
                        parameters=make_parameters(5, 4, 2, 2, field))
    problems = tolerance_problems(result.value_k, expected_k) \
        + tolerance_problems(result.value_d, expected_d)
    problems_report(f'value={field}', problems)


def test_volume_source_is_not_the_close_source():
    pool = offline_pool(distinct_frame(80))
    close = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2, value='close')
    volume = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2, value='volume')
    assert vector_problems(volume.value_k, close.value_k), \
        'a hard-coded close column is indistinguishable from volume'
    expected_k, _ = oracle_columns(offline_field(pool, 'volume'), 5, 4, 2, 2)
    assert tolerance_problems(volume.value_k, expected_k) == []


# --------------------------------------------------------------------- public: slices

def test_slices_keep_the_full_prehistory():
    frame = distinct_frame(120)
    pool = offline_pool(frame)
    axis = time_of(frame)
    full = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
    for start in (6, 30, 57, 119):
        sliced = pool.StochRSI(axis[start], period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
        problems = vector_problems(sliced.value_k, full.value_k[start:]) \
            + vector_problems(sliced.value_d, full.value_d[start:])
        if not np.array_equal(time_of(sliced), axis[start:]):
            problems = list(problems) + ['the slice axis is not the requested range']
        if len(sliced) != 120 - start:
            problems = list(problems) + [f'slice length={len(sliced)} expected {120 - start}']
        problems_report(f'slice at {start}', problems)
        if first_finite(full.value_k) is not None and start >= first_finite(full.value_k):
            assert math.isfinite(sliced.value_k[0]), 'the warmup was reset at the slice boundary'
    inner = pool.StochRSI(axis[30], axis[57], period_rsi=5, period_stoch=4,
                          smooth_k=2, smooth_d=2)
    assert len(inner) == 28
    assert vector_problems(inner.value_k, full.value_k[30:58]) == []
    assert vector_problems(inner.value_d, full.value_d[30:58]) == []
    # A D-off slice keeps the same K tail and still has no value_d row.
    off = pool.StochRSI(axis[57], period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=0)
    assert D_ROW not in off.data
    assert vector_problems(off.value_k, full.value_k[57:]) == []


# ------------------------------------------------------------ public: parameters, cache

def test_parameters_report_the_effective_values():
    pool = offline_pool(distinct_frame(30))
    result = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=1, smooth_d=0, value='volume')
    parameters = dict(result.parameters or {})
    assert parameters == {'period_rsi': 3, 'period_stoch': 2, 'smooth_k': 1,
                          'smooth_d': 0, 'value': 'volume'}, parameters
    for name in ('period_rsi', 'period_stoch', 'smooth_k', 'smooth_d'):
        assert type(parameters[name]) is int, (name, parameters[name])
    assert type(parameters['value']) is str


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
    pytest.param(-2, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param(np.timedelta64(2, 'm'), id='timedelta64-is-not-an-integer'),
    pytest.param(np.timedelta64(2, 'D'), id='timedelta64-days'),
    pytest.param(np.datetime64('NaT', 'ms'), id='nat'),
    pytest.param([2], id='unhashable-list'),
    pytest.param({'period_rsi': 2}, id='unhashable-dict'),
    pytest.param({2}, id='unhashable-set'),
    pytest.param(np.array([2]), id='unhashable-array'),
    pytest.param(np.array(2), id='zero-dimensional-array'),
]

# smooth_d may be 0, so the zero aliases are valid here; bool is a type error even at 0.
INVALID_SMOOTH_D = [alias for alias in INVALID_PERIODS
                    if alias.id not in ('zero', 'numpy-zero', 'numpy-unsigned-zero')] + [
    pytest.param(-1, id='minus-one-is-below-zero'),
]

INVALID_VALUES = [
    pytest.param('Close', id='wrong-case'),
    pytest.param('price', id='unknown-field'),
    pytest.param('', id='empty-string'),
    pytest.param('close ', id='trailing-space'),
    pytest.param(b'close', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='integer'),
    pytest.param(True, id='bool'),
    pytest.param(np.array('close'), id='numpy-string-scalar-ndarray'),
    pytest.param(['close'], id='unhashable-list'),
    pytest.param({'close'}, id='unhashable-set'),
    pytest.param(np.array(['close']), id='unhashable-array'),
]

PERIOD_NAMES = ('period_rsi', 'period_stoch', 'smooth_k')


def _warmed_pool():
    """One pool warmed with three distinct entries; every invalid alias of a warmed
    value must be rejected even though a cache hit would otherwise answer."""
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    warm = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1, value='close')
    d_off = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=0, value='close')
    other = pool.StochRSI(period_rsi=3, period_stoch=3, smooth_k=2, smooth_d=1, value='volume')
    saved = {}
    for name, row in (('warm', warm), ('d_off', d_off), ('other', other)):
        saved[name] = {key: getattr(row, key).copy() for key in numeric_rows(row)}
    return pool, saved


def _valid_call(pool):
    return pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1, value='close')


def _assert_cache_intact(pool, saved):
    after = _valid_call(pool)
    for name, rows in saved.items():
        result = after if name == 'warm' else {
            'd_off': pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=0),
            'other': pool.StochRSI(period_rsi=3, period_stoch=3, smooth_k=2, smooth_d=1,
                                   value='volume'),
        }[name]
        for key, values in rows.items():
            assert same_values(getattr(result, key), values), f'{name}.{key} damaged'


@pytest.mark.parametrize('name', PERIOD_NAMES)
@pytest.mark.parametrize('value', INVALID_PERIODS)
def test_invalid_positive_periods_are_bad_parameter_value_with_warm_cache(name, value):
    pool, saved = _warmed_pool()
    arguments = {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1}
    arguments[name] = value
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StochRSI(**arguments)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_intact(pool, saved)


@pytest.mark.parametrize('value', INVALID_SMOOTH_D)
def test_invalid_smooth_d_is_bad_parameter_value_with_warm_cache(value):
    pool, saved = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_intact(pool, saved)


@pytest.mark.parametrize('value', INVALID_VALUES)
def test_invalid_value_is_bad_parameter_value_with_warm_cache(value):
    pool, saved = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1, value=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_intact(pool, saved)


@pytest.mark.parametrize('name', PERIOD_NAMES + ('smooth_d',))
def test_invalid_alias_never_returns_a_cached_answer(monkeypatch, name):
    pool, saved = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid alias reached the indicator cache')

    arguments = {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1,
                 'value': 'close'}
    arguments[name] = True
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(**arguments)
        arguments[name] = 1.0
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(**arguments)
    _assert_cache_intact(pool, saved)


def test_invalid_value_never_returns_a_cached_answer(monkeypatch):
    pool, saved = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an invalid field name reached the indicator cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for alias in ('Close', 'price', None, True, b'close'):
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1,
                              value=alias)
    _assert_cache_intact(pool, saved)


@pytest.mark.parametrize('name', PERIOD_NAMES + ('smooth_d',))
def test_unhashable_int_subclass_is_rejected_before_the_cache(monkeypatch, name):
    class Param(int):
        __hash__ = None

    pool, saved = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError(f'an unhashable {name} reached the indicator cache')

    arguments = {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1}
    arguments[name] = Param(2)
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(**arguments)
    _assert_cache_intact(pool, saved)


def test_unhashable_str_subclass_value_is_rejected_before_the_cache(monkeypatch):
    class Field(str):
        __hash__ = None

    pool, saved = _warmed_pool()

    def unexpected_cache_lookup(*args, **kwargs):
        raise AssertionError('an unsupported unhashable parameter reached the cache')

    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=1,
                          value=Field('close'))
    _assert_cache_intact(pool, saved)


@pytest.mark.parametrize('warmed', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('name', PERIOD_NAMES + ('smooth_d',))
@pytest.mark.parametrize('unit', ('ns', 'D'))
def test_numpy_durations_are_rejected_before_the_cache(monkeypatch, warmed, name, unit):
    pool, _ = _warmed_pool() if warmed else (offline_pool(distinct_frame(30)), None)
    lookups = []
    original = pool.get_indicator_out_cached

    def observed(*args, **kwargs):
        lookups.append(args[0])
        return original(*args, **kwargs)

    arguments = {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1}
    arguments[name] = np.timedelta64(max(arguments[name], 1), unit)
    with monkeypatch.context() as patch:
        patch.setattr(pool, 'get_indicator_out_cached', observed)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(**arguments)
    assert lookups == [], 'a duration reached the indicator result cache'


@pytest.mark.parametrize('alias', [
    pytest.param(lambda value: np.int64(value), id='int64'),
    pytest.param(lambda value: np.int16(value), id='int16'),
    pytest.param(lambda value: np.uint64(value), id='uint64'),
    pytest.param(lambda value: np.uint8(value), id='uint8'),
])
def test_numpy_integer_aliases_answer_like_plain_ints(alias):
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    close = offline_field(pool, 'close')
    reference = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=1)
    expected_k, expected_d = oracle_columns(close, 3, 2, 2, 1)
    assert tolerance_problems(reference.value_k, expected_k) == []
    result = pool.StochRSI(period_rsi=alias(3), period_stoch=alias(2), smooth_k=alias(2),
                           smooth_d=alias(1))
    assert same_values(result.value_k, reference.value_k)
    assert same_values(result.value_d, reference.value_d)
    parameters = dict(result.parameters or {})
    assert parameters == {'period_rsi': 3, 'period_stoch': 2, 'smooth_k': 2,
                          'smooth_d': 1, 'value': 'close'}
    for name in PERIOD_NAMES + ('smooth_d',):
        assert type(parameters[name]) is int, name
    # plain ints still answer identically after the numpy-key calls
    again = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=1)
    assert same_values(again.value_k, reference.value_k)


HUGE_PERIODS = [
    pytest.param(2 ** 64, id='beyond-uint64'),
    pytest.param(2 ** 64 + 7, id='far-beyond-uint64'),
    pytest.param(np.uint64(2 ** 64 - 1), id='uint64-max'),
    pytest.param(np.int64(2 ** 63 - 1), id='int64-max'),
]


@pytest.mark.parametrize('name', PERIOD_NAMES)
@pytest.mark.parametrize('huge', HUGE_PERIODS)
def test_huge_positive_periods_are_all_nan_with_exact_metadata(name, huge):
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = _valid_call(pool)
    arguments = {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 1}
    arguments[name] = huge
    result = pool.StochRSI(**arguments)
    assert numeric_rows(result) == {K_ROW, D_ROW}
    assert result.value_k.shape == (12,) and result.value_k.dtype == np.dtype('float64')
    assert np.isnan(result.value_k).all() and np.isnan(result.value_d).all(), \
        'no history of this length may warm such a period'
    assert np.array_equal(time_of(result), time_of(frame))
    parameters = dict(result.parameters or {})
    assert parameters[name] == int(huge), (huge, parameters)
    assert type(parameters[name]) is int, parameters
    after = _valid_call(pool)
    assert same_values(after.value_k, warm.value_k), 'a huge period damaged the warm entry'


def test_huge_smooth_d_keeps_k_and_blanks_d():
    frame = distinct_frame(40)
    pool = offline_pool(frame)
    base = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=3)
    huge = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=10 ** 30)
    assert same_values(huge.value_k, base.value_k), 'K must not depend on smooth_d'
    assert np.isnan(huge.value_d).all() and huge.value_d.dtype == np.dtype('float64')
    parameters = dict(huge.parameters or {})
    assert parameters['smooth_d'] == 10 ** 30 and type(parameters['smooth_d']) is int


# -------------------------------------------------- one pool, both D off/on orders

def _d_order_rows(pool, order):
    """Request (D on, D off) in the given order from the same pool; K must not move."""
    calls = [('on', {'smooth_d': 2}), ('off', {'smooth_d': 0})]
    if order == 'off_first':
        calls = calls[::-1]
    results = {}
    for name, extra in calls:
        kwargs = {'period_rsi': 3, 'period_stoch': 2, 'smooth_k': 2}
        kwargs.update(extra)
        results[name] = pool.StochRSI(**kwargs)
    return results['on'], results['off']


def test_d_off_and_on_agree_on_k_in_both_orders_of_one_pool():
    frame = distinct_frame(40)
    first = offline_pool(frame)
    on_x, off_x = _d_order_rows(first, 'on_first')
    second = offline_pool(distinct_frame(40))
    on_y, off_y = _d_order_rows(second, 'off_first')
    # K is independent of smooth_d in every request order, warm or cold.
    assert same_values(on_x.value_k, off_x.value_k)
    assert same_values(on_y.value_k, off_y.value_k)
    assert same_values(on_x.value_k, on_y.value_k)
    assert same_values(off_x.value_k, off_y.value_k)
    close = offline_field(first, 'close')
    expected_k, expected_d = oracle_columns(close, 3, 2, 2, 2)
    assert tolerance_problems(on_x.value_k, expected_k) == []
    assert tolerance_problems(on_x.value_d, expected_d) == []
    # Repeating a warmed request answers bit-identically (cache hit, both shapes).
    repeat_on = first.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=2)
    repeat_off = first.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=0)
    assert same_values(repeat_on.value_k, on_x.value_k)
    assert same_values(repeat_off.value_k, off_x.value_k)
    assert numeric_rows(repeat_off) == {K_ROW} and numeric_rows(repeat_on) == {K_ROW, D_ROW}


def test_d_off_and_on_layers_differ_only_by_the_d_line():
    pool = offline_pool(distinct_frame(40))
    on = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=2)
    off = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=0)
    on_meta, off_meta = on.drawing_metadata(), off.drawing_metadata()
    assert set(on_meta['series']) == {K_ROW, D_ROW}
    assert set(off_meta['series']) == {K_ROW}
    on_lines = sorted(layer['field'] for layer in on_meta['layers'] if layer['kind'] == 'line')
    off_lines = sorted(layer['field'] for layer in off_meta['layers'] if layer['kind'] == 'line')
    assert on_lines == [D_ROW, K_ROW] and off_lines == [K_ROW]
    on_levels = sorted(l['value'] for l in on_meta['layers'] if l['kind'] == 'level')
    off_levels = sorted(l['value'] for l in off_meta['layers'] if l['kind'] == 'level')
    assert on_levels == off_levels == [float(v) for v in LEVELS]


# ------------------------------------------------------------ catalog, help, drawing

def _module():
    return importlib.import_module(MODULE)


def test_stochrsi_is_listed_and_documented():
    assert 'StochRSI' in lti.indicators_list()
    assert 'StochRSI(' in str(lti.help(2)), 'StochRSI is missing from the indicator help'


def test_module_help_states_the_signature_nan_and_smoothing():
    doc = str(_module().__doc__ or '').lower()
    assert 'stochrsi(' in doc, 'the module docstring must show the public signature'
    assert 'nan' in doc, 'the help never explains when NaN is returned'
    assert 'smooth_d' in doc, 'the conditional D line is undocumented'
    assert '100' in doc, 'the 0..100 scale/formula anchor is missing from the help'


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
    module = _module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series()
    names = [item['name'] for item in module.OUTPUT_SERIES]
    assert K_ROW in names and D_ROW in names, names

    pool = offline_pool(distinct_frame(60))
    result = pool.StochRSI()
    metadata = result.drawing_metadata()
    assert set(metadata['series']) == {K_ROW, D_ROW}, metadata['series']
    for name in (K_ROW, D_ROW):
        described = metadata['series'][name]
        assert described['scale'] not in (None, 'price', 'volume'), described
        assert described['range'] == [0, 100], described
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert sorted(layer['field'] for layer in lines) == [D_ROW, K_ROW], metadata['layers']
    levels = [layer for layer in metadata['layers'] if layer['kind'] == 'level']
    assert sorted(layer['value'] for layer in levels) == [float(v) for v in LEVELS], levels
    for layer in levels:
        assert layer['scale'] == metadata['series'][K_ROW]['scale'], layer
    panels = _resolve_panels(metadata)
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) == metadata['series'][K_ROW]['scale'], panels
    for view, label in ((result[:5], 'slice'), (result.copy(), 'copy')):
        assert set(view.drawing_metadata()['series']) == {K_ROW, D_ROW}, label
        assert vector_problems(view.value_k, result.value_k[:5] if label == 'slice'
                               else result.value_k) == [], label


# -------------------------------------------------------------------------- Agg plotting

def _panel_lines(fig, field):
    return [(index, line) for index, axis in enumerate(fig.axes)
            for line in axis.lines if line.get_label() == field]


def _level_lines(axis, value):
    return [line for line in axis.lines
            if np.asarray(line.get_ydata()).size > 0
            and np.all(np.asarray(line.get_ydata(), dtype=np.float64) == value)]


def _check_panel(fig, result, rows):
    assert matplotlib.get_backend().lower() == 'agg'
    assert len(fig.axes) == 3, 'StochRSI must add exactly one panel of its own'
    expected_x = np.asarray(date2num(result.time), dtype=np.float64)
    holders = {field: _panel_lines(fig, field) for field in rows}
    for field, entries in holders.items():
        assert [index for index, _ in entries] == [2], f'{field} drawn on the wrong axes'
        xs = as_float_axis(entries[0][1].get_xdata())
        ys = np.asarray(entries[0][1].get_ydata(), dtype=np.float64)
        np.testing.assert_allclose(xs, expected_x, rtol=0, atol=1e-9)
        assert vector_problems(ys, getattr(result, field)) == [], f'the drawn {field} differs'
    for value in LEVELS:
        assert _level_lines(fig.axes[2], value), \
            f'the declared level {value} was not drawn on the StochRSI panel'
    for index, axis in enumerate(fig.axes[:2]):
        labels = {line.get_label() for line in axis.lines}
        assert labels.isdisjoint(rows), f'StochRSI lines leaked onto axis {index}'
        for value in LEVELS:
            assert not _level_lines(axis, value), f'level {value} leaked onto axis {index}'
    assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'


def test_plot_draws_both_lines_and_levels_on_its_own_panel():
    pool = offline_pool(distinct_frame(70))
    result = pool.StochRSI()
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        _check_panel(fig, result, (K_ROW, D_ROW))
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_without_d_draws_only_the_k_line():
    pool = offline_pool(distinct_frame(70))
    result = pool.StochRSI(period_rsi=3, period_stoch=2, smooth_k=2, smooth_d=0)
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        _check_panel(fig, result, (K_ROW,))
        assert _panel_lines(fig, D_ROW) == [], 'a value_d line survived smooth_d = 0'
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


def test_plot_of_all_nan_history_still_draws_every_line():
    pool = offline_pool(distinct_frame(5))
    result = pool.StochRSI()
    assert np.all(np.isnan(result.value_k)) and np.all(np.isnan(result.value_d))
    opened = set(plt.get_fignums())
    fig = result.plot()
    try:
        _check_panel(fig, result, (K_ROW, D_ROW))
    finally:
        plt.close(fig)
    assert set(plt.get_fignums()) == opened


# --------------------------------------------------------------- float policy hygiene

def test_caller_float_policy_and_warnings_survive_the_zero_range_windows():
    """The max == min windows are StochRSI's OWN normalization hazard: an unmasked
    0/0 there leaks a RuntimeWarning (default policy) or a FloatingPointError (raise
    policy). These tables keep the reused RSI divider strictly positive, so anything
    escaping here comes from the StochRSI stage, not from the documented base RSI
    flat rule (constant-price tables are excluded for exactly that reason)."""
    tables = (ACCEPT_CLOSE, MONO_CLOSE, RISE_CLOSE, FALL_CLOSE)
    pools = [offline_pool(close_frame(table)) for table in tables]
    baseline = np.geterr()
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        first = [pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
                 for pool in pools]
    assert np.geterr() == baseline, 'StochRSI changed the caller float policy'
    strict = {'divide': 'raise', 'invalid': 'raise', 'over': 'raise', 'under': 'raise'}
    try:
        np.seterr(**strict)
        strict_runs = [pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=1, smooth_d=2)
                       for pool in pools]
        after = np.geterr()
    finally:
        np.seterr(**baseline)
    assert after == strict, 'StochRSI changed the strict caller float policy'
    for table, result in zip(tables, strict_runs):
        expected_k, expected_d = oracle_columns(table, 2, 3, 1, 2)
        assert tolerance_problems(result.value_k, expected_k) == [], table
        assert tolerance_problems(result.value_d, expected_d) == [], table
    for pool, warm in zip(pools, first):
        again = pool.StochRSI(period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=2)
        assert same_values(again.value_k, warm.value_k)
        assert same_values(again.value_d, warm.value_d)


def test_warm_call_does_not_mutate_the_source_frame():
    frame = distinct_frame(30)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)
    first = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
    second = pool.StochRSI(period_rsi=5, period_stoch=4, smooth_k=2, smooth_d=2)
    assert same_values(first.value_k, second.value_k)
    assert same_values(first.value_d, second.value_d)
    pd.testing.assert_frame_equal(frame, untouched)


# ---------------------------------------------------------------- real online local path

BARS_PER_DAY = 1440


def minute_rows(count=BARS_PER_DAY):
    fields = [distinct_fields(float(position)) for position in range(count)]
    return [(utc(START) + position * MINUTE,
             *(fields[position][name] for name in ('open', 'high', 'low', 'close', 'volume')))
            for position in range(count)]


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'stochrsi-online.sqlite'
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
    # it does not touch StochRSI and stays green on the base.
    pool, source, rows, _database = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, field in enumerate(('open', 'high', 'low', 'close', 'volume'), start=1):
        assert same_values(online_column(pool, field), row_column(rows, position)), field


ONLINE_CONFIGS = (
    {'period_rsi': 14, 'period_stoch': 14, 'smooth_k': 3, 'smooth_d': 3},
    {'period_rsi': 2, 'period_stoch': 3, 'smooth_k': 2, 'smooth_d': 2},
    {'period_rsi': 3, 'period_stoch': 2, 'smooth_k': 1, 'smooth_d': 0, 'value': 'volume'},
)


def test_online_rows_match_the_scalar_oracle(online_pool):
    pool, _, rows, _database = online_pool
    for config in ONLINE_CONFIGS:
        kwargs = dict(config)
        field = kwargs.pop('value', 'close')
        values = row_column(rows, ROW_COLUMNS[field])
        result = pool.StochRSI(SYMBOL, '1m', START, START, value=field, **kwargs)
        expected_k, expected_d = oracle_columns(values, *[kwargs[name] for name in
                                                         ('period_rsi', 'period_stoch',
                                                          'smooth_k', 'smooth_d')])
        assert np.array_equal(time_of(result), row_axis(rows))
        assert len(result) == BARS_PER_DAY
        problems = tolerance_problems(result.value_k, expected_k)
        if expected_d is not None:
            problems += tolerance_problems(result.value_d, expected_d)
        problems_report(f'online {config}', problems)
        # the same numbers must follow from the adapter rows, not only from LTI's table
        from_pool = oracle_columns(online_column(pool, field), *[kwargs[name] for name in
                                                                 ('period_rsi', 'period_stoch',
                                                                  'smooth_k', 'smooth_d')])[0]
        assert tolerance_problems(result.value_k, from_pool) == []
    default = pool.StochRSI(SYMBOL, '1m', START, START)
    assert first_finite(default.value_k) == 29


def test_online_subrange_keeps_the_prehistory(online_pool):
    pool, _, rows, _database = online_pool
    full = pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=5, period_stoch=4,
                         smooth_k=2, smooth_d=2)
    sliced = pool.StochRSI(SYMBOL, '1m', utc(START) + 720 * MINUTE,
                           utc(START) + 1439 * MINUTE, period_rsi=5, period_stoch=4,
                           smooth_k=2, smooth_d=2)
    assert vector_problems(sliced.value_k, full.value_k[720:]) == []
    assert vector_problems(sliced.value_d, full.value_d[720:]) == []
    assert np.array_equal(time_of(sliced), row_axis(rows, 720))
    assert len(sliced) == BARS_PER_DAY - 720
    assert math.isfinite(sliced.value_k[0]), 'the warmup was reset at the online slice boundary'


def test_online_repeated_invalid_and_huge_calls(online_pool):
    pool, source, _rows, _database = online_pool
    warm = pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=3, period_stoch=2,
                         smooth_k=2, smooth_d=1)
    requests_after_warm = len(source.requests)
    for alias in (True, 3.0, np.bool_(True), 0, -2, '3', None, [3],
                  np.timedelta64(3, 'm'), np.datetime64('NaT', 'ms')):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=alias, period_stoch=2,
                          smooth_k=2, smooth_d=1)
    for alias in (True, 2.0, '2', None, [2], {2}):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=3, period_stoch=alias,
                          smooth_k=2, smooth_d=1)
    for alias in (True, 1.0, '1', None, [1], -1):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=3, period_stoch=2,
                          smooth_k=2, smooth_d=alias)
    for alias in ('Close', 'bogus', None, True, 2):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=3, period_stoch=2,
                          smooth_k=2, smooth_d=1, value=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'
    huge = pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=2 ** 64,
                         period_stoch=10 ** 30, smooth_k=2, smooth_d=10 ** 30)
    assert np.isnan(huge.value_k).all() and np.isnan(huge.value_d).all()
    assert len(huge) == BARS_PER_DAY
    after = pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=3, period_stoch=2,
                          smooth_k=2, smooth_d=1)
    assert same_values(after.value_k, warm.value_k)


def test_online_reader_after_the_producer_closed_the_cache(online_pool):
    """The producer closes its SQLite handle; a separate pool reads the same file back.

    The restarted pool is built through the adapter id string, so it could ask the
    source for bars again; the request counter proves it read only what the producer
    stored, and the restarted answer is bit-identical to the produced one."""
    pool, source, _, database = online_pool
    result = pool.StochRSI(SYMBOL, '1m', START, START, period_rsi=5, period_stoch=4,
                           smooth_k=2, smooth_d=2)
    produced_k = result.value_k.copy()
    produced_d = result.value_d.copy()
    requests_before = len(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()

    restarted = lti.Indicators(SOURCE_ID, START, START, quotation_database=str(database),
                               print_log=False)
    try:
        reread = restarted.StochRSI(SYMBOL, '1m', START, START, period_rsi=5, period_stoch=4,
                                    smooth_k=2, smooth_d=2)
        assert vector_problems(reread.value_k, produced_k) == []
        assert vector_problems(reread.value_d, produced_d) == []
    finally:
        restarted.source_data.sql_bars_cache.sl3base.close()
    assert len(source.requests) == requests_before, 'the reader asked the adapter for bars again'


@pytest.mark.parametrize('change', ['append', 'update'])
@pytest.mark.parametrize('smooth_d', [0, 2])
def test_live_stoch_rsi_uses_one_snapshot(monkeypatch, lti_environment, change, smooth_d):
    """A second source read would either extend history or change the last close."""
    from support.clock import Clock

    start = np.datetime64('2025-01-01', 'ms')
    close = [10., 12., 10., 12., 14., 12., 14.]
    first_rows = [(start + i * MINUTE, v, v, v, v, 5.) for i, v in enumerate(close)]
    changed_close = close + [11.] if change == 'append' else close[:-1] + [18.]
    changed_rows = [(start + i * MINUTE, v, v, v, v, 5.)
                    for i, v in enumerate(changed_close)]
    key = (SYMBOL, '1m')

    class TickSource(LocalSource):
        def bars_online_request(self, *args):
            self.select(int(bool(self.requests)))
            return super().bars_online_request(*args)

    Clock('2025-01-01T00:07:30').install(monkeypatch)
    source = TickSource([{key: first_rows}, {key: changed_rows}], history_start=start)
    pool = lti.Indicators(source.install(monkeypatch), start, with_incomplete_bar=True,
                          quotation_database=str(lti_environment.work / 'stochrsi-live.sqlite'),
                          print_log=False)
    try:
        result = pool.StochRSI(*key, period_rsi=2, period_stoch=3, smooth_k=2, smooth_d=smooth_d)
        expected_k, expected_d = oracle_columns(close, 2, 3, 2, smooth_d)
        assert len(source.requests) == 1
        assert source.requests[0].state == 0
        np.testing.assert_array_equal(result.time, row_axis(first_rows))
        np.testing.assert_allclose(result.value_k, expected_k, rtol=1e-12, atol=ATOL, equal_nan=True)
        if smooth_d:
            np.testing.assert_allclose(result.value_d, expected_d, rtol=1e-12, atol=ATOL, equal_nan=True)
        else:
            assert D_ROW not in result.data
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()
