"""Independent TASK-046 Ultimate Oscillator (UO) checks written from the approved contract only.

Every expected number comes from a scalar oracle that shares nothing with the implementation: it
walks the bars in plain Python, takes ``lower = min(low, prev_close)`` and ``upper = max(high,
prev_close)`` with the built-in ``min``/``max``, forms ``BP = close - lower`` and ``TR = upper -
lower``, sums the observations of **each** series with ``math.fsum`` and finally combines the three
ratios as ``100 * (4*A_fast + 2*A_mid + A_slow) / 7``. The UO module, its helpers and NumPy window
sums are never used as an expected value.

Window policy, taken from the contract, not from the code: "для пропусков оконные суммы следуют
Pine math.sum соответствующего ряда". `math.sum` in Pine skips missing observations, so a window is
the last `length` KNOWN observations of that one series, and it is "not yet filled" (NaN) until
`length` known observations exist. Each of BP and TR keeps its own window: a bar whose ``high`` is
missing makes only TR missing, and the two windows of that period then differ by one observation.
The built-in TradingView UO (STD;Ultimate_Oscillator/30.0, the source the contract links) is
exactly ``math.sum(bp, length) / math.sum(tr_, length)`` over
``high_ = math.max(high, close[1])``, ``low_ = math.min(low, close[1])``, so the same policy is the
one the contract names. Because bar 0 has no previous close, its BP and TR are NaN, and with the
defaults 7/14/28 the first known value therefore lands on the 29th candle, index 28.

Prices are dyadic (multiples of 1/4 with a small exponent range), so BP, TR and every window sum
are exact in binary floating point; only the final ratio and the weighted combination are rounded.
That keeps the oracle comparison at a 1e-12 relative tolerance whatever window-summing strategy the
implementation chooses (sliding loop, NumPy cumsum, convolution or Numba), while the deliberately
exact fixtures - a ratio of 1 in all three windows, of 0, or of 1/4 - are compared bit for bit.

On the approved base ``UO.py`` does not exist, so every UO-dependent check is RED with
``LTIExceptionIndicatorNotFound`` (a missing indicator, not a bootstrap failure) while the oracle,
fixture, comparison-control and real-data-path checks stay GREEN. That split is recorded in the
task evidence. The plot checks keep a strong reference to the pool for the whole lifetime of the
result and close every figure in ``finally``.
"""
import inspect
import itertools
import math
import warnings

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue, \
    LTIExceptionIndicatorNotFound
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource

SYMBOL = 'uo/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
INPUTS = ('high', 'low', 'close')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
DEFAULTS = {'period_fast': 7, 'period_mid': 14, 'period_slow': 28}
NAMES = ('period_fast', 'period_mid', 'period_slow')
WEIGHTS = (4.0, 2.0, 1.0)

# Verbatim vectors of the approved acceptance criteria.
MANUAL_HIGH = (10., 13., 13., 14.)
MANUAL_LOW = (10., 12., 12., 12.)
MANUAL_CLOSE = (10., 13., 12., 13.)
MANUAL_PERIODS = (1, 2, 3)
MANUAL_MASK = (True, True, True, False)
MANUAL_VALUE = 1000.0 / 21.0

# A close at this fraction of the bar range keeps every bound, difference and sum exact in binary.
POSITIONS = (0.0, 0.25, 0.5, 0.75, 1.0)


# ------------------------------------------------------------------------------- the oracles

def bound_min(left, right):
    """`min` that keeps an unknown observation unknown, as Pine's `math.min` does.

    The plain Python `min(known, nan)` silently returns the KNOWN argument, so an unknown previous
    close would be replaced by the bar's own bound. That substitution is exactly what the contract
    forbids ("потеря предыдущего close на гэпе"), so the oracle refuses to make it.
    """
    if math.isnan(left) or math.isnan(right):
        return math.nan
    return min(left, right)


def bound_max(left, right):
    """`max` with the same NaN rule as `bound_min`."""
    if math.isnan(left) or math.isnan(right):
        return math.nan
    return max(left, right)


def bar_bounds(high, low, close):
    """The contract per-bar BP and TR: scalar ``min``/``max`` against the PREVIOUS close.

    Bar 0 has no previous close, so both of its observations are NaN, exactly as the contract says.
    A bar with a missing price, or with a missing previous close, gets NaN bounds and so NaN
    observations; a bar whose own ``high`` is missing still has a valid BP.
    """
    highs = [float(value) for value in high]
    lows = [float(value) for value in low]
    closes = [float(value) for value in close]
    bp = [math.nan] * len(closes)
    tr = [math.nan] * len(closes)
    for index in range(1, len(closes)):
        lower = bound_min(lows[index], closes[index - 1])
        upper = bound_max(highs[index], closes[index - 1])
        bp[index] = closes[index] - lower
        tr[index] = upper - lower
    return bp, tr


def known_window(series, index, length):
    """Pine `math.sum`: the last `length` known observations at or before `index`, or None.

    A missing observation is skipped and the window reaches one bar further back, so a gap does not
    turn the containing windows into NaN; the window stays NaN only while it cannot collect
    `length` known observations at all.
    """
    taken = []
    position = index
    while position >= 0 and len(taken) < length:
        value = series[position]
        if not math.isnan(value):
            taken.append(value)
        position -= 1
    return taken if len(taken) == length else None


def pine_ratio(bp, tr, index, length):
    """One `A(N) = math.sum(bp, N) / math.sum(tr, N)`, with the contract's zero denominator rule."""
    window_bp = known_window(bp, index, length)
    window_tr = known_window(tr, index, length)
    if window_bp is None or window_tr is None:
        return math.nan
    denominator = math.fsum(window_tr)
    return math.fsum(window_bp) / denominator if denominator != 0.0 else math.nan


def uo_oracle(high, low, close, period_fast, period_mid, period_slow):
    """Independent reference: three `A(N)` of the same BP/TR pair, combined by POSITION weight."""
    columns = [[float(value) for value in column] for column in (high, low, close)]
    if len({len(column) for column in columns}) != 1:
        raise AssertionError('the oracle needs three columns of equal length')
    for length in (period_fast, period_mid, period_slow):
        if not isinstance(length, int) or length < 1:
            raise AssertionError(f'the oracle needs positive integer periods, got {length!r}')
    high, low, close = columns
    bp, tr = bar_bounds(high, low, close)
    result = []
    for index in range(len(close)):
        ratios = [pine_ratio(bp, tr, index, length)
                  for length in (period_fast, period_mid, period_slow)]
        if any(math.isnan(ratio) for ratio in ratios):
            result.append(math.nan)
        else:
            result.append(100.0 * sum(weight * ratio
                                      for weight, ratio in zip(WEIGHTS, ratios)) / 7.0)
    return np.array(result, dtype=np.float64)


def oracle_of(columns, periods):
    """``uo_oracle`` over a ``{high, low, close}`` mapping and a ``(fast, mid, slow)`` triple."""
    fast, mid, slow = periods
    return uo_oracle(columns['high'], columns['low'], columns['close'], fast, mid, slow)


def combine(ratios):
    """The contract combination of three already computed ratios, by argument position."""
    if any(ratio is None or math.isnan(ratio) for ratio in ratios):
        return math.nan
    return 100.0 * sum(weight * ratio for weight, ratio in zip(WEIGHTS, ratios)) / 7.0


# ------------------------------------------------------------------- wrong answers (controls)

def consecutive_policy_oracle(high, low, close, periods):
    """One candidate reading of the contract, and the one it rejects: the window is the last
    `length` BARS and a missing observation poisons every window containing it. On gap-free data
    this equals the contract answer; on a gap it does not, so the policy is pinned by data."""
    fast, mid, slow = periods
    bp, tr = bar_bounds(high, low, close)
    result = []
    for index in range(len(close)):
        ratios = []
        for length in (fast, mid, slow):
            if index < length - 1:
                ratios.append(math.nan)
                continue
            window_bp = bp[index - length + 1:index + 1]
            window_tr = tr[index - length + 1:index + 1]
            if any(math.isnan(value) for value in window_bp + window_tr):
                ratios.append(math.nan)
                continue
            denominator = math.fsum(window_tr)
            ratios.append(math.fsum(window_bp) / denominator if denominator else math.nan)
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def aligned_rows_oracle(high, low, close, periods):
    """A wrong answer: one shared window that drops a bar as soon as BP **or** TR is missing.
    The contract sums each series separately, so a bar with a missing `high` still contributes its
    BP. Control only."""
    fast, mid, slow = periods
    bp, tr = bar_bounds(high, low, close)
    known = [index for index in range(len(bp))
             if not math.isnan(bp[index]) and not math.isnan(tr[index])]
    result = []
    for index in range(len(bp)):
        available = [position for position in known if position <= index]
        ratios = []
        for length in (fast, mid, slow):
            if len(available) < length:
                ratios.append(math.nan)
                continue
            window = available[-length:]
            denominator = math.fsum(tr[position] for position in window)
            ratios.append(math.fsum(bp[position] for position in window) / denominator
                          if denominator else math.nan)
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def mean_of_ratios_oracle(high, low, close, periods):
    """A wrong answer listed in the contract risks: the mean of the per-bar ratios instead of the
    ratio of the sums. Control only."""
    fast, mid, slow = periods
    bp, tr = bar_bounds(high, low, close)
    result = []
    for index in range(len(close)):
        ratios = []
        for length in (fast, mid, slow):
            window = known_window(bp, index, length)
            window_tr = known_window(tr, index, length)
            if window is None or window_tr is None:
                ratios.append(math.nan)
                continue
            ratios.append(math.fsum(b / t if t else 0.0
                                    for b, t in zip(window, window_tr)) / length)
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def permuted_weights_oracle(high, low, close, periods, order=(1.0, 2.0, 4.0)):
    """A wrong answer listed in the contract risks: the weights are attached to the window sizes
    instead of to the argument positions. Control only."""
    fast, mid, slow = periods
    bp, tr = bar_bounds(high, low, close)
    result = []
    for index in range(len(close)):
        ratios = [pine_ratio(bp, tr, index, length)
                  for length in (fast, mid, slow)]
        if any(math.isnan(ratio) for ratio in ratios):
            result.append(math.nan)
        else:
            result.append(100.0 * sum(weight * ratio
                                      for weight, ratio in zip(order, ratios)) / 7.0)
    return np.array(result, dtype=np.float64)


def padded_first_close_oracle(high, low, close, periods):
    """A wrong answer: pretend the first bar's previous close is its own close, so bar 0 gets a
    number instead of NaN. Control only."""
    fast, mid, slow = periods
    highs = [float(value) for value in high]
    lows = [float(value) for value in low]
    closes = [float(value) for value in close]
    bp = [closes[0] - min(lows[0], closes[0])]
    tr = [max(highs[0], closes[0]) - min(lows[0], closes[0])]
    for index in range(1, len(closes)):
        lower = min(lows[index], closes[index - 1])
        upper = max(highs[index], closes[index - 1])
        bp.append(closes[index] - lower)
        tr.append(upper - lower)
    result = []
    for index in range(len(closes)):
        ratios = [pine_ratio(bp, tr, index, length) for length in (fast, mid, slow)]
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def own_close_bounds_oracle(high, low, close, periods):
    """A wrong answer: `lower = min(low, close)` / `upper = max(high, close)`, i.e. the previous
    close replaced by the current one, which loses the gap the contract warns about. Control."""
    fast, mid, slow = periods
    highs = [float(value) for value in high]
    lows = [float(value) for value in low]
    closes = [float(value) for value in close]
    bp = [closes[index] - min(lows[index], closes[index]) for index in range(len(closes))]
    tr = [max(highs[index], closes[index]) - min(lows[index], closes[index])
          for index in range(len(closes))]
    result = []
    for index in range(len(closes)):
        ratios = [pine_ratio(bp, tr, index, length) for length in (fast, mid, slow)]
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def bar_range_only_oracle(high, low, close, periods):
    """A wrong answer: `TR = high - low`, ignoring the previous close in the bounds. Control."""
    fast, mid, slow = periods
    highs = [float(value) for value in high]
    lows = [float(value) for value in low]
    closes = [float(value) for value in close]
    bp = [closes[index] - min(lows[index], closes[index - 1] if index else lows[index])
          for index in range(len(closes))]
    tr = [highs[index] - lows[index] for index in range(len(closes))]
    bp[0] = math.nan
    tr[0] = math.nan
    result = []
    for index in range(len(closes)):
        ratios = [pine_ratio(bp, tr, index, length) for length in (fast, mid, slow)]
        result.append(combine(ratios))
    return np.array(result, dtype=np.float64)


def off_by_one_oracle(high, low, close, periods, delta):
    """A wrong answer: the window is `length + delta` observations long. Control only."""
    fast, mid, slow = periods
    shifted = tuple(max(1, length + delta) for length in (fast, mid, slow))
    return uo_oracle(high, low, close, *shifted)


def history_reset_oracle(expected, begin_index):
    """A wrong answer: a subrange recomputed from its own first bar, i.e. the previous history
    before the slice is forgotten and the warmup restarts. Control only."""
    reset = expected[begin_index:].copy()
    reset[:begin_index if begin_index < len(reset) else 0] = np.nan
    return reset


# --------------------------------------------------------------------- exact comparison core

def as_vector(values):
    return np.asarray([math.nan if value is None else float(value) for value in values],
                      dtype=np.float64)


def value_problems(actual, expected, rtol=1e-12, atol=1e-12):
    """dtype, shape, NaN mask and time-independent values, compared with a tight tolerance."""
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
    if both.any():
        delta = np.abs(actual[both] - expected[both])
        allowed = atol + rtol * np.abs(expected[both])
        if not np.all(delta <= allowed):
            position = int(np.flatnonzero(delta > allowed)[0])
            problems.append(f'value index={position} actual={actual[both][position]!r} '
                            f'expected={expected[both][position]!r} delta={delta[position]!r}')
    return problems


def exact_problems(actual, expected):
    """Bit-identical values, for the fixtures whose whole arithmetic is exact in binary."""
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        return ['nan_mask differs']
    finite = ~np.isnan(expected)
    if not np.array_equal(actual[finite], expected[finite]):
        position = int(np.flatnonzero(actual[finite] != expected[finite])[0])
        return [f'value index={position} actual={actual[finite][position]!r} '
                f'expected={expected[finite][position]!r} must be bit exact']
    return []


def same_values(left, right):
    """array_equal with NaN equal to NaN: a UO series always carries a warmup of NaN."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


# ------------------------------------------------------------------------------ fixture data

def utc(value):
    return np.datetime64(value, 'ms')


def frame_of(high, low, close, *, opens=None, volumes=None, start=START, step=MINUTE):
    """An offline frame from three price columns, with a valid open and a changing volume."""
    high = [float(value) for value in high]
    low = [float(value) for value in low]
    close = [float(value) for value in close]
    count = len(close)
    if opens is None:
        # The midpoint of the bar is always inside [low, high] and never moves the oscillator.
        opens = [math.nan if any(math.isnan(value) for value in (high[index], low[index]))
                 else (high[index] + low[index]) / 2.0 for index in range(count)]
    if volumes is None:
        volumes = [1.0 + (index % 7) for index in range(count)]
    return pd.DataFrame({
        'time': pd.date_range(start, periods=count, freq=pd.to_timedelta(step)),
        'open': [float(value) for value in opens], 'high': high, 'low': low,
        'close': close, 'volume': [float(value) for value in volumes]})


def wave_bars(count, *, lows=None, spans=None, positions=None):
    """Deterministic dyadic bars: a different range, close position and level on every bar."""
    lows = lows or [10.0 + 0.25 * (index % 7) for index in range(count)]
    spans = spans or [4.0 if index % 3 else 2.0 for index in range(count)]
    positions = positions or [POSITIONS[index % len(POSITIONS)] for index in range(count)]
    highs, lows_out, closes = [], [], []
    for index in range(count):
        position, base, span = positions[index], float(lows[index]), float(spans[index])
        if position not in POSITIONS:
            raise AssertionError(f'position {position!r} is not one of {POSITIONS}')
        highs.append(base + span)
        lows_out.append(base)
        closes.append(base + position * span)
    return highs, lows_out, closes


def continuous_frame(count=DEFAULTS['period_slow'] + 10):
    """Positive, never flat, no gaps: every window has a strictly positive TR sum."""
    highs, lows, closes = wave_bars(
        count, lows=[10.0 + 0.125 * (index % 9) for index in range(count)],
        spans=[4.0 if index % 2 else 2.0 for index in range(count)])
    return frame_of(highs, lows, closes)


def manual_frame(**overrides):
    frame = frame_of(MANUAL_HIGH, MANUAL_LOW, MANUAL_CLOSE,
                     opens=[10., 12., 13., 13.], volumes=[4., 0., 6., 2.])
    for column, values in overrides.items():
        frame[column] = values
    return frame


def nan_at(frame, index, fields=('open', 'high', 'low', 'close')):
    """Writes a gap the way a source delivers one; the pipeline check is done by the caller."""
    for field in fields:
        frame.loc[index, field] = np.nan
    return frame


def columns_of(frame_or_columns):
    return {field: np.asarray(frame_or_columns[field], dtype=np.float64) for field in INPUTS}


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def column_of(ohlcv, field):
    """The source table exactly as LTI hands it to an indicator."""
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def offline_ohlcv(pool):
    """The whole source table through the public OHLCV proxy of an offline pool."""
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def table_columns(ohlcv):
    """The table LTI produced, as the oracle needs it, without reinterpreting any value."""
    return {field: column_of(ohlcv, field) for field in INPUTS}


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def call(pool, periods=None, begin=None, end=None):
    """The public call, with only the requested period names passed so the defaults are used."""
    parameters = dict(DEFAULTS if periods is None else
                      dict(zip(NAMES, periods)))
    arguments = ([begin] if begin is not None else []) if end is None else [begin, end]
    return pool.UO(*arguments, **parameters)


def assert_uo(result, columns, periods, *, time_axis, label, exact=False):
    """Contract comparison of one UO series plus its axis, length and parameters."""
    expected = oracle_of(columns, periods)
    problems = exact_problems(result.uo, expected) if exact else value_problems(result.uo, expected)
    if len(result) != len(expected):
        problems.append(f'length={len(result)} expected {len(expected)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = {key: value for key, value in (result.parameters or {}).items()
                  if key in NAMES}
    if parameters != dict(zip(NAMES, periods)):
        problems.append(f'parameters={parameters} expected {dict(zip(NAMES, periods))}')
    for name in NAMES:
        if name in parameters and type(parameters[name]) is not int:
            problems.append(f'{name} type={type(parameters[name]).__name__} expected int')
    assert not problems, f'{label}: ' + '; '.join(problems)


def uo_module():
    """The module behind the public call. Absent on the approved base: that is a RED, not a skip."""
    import importlib

    name = 'live_trading_indicators.indicators_set.UO'
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        assert error.name == name, error
        pytest.fail(f'{name}.py is absent: the approved UO implementation is not in this tree')
    except LTIExceptionIndicatorNotFound as error:
        pytest.fail(f'{name} cannot be imported through the public catalog: {error}')


def panel_holding(fig, values, count):
    """The axes whose line data equals the series (NaN equal to NaN), beyond price and volume."""
    return [axis for axis in fig.axes[2:]
            for line in axis.lines
            if len(line.get_ydata()) == count and same_values(line.get_ydata(), values)]


# --------------------------------------------------------------------------- numpy error state

@pytest.fixture
def caller_error_policy():
    """Warm a pool with the permissive default policy, then install a strict one.

    A public call that hides its division by zero by moving the *global* policy, or that lets a
    masked division escape, is caught by comparing ``np.geterr()`` against the returned dict after
    the call. Only the arithmetic under test runs under the strict policy.
    """
    saved = np.geterr()
    policy = {'divide': 'raise', 'over': 'warn', 'under': 'ignore', 'invalid': 'raise'}

    def warm(frame, **config):
        pool = offline_pool(frame, **config)
        offline_ohlcv(pool)
        np.seterr(**policy)
        return pool

    try:
        yield warm, policy
    finally:
        np.seterr(**saved)


def pool_warmed_under_default_policy(frame, **config):
    """Create the pool and read its OHLCV table while NumPy is permissive."""
    pool = offline_pool(frame, **config)
    offline_ohlcv(pool)
    return pool


# ------------------------------------------------------------- oracle self-controls (base GREEN)

def test_oracle_reproduces_the_contract_manual_vector():
    """The manual acceptance example, computed by the oracle alone: BP [3, 0, 1], TR [3, 1, 2],
    the three ratios 1/2, 1/3, 2/3 and UO = 1000/21 on the fourth candle."""
    bp, tr = bar_bounds(MANUAL_HIGH, MANUAL_LOW, MANUAL_CLOSE)
    assert [bp[index] for index in (1, 2, 3)] == [3.0, 0.0, 1.0], bp
    assert [tr[index] for index in (1, 2, 3)] == [3.0, 1.0, 2.0], tr
    assert math.isnan(bp[0]) and math.isnan(tr[0]), 'bar 0 has no previous close'
    fast, mid, slow = MANUAL_PERIODS
    assert pine_ratio(bp, tr, 3, fast) == 1.0 / 2.0
    assert pine_ratio(bp, tr, 3, mid) == 1.0 / 3.0
    assert pine_ratio(bp, tr, 3, slow) == 2.0 / 3.0
    actual = uo_oracle(MANUAL_HIGH, MANUAL_LOW, MANUAL_CLOSE, fast, mid, slow)
    assert np.array_equal(np.isnan(actual), MANUAL_MASK), actual
    assert abs(actual[3] - MANUAL_VALUE) <= 1e-12 * MANUAL_VALUE, actual[3]
    # With three one-bar windows only the first candle is undefined: the very first known
    # observation already fills a window of one, and bar 1 closes at its upper bound.
    one = uo_oracle(MANUAL_HIGH, MANUAL_LOW, MANUAL_CLOSE, 1, 1, 1)
    assert np.array_equal(np.isnan(one), [True, False, False, False]), one
    assert one[1] == 100.0 and one[2] == 0.0 and one[3] == 50.0, one


def test_oracle_bounds_keep_an_unknown_previous_close_unknown():
    """`min`/`max` must not quietly drop a NaN argument: an unknown previous close makes both
    bounds unknown, so the bar has no observation at all. A substitution by the bar's own bound
    (the `np.fmin`/`np.fmax` family) would invent a number the contract does not allow."""
    assert math.isnan(bound_min(10.0, math.nan)) and math.isnan(bound_min(math.nan, 10.0))
    assert math.isnan(bound_max(10.0, math.nan)) and math.isnan(bound_max(math.nan, 10.0))
    assert bound_min(10.0, 12.0) == 10.0 and bound_max(10.0, 12.0) == 12.0
    highs, lows, closes = [12., 12., 12.], [10., 10., 10.], [11., math.nan, 11.]
    bp, tr = bar_bounds(highs, lows, closes)
    # A missing own close poisons BP only: TR is built from high, low and the PREVIOUS close.
    assert math.isnan(bp[1]) and tr[1] == 2.0, (bp, tr)
    # An unknown previous close poisons both bounds, and so both observations.
    assert math.isnan(bp[2]) and math.isnan(tr[2]), 'a missing PREVIOUS close has no observation'
    substituted = np.fmax([12., 12.], [math.nan, 11.]) - np.fmin([10., 10.], [math.nan, 11.])
    assert not np.any(np.isnan(substituted)), substituted
    assert tr[2] != substituted[1], 'the oracle must differ from the fmin/fmax substitution'


def test_oracle_bounds_use_the_previous_close():
    """`lower = min(low, prev_close)`, `upper = max(high, prev_close)`, both by construction."""
    # A gap up: the previous close is below the bar, so the lower bound and TR come from it.
    bp, tr = bar_bounds([14.0, 14.0], [12.0, 12.0], [10.0, 12.0])
    assert (bp[1], tr[1]) == (2.0, 4.0), (bp, tr)
    # A gap down: the previous close is above the bar, so the upper bound comes from it.
    bp, tr = bar_bounds([10.0, 8.0], [8.0, 6.0], [9.0, 7.0])
    assert (bp[1], tr[1]) == (1.0, 3.0), (bp, tr)


def test_oracle_first_bar_is_nan_and_warmup_counts_observations():
    """The first value of `A(N)` needs N known observations, and bar 0 is not one of them."""
    highs, lows, closes = wave_bars(40)
    for length in (1, 2, 3, 7, 28):
        bp, tr = bar_bounds(highs, lows, closes)
        ratios = [pine_ratio(bp, tr, index, length) for index in range(40)]
        first = next(index for index, value in enumerate(ratios) if not math.isnan(value))
        assert first == length, f'A({length}) first lands on index {first}, expected {length}'
        assert all(math.isnan(value) for value in ratios[:first])
    default = uo_oracle(highs, lows, closes, 7, 14, 28)
    assert np.array_equal(np.isnan(default[:30]),
                          [index < 28 for index in range(30)]), default[:31]


def test_oracle_zero_tr_sum_window_is_nan_and_recovers_at_once():
    """TR is never negative, so only a window of all-zero TR can have a zero sum, and the first
    positive observation restarts the series on the very next bar."""
    highs, lows, closes = [10.] * 4 + [12.], [10.] * 4 + [10.], [10.] * 4 + [11.]
    bp, tr = bar_bounds(highs, lows, closes)
    assert tr[1] == tr[2] == tr[3] == 0.0 and tr[4] == 2.0, tr
    assert math.isnan(pine_ratio(bp, tr, 3, 1)) and math.isnan(pine_ratio(bp, tr, 3, 3))
    assert pine_ratio(bp, tr, 4, 1) == 0.5 and pine_ratio(bp, tr, 4, 3) == 0.5


def test_oracle_recovers_by_skipping_a_missing_observation():
    """Pine `math.sum` reaches back: after a gap the window holds the last N known values, and a
    bar that is missing in one series only leaves that one series behind."""
    highs, lows, closes = wave_bars(12)
    closes[5] = math.nan  # TR of bar 5 is known (it does not use its own close), its BP is not
    bp, tr = bar_bounds(highs, lows, closes)
    assert math.isnan(bp[5]) and not math.isnan(tr[5]), (bp, tr)
    assert math.isnan(bp[6]) and math.isnan(tr[6]), 'bar 6 has no previous close'
    assert known_window(tr, 8, 3) == [tr[8], tr[7], tr[5]], 'TR must skip only its own gaps'
    assert known_window(bp, 8, 3) == [bp[8], bp[7], bp[4]], 'BP must reach past two missing bars'
    assert not math.isnan(pine_ratio(bp, tr, 8, 3))


def test_oracle_is_invariant_to_a_positive_price_scale():
    columns = columns_of(continuous_frame(26))
    base = oracle_of(columns, (3, 5, 9))
    for factor in (0.25, 2.0, 4.0):
        scaled = {key: [value * factor for value in column] for key, column in columns.items()}
        assert not value_problems(oracle_of(scaled, (3, 5, 9)), base), f'factor={factor}'


def test_oracle_combination_is_exact_on_the_chosen_anchors():
    """Fixtures whose final weighted combination is bit exact: A = 1, A = 0 and A = 1/4."""
    rising_high, rising_low, rising_close = [12., 14., 16.], [10., 12., 14.], [12., 14., 16.]
    assert uo_oracle(rising_high, rising_low, rising_close, 1, 1, 1)[2] == 100.0
    falling_high, falling_low, falling_close = [21., 19., 17.], [19., 17., 15.], [19., 17., 15.]
    assert uo_oracle(falling_high, falling_low, falling_close, 1, 1, 1)[2] == 0.0
    quarter = uo_oracle([11.], [10.], [10.25], 1, 1, 1)
    assert math.isnan(quarter[0])
    assert uo_oracle([11., 11.], [10., 10.], [10., 10.25], 1, 1, 1)[1] == 25.0


# ----------------------------------------------- comparison controls: the policy must be visible

GAP_FRAME = nan_at(frame_of(*wave_bars(14)), 6)


def test_comparison_catches_the_consecutive_bar_window_policy():
    """The policy discriminator: a mid-series gap makes the last-N-bars window NaN, while the
    contract's `math.sum` reaches back for the missing observation."""
    columns = columns_of(GAP_FRAME)
    periods = (3, 4, 5)
    contract = oracle_of(columns, periods)
    other = consecutive_policy_oracle(columns['high'], columns['low'], columns['close'], periods)
    assert np.array_equal(np.isnan(contract), np.isnan(other)) is False, \
        'the two policies are indistinguishable on this fixture'
    assert value_problems(other, contract), 'a consecutive-bar window passed as the contract answer'


def test_comparison_catches_a_shared_window_for_bp_and_tr():
    """A bar with only `high` missing keeps a valid BP, so the two sums cover different bars."""
    highs, lows, closes = wave_bars(14)
    highs[6] = math.nan
    columns = {'high': highs, 'low': lows, 'close': closes}
    periods = (3, 4, 5)
    contract = oracle_of(columns, periods)
    shared = aligned_rows_oracle(highs, lows, closes, periods)
    assert value_problems(shared, contract), \
        'dropping the bar from both sums passed as summing each series separately'


def test_comparison_catches_a_mean_of_ratios():
    columns = columns_of(continuous_frame(30))
    for periods in ((1, 2, 3), (3, 5, 9), (7, 14, 28)):
        expected = oracle_of(columns, periods)
        wrong = mean_of_ratios_oracle(columns['high'], columns['low'], columns['close'], periods)
        assert value_problems(wrong, expected), f'a mean of ratios passed at {periods}'


def test_comparison_catches_permuted_weights():
    columns = columns_of(continuous_frame(30))
    periods = (2, 4, 8)
    expected = oracle_of(columns, periods)
    for order in itertools.permutations(WEIGHTS):
        if order == WEIGHTS:
            continue
        wrong = permuted_weights_oracle(columns['high'], columns['low'], columns['close'],
                                        periods, order)
        assert value_problems(wrong, expected), f'weights {order} passed as (4, 2, 1)'


def test_comparison_catches_a_padded_first_previous_close():
    columns = columns_of(continuous_frame(20))
    expected = oracle_of(columns, (2, 3, 4))
    wrong = padded_first_close_oracle(columns['high'], columns['low'], columns['close'], (2, 3, 4))
    assert value_problems(wrong, expected), 'a padded first bar passed as a NaN first bar'


def test_comparison_catches_the_previous_close_being_replaced_by_the_current_one():
    columns = columns_of(continuous_frame(20))
    expected = oracle_of(columns, (2, 3, 4))
    wrong = own_close_bounds_oracle(columns['high'], columns['low'], columns['close'], (2, 3, 4))
    assert value_problems(wrong, expected), 'bounds from the current close passed the check'


def test_comparison_catches_high_minus_low_instead_of_the_true_bounds():
    columns = columns_of(continuous_frame(20))
    expected = oracle_of(columns, (2, 3, 4))
    wrong = bar_range_only_oracle(columns['high'], columns['low'], columns['close'], (2, 3, 4))
    assert value_problems(wrong, expected), 'TR without the previous close passed the check'


@pytest.mark.parametrize('delta', [-1, 1])
def test_comparison_catches_an_off_by_one_window(delta):
    columns = columns_of(continuous_frame(26))
    periods = (3, 6, 9)
    expected = oracle_of(columns, periods)
    wrong = off_by_one_oracle(columns['high'], columns['low'], columns['close'], periods, delta)
    assert value_problems(wrong, expected), f'a window of length+{delta} passed as the period'


def test_comparison_catches_warmup_reset_on_a_slice():
    columns = columns_of(continuous_frame(26))
    full = oracle_of(columns, (3, 5, 7))
    reset = history_reset_oracle(full, 8)
    problems = value_problems(reset, full[8:])
    assert problems and 'nan_mask' in problems[0], problems


def test_comparison_catches_dtype_and_shape_changes():
    expected = oracle_of(columns_of(continuous_frame(16)), (2, 3, 4))
    assert value_problems(expected.astype(np.float32), expected)
    assert value_problems(expected[:-1], expected)
    assert value_problems(expected.tolist(), expected)
    assert not value_problems(expected.copy(), expected)
    assert exact_problems(expected.copy(), expected) == []
    broken = expected.copy()
    broken[len(broken) // 2] += 1e-9
    assert exact_problems(broken, expected) and not value_problems(broken[:len(broken) // 2],
                                                                   expected[:len(broken) // 2])


def test_comparison_catches_a_percent_or_scaled_series():
    columns = columns_of(continuous_frame(30))
    expected = oracle_of(columns, (3, 5, 7))
    assert np.nanmax(expected) <= 100.0 and np.nanmin(expected) >= 0.0, expected
    assert value_problems(expected / 100.0, expected), 'a fraction series passed as percent'
    assert value_problems(expected - 50.0, expected), 'a centred series passed as 0..100'


@pytest.mark.parametrize('field', INPUTS)
def test_oracle_reads_every_price_column(field):
    """Each of high, low and close must move the answer; open and volume must not reach it."""
    columns = columns_of(continuous_frame(24))
    base = oracle_of(columns, (2, 3, 4))
    changed = {key: list(values) for key, values in columns.items()}
    changed[field] = [value + 0.5 for value in changed[field]]
    assert value_problems(oracle_of(changed, (2, 3, 4)), base), f'{field} does not reach the oracle'


def test_fixtures_are_valid_ohlcv():
    for frame in (continuous_frame(24), manual_frame(), wave_frame_with_distinct_columns(24)):
        opening = np.asarray(frame['open'], dtype=np.float64)
        high = np.asarray(frame['high'], dtype=np.float64)
        low = np.asarray(frame['low'], dtype=np.float64)
        close = np.asarray(frame['close'], dtype=np.float64)
        volume = np.asarray(frame['volume'], dtype=np.float64)
        assert np.all(high >= np.maximum(opening, close))
        assert np.all(low <= np.minimum(opening, close))
        assert np.all(low > 0)
        assert np.all(volume >= 0)
        assert np.isfinite(np.vstack((opening, high, low, close, volume))).all()
    for frame in (continuous_frame(24), wave_frame_with_distinct_columns(24)):
        assert np.all(np.asarray(frame['volume'], dtype=np.float64) > 0)
    assert 0.0 in np.asarray(manual_frame()['volume'], dtype=np.float64), \
        'the manual fixture must carry a zero volume bar'


def wave_frame_with_distinct_columns(count=24):
    """Every column has its own shape, so an implementation cannot reuse one in place of another."""
    index = np.arange(count, dtype=np.float64)
    lows = 20.0 + 0.25 * (index % 7)
    spans = np.where(index % 4 == 0, 8.0, np.where(index % 3 == 0, 2.0, 4.0))
    positions = np.array([POSITIONS[int(value) % len(POSITIONS)] for value in index])
    return pd.DataFrame({
        'time': pd.date_range(START, periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': lows + spans / 2.0,
        'high': lows + spans,
        'low': lows,
        'close': lows + positions * spans,
        'volume': 1.0 + (index % 13)})


def test_cache_key_collision_hazard_is_real():
    # The pool cache keys raw keyword arguments, so an equal value of another type is one key
    # until UO normalizes them, while a permuted triple is a different key. These controls show
    # that the validation and cross-order checks below are reachable.
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('UO', SYMBOL, timeframe, dict(DEFAULTS))
    cache = {warm: 'warmed 7/14/28 result'}
    for alias in (7.0, np.float64(7.0), np.int64(7), np.uint32(7)):
        candidate = key('UO', SYMBOL, timeframe,
                        {'period_fast': alias, 'period_mid': 14, 'period_slow': 28})
        assert candidate == warm and hash(candidate) == hash(warm), alias
        assert cache.get(candidate) == 'warmed 7/14/28 result', alias
    one = key('UO', SYMBOL, timeframe, {'period_fast': 1, 'period_mid': 14, 'period_slow': 28})
    one_cache = {one: 'warmed 1/14/28 result'}
    for alias in (True, np.bool_(True), 1.0, np.int64(1)):
        candidate = key('UO', SYMBOL, timeframe,
                        {'period_fast': alias, 'period_mid': 14, 'period_slow': 28})
        assert candidate == one and cache.get(candidate) is None, alias
        assert one_cache[candidate] == 'warmed 1/14/28 result', alias
    swapped = key('UO', SYMBOL, timeframe, {'period_fast': 28, 'period_mid': 14,
                                            'period_slow': 7})
    assert swapped != warm and swapped not in cache, 'a permuted triple reuses the cache'
    assert key('UO', SYMBOL, timeframe, {'period_fast': 7, 'period_mid': 14,
                                         'period_slow': 28, 'extra': 1}) not in cache
    with pytest.raises(TypeError):
        # Without validation an unhashable parameter fails on the internal cache key.
        cache[key('UO', SYMBOL, timeframe, {'period_fast': [7], 'period_mid': 14,
                                            'period_slow': 28})] = 'never'


def test_positive_control_existing_paths_and_oracles_agree():
    # Pool, offline call and the oracle harness work on the base: a UO failure is about UO.
    frame = continuous_frame(24)
    pool = offline_pool(frame)
    close = np.asarray(frame['close'], dtype=np.float64)
    sma = np.asarray(pool.SMA(period=3, value='close').sma, dtype=np.float64)
    expected = [math.nan if index < 2 else math.fsum(close[index - 2:index + 1]) / 3.0
                for index in range(len(close))]
    assert not value_problems(sma, as_vector(expected)), sma


def test_gap_pattern_reaches_the_indicator_only_without_restore():
    """Pipeline control for every gap test: an empty bar is restored by default, so the NaN rules
    can only be judged on a pool built with restore_empty_bars=False."""
    default = offline_ohlcv(offline_pool(GAP_FRAME))
    strict = offline_ohlcv(offline_pool(GAP_FRAME, restore_empty_bars=False))
    assert np.isfinite(column_of(default, 'close')[6]), 'the default pool must restore the empty bar'
    for field in ('open', 'high', 'low', 'close'):
        assert math.isnan(column_of(strict, field)[6]), f'the gap in {field} was normalized away'
        assert np.array_equal(column_of(default, field)[:6], column_of(strict, field)[:6]), field


def test_partial_gap_survives_the_pipeline():
    """The per-series window test needs a bar that is missing in TR only: a missing `high` leaves
    BP finite, and the table must deliver it that way."""
    highs, lows, closes = wave_bars(10)
    highs[4] = math.nan
    frame = frame_of(highs, lows, closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    table = table_columns(offline_ohlcv(pool))
    assert math.isnan(table['high'][4]) and np.isfinite(table['low'][4]) \
        and np.isfinite(table['close'][4]), table
    bp, tr = bar_bounds(table['high'], table['low'], table['close'])
    assert math.isnan(tr[4]) and not math.isnan(bp[4]), (bp, tr)


# ------------------------------------------------------------------ UO on an offline frame

def test_manual_contract_vector_through_the_public_call():
    frame = manual_frame()
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)

    result = call(pool, MANUAL_PERIODS)
    expected = as_vector([math.nan, math.nan, math.nan, MANUAL_VALUE])
    problems = value_problems(result.uo, expected)
    if not np.array_equal(np.isnan(result.uo), MANUAL_MASK):
        problems.append(f'nan_mask={np.isnan(result.uo).tolist()} expected {list(MANUAL_MASK)}')
    if len(result) != 4:
        problems.append(f'length={len(result)} expected 4')
    if result.uo.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.uo.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    assert not problems, f'manual: ' + '; '.join(problems)

    # The source table survives the call, and UO read exactly high, low and close.
    pd.testing.assert_frame_equal(frame, untouched)
    ohlcv = offline_ohlcv(pool)
    for field in INPUTS:
        assert np.array_equal(column_of(ohlcv, field),
                              np.asarray(frame[field], dtype=np.float64)), field


@pytest.mark.parametrize('periods', [
    pytest.param((1, 1, 1), id='all-one'),
    pytest.param((1, 2, 3), id='manual'),
    pytest.param((3, 2, 1), id='manual-reversed'),
    pytest.param((2, 2, 2), id='all-equal'),
    pytest.param((1, 1, 4), id='two-equal'),
    pytest.param((4, 1, 1), id='two-equal-last'),
    pytest.param((2, 5, 3), id='unordered'),
    pytest.param((5, 3, 2), id='unordered-mirror'),
    pytest.param((7, 14, 28), id='defaults'),
])
def test_matches_the_scalar_oracle_for_every_period_triple(periods):
    frame = continuous_frame(40)
    result = call(offline_pool(frame), periods)
    assert_uo(result, columns_of(frame), periods, time_axis=time_of(frame), label=f'{periods}')


def test_default_periods_are_seven_fourteen_twentyeight():
    frame = continuous_frame(46)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    default = pool.UO()
    explicit = call(pool, (7, 14, 28))
    assert not value_problems(default.uo, explicit.uo), 'the defaults are not 7/14/28'
    assert_uo(default, columns, (7, 14, 28), time_axis=time_of(frame), label='defaults')
    assert not value_problems(pool.UO(period_slow=28, period_fast=7, period_mid=14).uo,
                              default.uo), 'the keyword order must not change the answer'
    assert 'UO(period_fast=7' in str(lti.help(2)), 'the documented default triple is missing'


def test_first_value_lands_on_the_twenty_ninth_candle():
    """Contract: on continuous non-flat data with 7/14/28 the first value is the 29th candle."""
    frame = continuous_frame(45)
    result = call(offline_pool(frame), (7, 14, 28))
    values = np.asarray(result.uo, dtype=np.float64)
    assert np.all(np.isnan(values[:28])), values[:30]
    assert np.isfinite(values[28]), 'the 29th candle must hold the first value'
    assert np.all(np.isfinite(values[28:])), values
    assert int(np.flatnonzero(np.isfinite(values))[0]) == 28


def test_weights_follow_the_argument_position_not_the_window_size():
    """Three asymmetric windows: assigning the same three numbers to the three arguments in a
    different order must give a different series, each equal to its own oracle."""
    frame = wave_frame_with_distinct_columns(30)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    axis = time_of(frame)
    periods = (2, 4, 8)
    seen = {}
    for permutation in itertools.permutations(periods):
        result = call(pool, permutation)
        assert_uo(result, columns, permutation, time_axis=axis, label=f'{permutation}')
        seen[permutation] = result.uo.copy()
    distinct = {name: series for name, series in seen.items()}
    values = list(distinct.values())
    for first, second in itertools.combinations(range(len(values)), 2):
        assert value_problems(values[first], values[second]), \
            'two assignments of the same triple returned one series'


def test_equal_periods_give_the_plain_ratio_of_sums():
    """period_fast == period_mid == period_slow: the three weights sum to 7, so UO is exactly
    100 * A(N), which is the only way to see that the weights belong to the arguments."""
    frame = continuous_frame(30)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    bp, tr = bar_bounds(columns['high'], columns['low'], columns['close'])
    for length in (1, 2, 3, 5, 9):
        result = call(pool, (length, length, length))
        expected = np.array([
            math.nan if math.isnan(ratio := pine_ratio(bp, tr, index, length)) else 100.0 * ratio
            for index in range(len(columns['close']))], dtype=np.float64)
        assert not value_problems(result.uo, expected), f'equal periods {length}'


def test_closes_at_the_bounds_land_on_hundred_and_zero_exactly():
    """A window of bars that all close at `upper` gives A = 1 and UO = 100.0 bit for bit; all bars
    at `lower` give A = 0 and 0.0; a quarter of the true range gives 25.0."""
    rising = frame_of([12., 14., 16., 18.], [10., 12., 14., 16.], [12., 14., 16., 18.])
    pool = offline_pool(rising)
    result = call(pool, (1, 1, 1))
    assert_uo(result, columns_of(rising), (1, 1, 1), time_axis=time_of(rising),
              label='upper bound', exact=True)
    values = np.asarray(result.uo, dtype=np.float64)
    assert math.isnan(values[0]) and values[1] == 100.0 and values[3] == 100.0, values

    falling = frame_of([21., 19., 17., 15.], [19., 17., 15., 13.], [19., 17., 15., 13.])
    pool = offline_pool(falling)
    result = call(pool, (1, 2, 2))
    assert_uo(result, columns_of(falling), (1, 2, 2), time_axis=time_of(falling),
              label='lower bound', exact=True)
    values = np.asarray(result.uo, dtype=np.float64)
    assert math.isnan(values[0]) and values[2] == 0.0 and values[3] == 0.0, values

    quarter = frame_of([11., 11., 11.], [10., 10., 10.], [10., 10.25, 10.25])
    pool = offline_pool(quarter)
    result = call(pool, (1, 1, 1))
    assert_uo(result, columns_of(quarter), (1, 1, 1), time_axis=time_of(quarter),
              label='quarter bound', exact=True)
    values = np.asarray(result.uo, dtype=np.float64)
    assert values[1] == 25.0 and values[2] == 25.0, values


def test_series_stays_inside_zero_to_hundred_without_clipping():
    frame = continuous_frame(60)
    values = np.asarray(call(offline_pool(frame), (7, 14, 28)).uo, dtype=np.float64)
    finite = values[~np.isnan(values)]
    assert finite.size > 0
    assert np.all(finite >= 0.0) and np.all(finite <= 100.0), values
    assert float(np.max(finite) - np.min(finite)) > 1.0, \
        f'the fixture must exercise a wide part of the scale, got {finite}'


def test_only_the_shortest_window_can_have_a_zero_tr_sum():
    """A flat bar gives TR = 0. Windows nest and TR is never negative, so the fast window can be
    zero while the middle and slow windows are already positive: exactly one window must then
    force NaN, and the next bar must recover."""
    highs = [10., 12., 13., 12., 10., 12., 12.]
    lows = [10., 10., 11., 10., 10., 10., 10.]
    closes = [10., 11., 12., 10., 10., 11., 11.]
    frame = frame_of(highs, lows, closes)
    periods = (1, 2, 3)
    pool = offline_pool(frame)
    bp, tr = bar_bounds(highs, lows, closes)
    assert tr[4] == 0.0 and tr[3] > 0.0, tr
    assert math.isnan(pine_ratio(bp, tr, 4, 1)), 'the fixture needs a zero short window'
    assert pine_ratio(bp, tr, 4, 2) == 0.0, 'the middle window must stay defined'
    assert not math.isnan(pine_ratio(bp, tr, 4, 3)), 'the slow window must stay defined'

    result = call(pool, periods)
    assert_uo(result, columns_of(frame), periods, time_axis=time_of(frame), label='one zero window')
    values = np.asarray(result.uo, dtype=np.float64)
    assert math.isnan(values[4]), f'one zero window must make the bar NaN: {values}'
    assert np.isfinite(values[5]), f'recovery must come with the first positive short window: {values}'
    assert not value_problems(values[5:], oracle_of(columns_of(frame), periods)[5:])


def test_a_flat_history_is_nan_on_every_bar():
    frame = frame_of([10.] * 6, [10.] * 6, [10.] * 6)
    values = np.asarray(call(offline_pool(frame), (1, 2, 3)).uo, dtype=np.float64)
    assert np.all(np.isnan(values)), values


def test_a_skipped_price_bar_only_reaches_back_and_never_propagates():
    """The contract's window policy, through the public call: a gap in the prices makes a window
    reach back for a known observation instead of turning NaN, on the original time axis."""
    frame = nan_at(frame_of(*wave_bars(20)), 9)
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    table = table_columns(ohlcv)
    assert math.isnan(table['close'][9]), 'the controlled gap must survive without restore'
    periods = (2, 3, 4)
    expected = oracle_of(table, periods)
    result = call(pool, periods)
    assert_uo(result, table, periods, time_axis=ohlcv.time, label='price gap')
    values = np.asarray(result.uo, dtype=np.float64)
    warm = max(periods)
    assert np.array_equal(np.isnan(values), np.isnan(expected))
    after_gap = [index for index in range(warm, len(values)) if not math.isnan(expected[index])]
    assert after_gap, 'the window must fill again after the gap'
    assert all(not math.isnan(values[index]) for index in after_gap), values
    # No new observation enters the window while the gap is inside it, so the value is preserved
    # bar after bar (the rule the accepted StdDev states for the same window policy).
    assert values[9] == values[8] and values[10] == values[8], values[7:12]


def test_a_missing_high_moves_only_the_tr_window():
    """`math.sum` of the corresponding series: a bar with a missing `high` has a valid BP and a
    missing TR, so the two sums of one period cover different bars."""
    highs, lows, closes = wave_bars(16)
    highs[7] = math.nan
    frame = frame_of(highs, lows, closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    table = table_columns(offline_ohlcv(pool))
    bp, tr = bar_bounds(table['high'], table['low'], table['close'])
    assert math.isnan(tr[7]) and not math.isnan(bp[7]), (bp, tr)
    periods = (3, 4, 5)
    result = call(pool, periods)
    assert_uo(result, table, periods, time_axis=offline_ohlcv(pool).time, label='missing high')
    shared = aligned_rows_oracle(table['high'], table['low'], table['close'], periods)
    assert value_problems(result.uo, shared), \
        'the implementation dropped the same bar from both sums instead of each series separately'


def test_a_missing_close_moves_only_the_bp_window():
    """The mirror image: a bar with a missing `close` has a valid TR and a missing BP, so the
    numerator of every window that reaches back skips a different bar than its denominator."""
    highs, lows, closes = wave_bars(16)
    closes[6] = math.nan
    frame = frame_of(highs, lows, closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    table = table_columns(offline_ohlcv(pool))
    bp, tr = bar_bounds(table['high'], table['low'], table['close'])
    assert math.isnan(bp[6]) and not math.isnan(tr[6]), (bp, tr)
    assert math.isnan(bp[7]) and math.isnan(tr[7]), 'bar 7 has no previous close'
    periods = (3, 4, 5)
    result = call(pool, periods)
    assert_uo(result, table, periods, time_axis=offline_ohlcv(pool).time, label='missing close')
    assert not value_problems(result.uo, oracle_of(table, periods))
    assert value_problems(result.uo, aligned_rows_oracle(table['high'], table['low'],
                                                        table['close'], periods))


def test_leading_gaps_delay_the_warmup_by_the_missing_observations():
    """Warmup counts known observations, not bars: a gap before the window is filled delays the
    first value without ever producing a number computed from fewer observations."""
    highs, lows, closes = wave_bars(24)
    for index in (2, 5):
        highs[index] = lows[index] = closes[index] = math.nan
    frame = frame_of(highs, lows, closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    table = table_columns(offline_ohlcv(pool))
    assert all(math.isnan(table[field][index]) for field in INPUTS for index in (2, 5)), table
    periods = (2, 3, 4)
    expected = oracle_of(table, periods)
    result = call(pool, periods)
    assert not value_problems(result.uo, expected), result.uo
    assert np.array_equal(np.isnan(result.uo), np.isnan(expected))
    # A TR is known wherever the bar and its previous close are: bars 2, 3, 5 and 6 are not, and
    # bar 0 never is, so the slow window of four observations first closes on the fourth known bar.
    bp, tr = bar_bounds(table['high'], table['low'], table['close'])
    known = [index for index, value in enumerate(tr) if not math.isnan(value)]
    assert known[:6] == [1, 4, 7, 8, 9, 10], known[:8]
    first = int(np.flatnonzero(~np.isnan(expected))[0])
    assert first == known[max(periods) - 1] == 8, (first, known[:8])
    assert first > max(periods) - 1, 'the gaps must delay the first value past a plain warmup'


def test_short_history_is_all_nan_with_full_metadata():
    frame = continuous_frame(20)
    result = call(offline_pool(frame), (7, 14, 28))
    assert result.uo.shape == (20,), result.uo.shape
    assert result.uo.dtype == np.dtype('float64')
    assert np.isnan(result.uo).all()
    assert np.array_equal(time_of(result), time_of(frame))
    parameters = {key: value for key, value in (result.parameters or {}).items() if key in NAMES}
    assert parameters == dict(zip(NAMES, (7, 14, 28))), parameters


@pytest.mark.parametrize('count, periods, finite', [
    pytest.param(28, (7, 14, 28), 0, id='one-bar-short'),
    pytest.param(29, (7, 14, 28), 1, id='exact-slow-window'),
    pytest.param(31, (7, 14, 28), 3, id='three-full-windows'),
])
def test_the_slow_window_reaches_its_first_full_size_exactly_once(count, periods, finite):
    frame = continuous_frame(count)
    result = call(offline_pool(frame), periods)
    values = np.asarray(result.uo, dtype=np.float64)
    assert int(np.isfinite(values).sum()) == finite, values
    if finite:
        assert int(np.flatnonzero(np.isfinite(values))[0]) == periods[2], values


def test_open_and_volume_never_reach_the_series():
    frame = wave_frame_with_distinct_columns(30)
    pool = offline_pool(frame)
    periods = (3, 5, 7)
    reference = call(pool, periods).uo.copy()
    assert_uo(call(pool, periods), columns_of(frame), periods, time_axis=time_of(frame),
              label='inputs')

    moved = frame.copy(deep=True)
    moved['open'] = np.minimum(np.asarray(frame['low'], dtype=np.float64) + 0.125,
                               np.asarray(frame['close'], dtype=np.float64))
    assert not value_problems(call(offline_pool(moved), periods).uo, reference), \
        'open must not enter the bounds'

    for factor in (0.25, 2.0, 3.0, 8.0):
        scaled = frame.copy(deep=True)
        scaled['volume'] = np.asarray(frame['volume'], dtype=np.float64) * factor
        assert not value_problems(call(offline_pool(scaled), periods).uo, reference), \
            f'volume must be ignored: x{factor}'

    for field, transform in (
        ('high', lambda column: column + 0.5),
        ('low', lambda column: column - 0.25),
        ('close', lambda column: np.asarray(column, dtype=np.float64) + 1.0),
    ):
        changed = frame.copy(deep=True)
        changed[field] = transform(np.asarray(frame[field], dtype=np.float64))
        assert np.isfinite(np.asarray(changed[field], dtype=np.float64)).all()
        assert value_problems(call(offline_pool(changed), periods).uo, reference), \
            f'{field} does not reach the calculation'


def test_only_the_window_of_a_changed_bar_reacts():
    frame = continuous_frame(30)
    periods = (3, 5, 7)
    before = np.asarray(call(offline_pool(frame), periods).uo, dtype=np.float64)
    changed = frame.copy(deep=True)
    changed.loc[len(frame) - 1, ['high', 'low', 'close']] = \
        np.asarray(frame['close'], dtype=np.float64)[-1] + 4.0
    after = np.asarray(call(offline_pool(changed), periods).uo, dtype=np.float64)
    assert value_problems(before, after), 'the last bar had no effect at all'
    assert not value_problems(before[:-1], after[:-1]), 'a window leaked backwards'


# ------------------------------------------------------------- history, slicing and the cache

def test_subrange_uses_pool_history_before_its_begin():
    frame = continuous_frame(40)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    periods = (3, 5, 7)
    oracle_full = oracle_of(columns, periods)
    full = call(pool, periods)

    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = call(pool, periods, begin=begin)
    problems = value_problems(sliced.uo, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    parameters = {key: value for key, value in (sliced.parameters or {}).items() if key in NAMES}
    if parameters != dict(zip(NAMES, periods)):
        problems.append(f'slice parameters={parameters}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert np.isfinite(sliced.uo[0]), 'the warmup must come from the history before the slice'
    assert not value_problems(sliced.uo, full.uo[10:])

    later = call(pool, periods, begin=frame.time.iloc[33].to_datetime64().astype('datetime64[ms]'))
    assert not value_problems(later.uo, oracle_full[33:]), 'a later subrange differs'
    assert np.isfinite(later.uo[0])


def test_first_slice_value_equals_a_hand_window_over_the_pool_history():
    frame = continuous_frame(36)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    periods = (2, 4, 6)
    begin_index = 21
    sliced = call(pool, periods,
                  begin=frame.time.iloc[begin_index].to_datetime64().astype('datetime64[ms]'))
    bp, tr = bar_bounds(columns['high'], columns['low'], columns['close'])
    ratios = [pine_ratio(bp, tr, begin_index, length) for length in periods]
    hand = combine(ratios)
    assert abs(sliced.uo[0] - hand) <= 1e-12 * max(1.0, abs(hand)), f'{sliced.uo[0]!r} != {hand!r}'


def test_slice_and_copy_keep_the_series_and_metadata():
    frame = continuous_frame(30)
    periods = (2, 4, 6)
    result = call(offline_pool(frame), periods)
    expected = oracle_of(columns_of(frame), periods)
    for name, view, offset in (('head', result[:6], slice(None, 6)), ('tail', result[8:], slice(8, None)),
                               ('copy', result.copy(), slice(None))):
        assert not value_problems(view.uo, expected[offset]), name
        assert list(view.drawing_metadata()['series']) == ['uo'], name
    assert not value_problems(result[4:9].uo, expected[4:9])


def test_repeated_calls_with_different_periods_on_one_pool():
    frame = continuous_frame(30)
    pool = offline_pool(frame)
    axis, columns = time_of(frame), columns_of(frame)
    seen = {}
    for periods in ((1, 1, 1), (2, 3, 4), (7, 14, 28), (28, 14, 2), (2, 3, 4)):
        result = call(pool, periods)
        assert_uo(result, columns, periods, time_axis=axis, label=f'repeat {periods}')
        seen[periods] = result.uo.copy()
    for first, second in itertools.combinations(seen, 2):
        assert value_problems(seen[first], seen[second]), \
            f'{first} and {second} returned one series'
    assert not value_problems(call(pool, (2, 3, 4)).uo, seen[(2, 3, 4)])


def test_cross_order_periods_keep_their_own_cache_entry():
    frame = continuous_frame(40)
    pool = offline_pool(frame)
    slow_first = call(pool, (28, 14, 2))
    fast_first = call(pool, (2, 14, 28))
    assert value_problems(slow_first.uo, fast_first.uo), \
        'the permuted triple returned the cached answer of the first call'
    assert not value_problems(call(pool, (28, 14, 2)).uo, slow_first.uo)
    assert not value_problems(call(pool, (2, 14, 28)).uo, fast_first.uo)
    for periods, result in (((28, 14, 2), slow_first), ((2, 14, 28), fast_first)):
        assert_uo(result, columns_of(frame), periods, time_axis=time_of(frame),
                  label=f'cache {periods}')


def test_numpy_integer_periods_are_accepted_and_normalized():
    frame = continuous_frame(30)
    pool = offline_pool(frame)
    columns, axis = columns_of(frame), time_of(frame)
    reference = call(pool, (2, 3, 5)).uo
    for name, numpy_int in zip(NAMES, (np.int64(2), np.uint64(3), np.int16(5))):
        periods = dict(zip(NAMES, (2, 3, 5)))
        periods[name] = numpy_int
        result = pool.UO(**periods)
        assert_uo(result, columns, (2, 3, 5), time_axis=axis,
                  label=f'numpy {name} {type(numpy_int).__name__}')
        assert not value_problems(result.uo, reference)
    parameters = {key: value for key, value in (result.parameters or {}).items() if key in NAMES}
    assert all(type(value) is int for value in parameters.values()), parameters


@pytest.mark.parametrize('name', NAMES)
@pytest.mark.parametrize('periods, huge', [
    pytest.param((2**64, 3, 5), 0, id='python-int-beyond-uint64'),
    pytest.param((10**40, 2, 4), 0, id='python-int-huge'),
    pytest.param((2, np.uint64(2**64 - 1), 4), 1, id='numpy-uint64-max'),
    pytest.param((2, 3, 2**80), 2, id='python-int-slow'),
])
def test_huge_valid_period_does_not_overflow_and_keeps_metadata(name, periods, huge):
    frame = continuous_frame(12)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    warm = call(pool, (2, 3, 4)).uo.copy()
    requested = tuple(int(value) for value in periods)
    result = call(pool, requested)
    assert result.uo.shape == (12,), result.uo.shape
    assert result.uo.dtype == np.dtype('float64')
    assert np.isnan(result.uo).all(), 'no window of that size can be full'
    parameters = {key: value for key, value in (result.parameters or {}).items() if key in NAMES}
    assert parameters == dict(zip(NAMES, requested)), parameters
    assert type(parameters[name]) is int
    assert np.array_equal(time_of(result), time_of(frame))
    # The warm request must still answer unchanged after the huge one went through the cache.
    assert not value_problems(call(pool, (2, 3, 4)).uo, warm)
    assert not value_problems(call(pool, (2, 3, 4)).uo, oracle_of(columns, (2, 3, 4)))


INVALID_VALUES = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(7.0, id='float-equal-seven'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param(np.float64(3.0), id='numpy-float'),
    pytest.param(1e30, id='huge-float'),
    pytest.param(math.inf, id='infinity'),
    pytest.param(complex(3, 0), id='complex'),
    pytest.param('7', id='digit-string'),
    pytest.param(b'7', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='zero'),
    pytest.param(-3, id='negative'),
    pytest.param(np.int64(0), id='numpy-zero'),
    pytest.param(np.int64(-1), id='numpy-negative'),
    pytest.param(np.uint64(0), id='numpy-unsigned-zero'),
    pytest.param([7], id='unhashable-list'),
    pytest.param({'period_fast': 7}, id='unhashable-dict'),
    pytest.param({7}, id='unhashable-set'),
    pytest.param(np.array([7]), id='unhashable-array'),
    pytest.param(np.timedelta64(7, 'm'), id='numpy-timedelta'),
    pytest.param(np.timedelta64(7, 'ns'), id='numpy-timedelta-ns'),
    pytest.param(np.timedelta64('NaT', 'ns'), id='numpy-timedelta-nat'),
    pytest.param(np.datetime64('NaT', 'ms'), id='numpy-datetime-nat'),
    pytest.param(pd.Timestamp('2024-01-01'), id='pandas-timestamp'),
]


@pytest.mark.parametrize('name', NAMES)
@pytest.mark.parametrize('value', INVALID_VALUES)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(name, value):
    frame = continuous_frame(20)
    pool = offline_pool(frame)
    warm = call(pool, (2, 3, 4))
    periods = dict(zip(NAMES, (2, 3, 4)))
    periods[name] = value
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.UO(**periods)
    assert 'unhashable type' not in str(caught.value).lower(), \
        'the value reached the internal cache key instead of being validated'
    # A rejected call must not reuse, and must not damage, the warmed result.
    after = call(pool, (2, 3, 4))
    assert not value_problems(after.uo, warm.uo)
    assert not value_problems(after.uo, oracle_of(columns_of(frame), (2, 3, 4)))


def test_invalid_alias_never_returns_a_cached_answer():
    frame = continuous_frame(24)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    warm = call(pool, (2, 3, 4))
    for alias in (True, 1.0, np.bool_(True), 0, -1, '2'):
        for name in NAMES:
            periods = dict(zip(NAMES, (2, 3, 4)))
            periods[name] = alias
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.UO(**periods)
    five = call(pool, (2, 5, 4))
    assert not value_problems(five.uo, oracle_of(columns, (2, 5, 4)))
    assert value_problems(five.uo, warm.uo), 'period_mid=5 silently returned the warm cache'


def test_unhashable_period_is_rejected_before_normalization_and_cache(monkeypatch):
    class Period(int):
        __hash__ = None

    frame = continuous_frame(20)
    pool = offline_pool(frame)
    warm = call(pool, (2, 3, 4)).uo.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('unhashable period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for name in NAMES:
            periods = dict(zip(NAMES, (2, 3, 4)))
            periods[name] = Period(5)
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.UO(**periods)
    assert not value_problems(call(pool, (2, 3, 4)).uo, warm)


def test_a_timedelta_period_is_rejected_before_the_cache(monkeypatch):
    """`np.timedelta64` is a NumPy integer subclass with dtype kind 'm': it must not be
    normalized into a bar count, and it must not reach the cache key."""
    frame = continuous_frame(20)
    pool = offline_pool(frame)
    call(pool, (2, 3, 4))
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('a timedelta period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        for value in (np.timedelta64(4, 'm'), np.timedelta64('NaT', 'ns'),
                      np.datetime64('NaT', 'ms'), pd.NaT):
            for name in NAMES:
                periods = dict(zip(NAMES, (2, 3, 4)))
                periods[name] = value
                with pytest.raises(LTIExceptionBadParameterValue):
                    pool.UO(**periods)
    assert not value_problems(call(pool, (2, 3, 4)).uo, oracle_of(columns_of(frame), (2, 3, 4)))


def test_a_rejected_call_leaves_the_series_and_the_error_policy_untouched():
    frame = continuous_frame(20)
    pool = pool_warmed_under_default_policy(frame)
    warm = call(pool, (2, 3, 4)).uo.copy()
    errors = np.geterr()
    try:
        np.seterr(divide='raise', invalid='raise')
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.UO(period_slow=0)
        assert np.geterr() == {**errors, 'divide': 'raise', 'invalid': 'raise'}, \
            'a rejected call changed the caller error policy'
        assert not value_problems(call(pool, (2, 3, 4)).uo, warm)
    finally:
        np.seterr(**errors)


def test_the_public_signature_is_the_three_declared_periods():
    module = uo_module()
    parameters = inspect.signature(module.get_indicator_out).parameters
    for name, default in zip(NAMES, (7, 14, 28)):
        assert name in parameters, f'{name} is not a public parameter: {sorted(parameters)}'
        assert parameters[name].default == default, f'{name} defaults to {parameters[name].default}'
    assert not {'period', 'value'} & set(parameters), \
        f'UO declares exactly three period arguments, got {sorted(parameters)}'
    with pytest.raises(TypeError):
        offline_pool(continuous_frame(20)).UO(period=3)


# ----------------------------------------------------------------- the caller's NumPy policy

def test_numpy_error_policy_survives_a_normal_call(caller_error_policy):
    warm, policy = caller_error_policy
    frame = continuous_frame(30)
    pool = warm(frame)
    result = call(pool, (7, 14, 28))
    assert_uo(result, columns_of(frame), (7, 14, 28), time_axis=time_of(frame),
              label='caller policy raise')
    assert np.geterr() == policy, 'the public call moved the global NumPy policy'


def test_numpy_error_policy_survives_a_zero_tr_window(caller_error_policy):
    """A full window of flat bars divides BP by a zero TR sum: the division must be masked, not
    silenced globally and not raised at the caller."""
    warm, policy = caller_error_policy
    pool = warm(frame_of([10.] * 6, [10.] * 6, [10.] * 6))
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        result = call(pool, (1, 2, 3))
    assert np.isnan(np.asarray(result.uo, dtype=np.float64)).all(), result.uo
    assert np.geterr() == policy


def test_numpy_error_policy_survives_missing_observations(caller_error_policy):
    warm, policy = caller_error_policy
    pool = warm(nan_at(frame_of(*wave_bars(18)), 7), restore_empty_bars=False)
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        result = call(pool, (2, 3, 4))
    assert_uo(result, table_columns(offline_ohlcv(pool)), (2, 3, 4),
              time_axis=offline_ohlcv(pool).time, label='policy with a gap')
    assert np.geterr() == policy


def test_numpy_error_policy_survives_a_rejected_call(caller_error_policy):
    warm, policy = caller_error_policy
    pool = warm(continuous_frame(12))
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.UO(period_fast=-1)
    assert np.geterr() == policy


# ------------------------------------------------------------- declaration, metadata and plot

def test_drawing_declares_one_uo_series_derived_from_the_declaration():
    module = uo_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'uo', \
        module.OUTPUT_SERIES

    pool = offline_pool(continuous_frame(34))
    result = call(pool, (7, 14, 28))
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['uo'], metadata['series']
    described = metadata['series']['uo']
    assert described['unit'] not in (None, 'price', 'volume'), \
        f'an oscillator index is not {described["unit"]!r}'
    assert described['scale'] not in (None, 'price', 'volume'), described
    assert described['range'] == [0.0, 100.0], \
        f'the contract puts the line on a 0..100 scale, got {described["range"]}'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['uo'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'uo'}, f'UO returns exactly one row, got {sorted(numeric)}'


def test_declaration_puts_the_line_on_its_own_scale():
    pool = offline_pool(continuous_frame(34))
    metadata = call(pool, (7, 14, 28)).drawing_metadata()
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1 and lines[0]['field'] == 'uo', metadata['layers']
    scale = metadata['series']['uo']['scale']
    assert lines[0].get('scale', scale) == scale, \
        'the line must be drawn on the scale the series declares'
    assert scale not in (None, 'price', 'volume'), metadata['series']['uo']


def test_plot_draws_uo_on_its_own_panel():
    # The pool is a local strong owner for the whole lifetime of the plotted result.
    frame = continuous_frame(45)
    pool = offline_pool(frame)
    result = call(pool, (7, 14, 28))
    values = np.asarray(result.uo, dtype=np.float64)
    assert len(result) == 45 and np.isfinite(values).any(), values[:32]
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'UO must add a panel of its own'
        holders = panel_holding(fig, values, len(result))
        assert holders, 'the uo line was not drawn on an extra panel'
        assert len(holders) == 1, 'the uo line was drawn on more than one panel'
        for axis in fig.axes[:2]:
            assert not any(same_values(line.get_ydata(), values) for line in axis.lines), \
                'uo overlays the price or volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
        assert pool is not None and len(pool.OHLCV()) == len(result)
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_plot_keeps_the_top_of_the_scale_visible():
    """No clipping of valid data: a series that reaches 100 must be drawn inside the panel."""
    extreme = frame_of([12., 14., 16., 18.], [10., 12., 14., 16.], [12., 14., 16., 18.])
    pool = offline_pool(extreme)
    top = call(pool, (1, 1, 1))
    values = np.asarray(top.uo, dtype=np.float64)
    finite = values[~np.isnan(values)]
    assert float(np.max(finite)) == 100.0, f'the fixture must reach the top of the scale: {values}'
    fig = top.plot()
    try:
        panel = panel_holding(fig, values, len(top))[0]
        low, high = panel.get_ylim()
        assert low <= float(np.min(finite)) and float(np.max(finite)) <= high, \
            f'panel ylim {(low, high)} clips the series {finite}'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_plot_saves_a_non_blank_png(tmp_path):
    frame = continuous_frame(45)
    pool = offline_pool(frame)
    result = call(pool, (3, 5, 7))
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        filename = tmp_path / 'uo.png'
        fig.savefig(filename)
        assert filename.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
        assert filename.stat().st_size > 1000
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_plot_of_an_all_nan_series_still_draws(tmp_path):
    frame = continuous_frame(10)
    pool = offline_pool(frame)
    result = call(pool, (7, 14, 28))
    assert np.isnan(np.asarray(result.uo, dtype=np.float64)).all()
    fig = result.plot()
    try:
        filename = tmp_path / 'uo-all-nan.png'
        fig.savefig(filename)
        assert filename.stat().st_size > 1000
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_uo_is_listed_and_documented():
    assert 'UO' in lti.indicators_list()
    text = str(lti.help(2))
    assert 'UO(' in text, 'UO is missing from the indicator help'
    for name in NAMES:
        assert name in text, f'{name} is not documented'


# ------------------------------------------------------------- the real online local data path

BARS_PER_DAY = 1440


def exact_fields(index):
    """Five OHLCV fields with independent shapes; every close sits at an exact bar fraction."""
    index = np.asarray(index, dtype=np.float64)
    lows = 20.0 + 0.25 * (index % 7)
    spans = np.where(index % 4 == 0, 8.0, np.where(index % 3 == 0, 2.0, 4.0))
    positions = np.array([POSITIONS[int(value) % len(POSITIONS)] for value in index])
    return {
        'open': lows + spans / 2.0,
        'high': lows + spans,
        'low': lows,
        'close': lows + positions * spans,
        'volume': 1.0 + (index % 13),
    }


def minute_rows(count=BARS_PER_DAY):
    """A complete UTC day of 1m bars: LTI gets a full grid, so nothing is restored."""
    fields = exact_fields(np.arange(count, dtype=np.float64))
    return [(utc(START) + position * MINUTE,
             *(float(fields[value][position]) for value in VALUES))
            for position in range(count)]


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'uo-online.sqlite'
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


def online_table(pool, value):
    """The table LTI produced from SQLite: what UO is allowed to read."""
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def online_call(pool, periods, begin=START, end=START):
    parameters = dict(zip(NAMES, periods))
    return pool.UO(SYMBOL, '1m', begin, end, **parameters)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path (adapter -> LTI SQLite -> OHLCV reader): the columns
    # must arrive unchanged before any UO arithmetic is judged. Green on the base, without UO.
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(VALUES, start=1):
        assert same_values(online_table(pool, value), row_column(rows, position)), \
            f'stored column {value} differs from the adapter rows'


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    periods = (7, 14, 28)
    result = online_call(pool, periods)
    table = {key: online_table(pool, key) for key in INPUTS}
    problems = value_problems(result.uo, oracle_of(table, periods))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    parameters = {key: value for key, value in (result.parameters or {}).items() if key in NAMES}
    if parameters != dict(zip(NAMES, periods)):
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must also follow from the adapter rows, not only from LTI's table.
    from_rows = {'high': row_column(rows, 2), 'low': row_column(rows, 3),
                 'close': row_column(rows, 4)}
    assert not value_problems(result.uo, oracle_of(from_rows, periods))


def test_online_first_and_last_windows_are_hand_sums(online_pool):
    pool, _, rows = online_pool
    periods = (7, 14, 28)
    result = online_call(pool, periods)
    values = np.asarray(result.uo, dtype=np.float64)
    assert math.isnan(values[27]), 'the first full slow window is the first value'
    first_index = 28
    columns = {key: row_column(rows, index) for key, index in zip(INPUTS, (2, 3, 4))}
    bp, tr = bar_bounds(columns['high'], columns['low'], columns['close'])
    hand_first = combine([pine_ratio(bp, tr, first_index, length) for length in periods])
    assert abs(values[first_index] - hand_first) <= 1e-12 * max(1.0, abs(hand_first)), \
        f'{values[first_index]!r} != {hand_first!r}'
    hand_last = combine([pine_ratio(bp, tr, len(rows) - 1, length) for length in periods])
    assert abs(values[-1] - hand_last) <= 1e-12 * max(1.0, abs(hand_last))
    assert int(np.isfinite(values).sum()) == BARS_PER_DAY - 28, values[:32]


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    periods = (3, 5, 7)
    table = {key: online_table(pool, key) for key in INPUTS}
    oracle_full = oracle_of(table, periods)
    full = online_call(pool, periods)
    sliced = online_call(pool, periods, begin=utc(START) + 720 * MINUTE,
                         end=utc(START) + 1439 * MINUTE)
    problems = value_problems(sliced.uo, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert np.isfinite(sliced.uo[0]), 'warmup was reset at the slice boundary'
    assert not value_problems(sliced.uo, full.uo[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    table = {key: online_table(pool, key) for key in INPUTS}
    warm = online_call(pool, (2, 3, 4))
    assert not value_problems(warm.uo, oracle_of(table, (2, 3, 4)))
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '2', np.timedelta64(4, 'm')):
        for name in NAMES:
            periods = dict(zip(NAMES, (2, 3, 4)))
            periods[name] = alias
            with pytest.raises(LTIExceptionBadParameterValue):
                pool.UO(SYMBOL, '1m', START, START, **periods)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert not value_problems(online_call(pool, (2, 3, 4)).uo, warm.uo)
    other = online_call(pool, (4, 3, 2))
    assert not value_problems(other.uo, oracle_of(table, (4, 3, 2)))
    assert value_problems(other.uo, warm.uo), 'a permuted triple returned one cache entry'
    numpy_int = pool.UO(SYMBOL, '1m', START, START, period_fast=np.int64(2), period_mid=np.uint64(3),
                        period_slow=np.int16(4))
    assert not value_problems(numpy_int.uo, warm.uo)
    assert not value_problems(online_call(pool, (2, 3, 4)).uo, warm.uo)


def test_online_huge_period_is_all_nan_and_the_warm_answer_stays(online_pool):
    pool, _, _ = online_pool
    warm = online_call(pool, (2, 3, 4)).uo.copy()
    result = online_call(pool, (2, 3, 2 ** 80))
    assert len(result) == BARS_PER_DAY
    assert np.isnan(result.uo).all(), 'a period beyond the history has no full window'
    parameters = {key: value for key, value in (result.parameters or {}).items() if key in NAMES}
    assert parameters == {'period_fast': 2, 'period_mid': 3, 'period_slow': 2 ** 80}, parameters
    assert all(type(value) is int for value in parameters.values()), parameters
    assert not value_problems(online_call(pool, (2, 3, 4)).uo, warm)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_known_gap_ratio_keeps_representable_weighted_percentage(policy):
    magnitude = 2.0 ** 1017
    frame = frame_of([2., 2., math.nan, 4., 4.], [1., 1., 1., 2., 2.],
                     [1., 2., magnitude, 3., 3.], opens=[1., 1., 1., 2., 2.])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(over=policy, invalid=policy, divide=policy):
            caller_policy = np.geterr().copy()
            result = call(pool, (1, 1, 1))
            assert np.geterr() == caller_policy
    # All three ratios at index 2 are magnitude, so their normalized weighted
    # average is magnitude, before multiplication by 100. No large sum needed.
    # On the next bar the large previous close becomes the TR upper bound.
    expected = [math.nan, 100., 100. * magnitude, 100. / magnitude, 50.]
    np.testing.assert_array_equal(time_of(result), time_of(table))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0., equal_nan=True)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('overflow_bp', [False, True])
def test_unrepresentable_known_observation_stays_in_window_until_evicted(policy, overflow_bp):
    close_at_outlier = 1.5e308 if overflow_bp else -1.5e308
    frame = frame_of([2., 2., 1.5e308, 4., 4., 4.], [1., 1., -1.5e308, 2., 2., 2.],
                     [1., 2., close_at_outlier, 3., 3., 3.], opens=[1., 1., -1.5e308, 2., 2., 2.])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(over=policy, invalid=policy, divide=policy):
            caller_policy = np.geterr().copy()
            result = call(pool, (2, 2, 2))
            assert np.geterr() == caller_policy
    # A known TR outside float64 belongs to the two windows ending at 2 and 3.
    # When it leaves, BP/TR is 1 (negative close) or 2/1.5e308 (positive close).
    first_recovered = 100. * (2. / 1.5e308) if overflow_bp else 100.
    expected = [math.nan, math.nan, math.nan, math.nan, first_recovered, 50.]
    np.testing.assert_array_equal(time_of(result), time_of(table))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0., equal_nan=True)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_subnormal_ratios_keep_weights_before_percentage_conversion(policy):
    from fractions import Fraction

    small_pressure = 2.0 ** -51
    frame = frame_of([2., 1., 2.0 ** 1023], [0., 0., 0.],
                     [1., small_pressure, small_pressure], opens=[1., small_pressure, small_pressure])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(over=policy, invalid=policy, divide=policy, under='ignore'):
            caller_policy = np.geterr().copy()
            result = call(pool, (1, 2, 2))
            assert np.geterr() == caller_policy
    # Ratios are 2**-1074, 2*2**-1074, 2*2**-1074. Separately rounding
    # their normalized weights loses the relative contributions before x100.
    expected = float(Fraction(1000, 7) * Fraction(2) ** -1074)
    np.testing.assert_array_equal(np.isnan(result.uo), [True, True, False])
    assert result.uo[2] == expected and result.uo[2] > 0.


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_finite_maximum_percentage_keeps_the_complete_public_row(policy):
    from fractions import Fraction

    magnitude = np.finfo(np.float64).max / 100.
    frame = frame_of([2., 2., math.nan, 4., 4.], [1., 1., 1., 2., 2.],
                     [1., 2., magnitude, 3., 3.], opens=[1., 1., 1., 2., 2.])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(over=policy, invalid=policy, divide=policy, under=policy):
            caller_policy = np.geterr().copy()
            result = call(pool, (1, 1, 1))
            assert np.geterr() == caller_policy
    maximum = float(100 * Fraction.from_float(magnitude))
    assert maximum == np.finfo(np.float64).max
    expected = [math.nan, 100., maximum, 100. / magnitude, 50.]
    np.testing.assert_array_equal(time_of(result), time_of(table))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0., equal_nan=True)
    assert result.uo[2] == maximum


@pytest.mark.parametrize('policy', ['warn', 'raise'])
def test_unrepresentable_ratio_keeps_its_representable_public_percentage(policy):
    from fractions import Fraction

    small_pressure = 2.0 ** -52
    frame = frame_of([2., 1., 2.0 ** 1023], [0., 0., 0.],
                     [1., small_pressure, small_pressure], opens=[1., small_pressure, small_pressure])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(over=policy, invalid=policy, divide=policy, under=policy):
            caller_policy = np.geterr().copy()
            result = call(pool, (1, 1, 1))
            assert np.geterr() == caller_policy
    # The exact BP/TR is half the smallest float64; applying the percent factor
    # before publishing float64 gives fifty smallest float64 units, not zero.
    tiny_percentage = float(100 * Fraction(2) ** -1075)
    assert tiny_percentage == 50 * 2.0 ** -1074
    expected = [math.nan, 100. * small_pressure, tiny_percentage]
    np.testing.assert_array_equal(time_of(result), time_of(table))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0., equal_nan=True)
    assert result.uo[-1] == tiny_percentage > 0.


@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('binary64', [False, True], ids=['native', 'longdouble-is-double'])
def test_zero_pressure_window_does_not_suppress_other_weighted_windows(monkeypatch, policy, binary64):
    import importlib

    module = importlib.import_module('live_trading_indicators.indicators_set.UO')
    if binary64:
        class Binary64Numpy:
            longdouble = np.float64

            def __getattr__(self, name):
                return getattr(np, name)

        # Change only this module's extended dtype; the public API and windows stay real.
        monkeypatch.setattr(module, 'np', Binary64Numpy())

    frame = frame_of([1., 32., 32., 2.0 ** -1074], [0., 0., 0., 0.],
                     [0., 7., 0., 0.], opens=[0., 0., 0., 0.])
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    for field in INPUTS:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(all=policy):
            caller_policy = np.geterr().copy()
            result = call(pool, (1, 3, 3))
            assert np.geterr() == caller_policy
    # At the last bar A_fast=0, A_mid=A_slow=7/64, so 100*(3*7/64)/7=75/16.
    expected = [math.nan, math.nan, math.nan, 75. / 16.]
    np.testing.assert_array_equal(time_of(result), time_of(table))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0., equal_nan=True)


def pool_with_verified_prices(frame):
    """Disable restoration and verify the submitted rows at the public OHLCV boundary."""
    pool = offline_pool(frame, restore_empty_bars=False)
    table = offline_ohlcv(pool)
    np.testing.assert_array_equal(time_of(table), time_of(frame))
    for field in VALUES:
        np.testing.assert_array_equal(column_of(table, field), frame[field])
    return pool


def strict_uo_call(pool, periods, policy='raise'):
    with warnings.catch_warnings():
        warnings.simplefilter('error', RuntimeWarning)
        with np.errstate(all=policy):
            caller_policy = np.geterr()
            result = call(pool, periods)
            assert np.geterr() == caller_policy
    return result


def test_staggered_gaps_across_window_turns_and_repeated_periods():
    frame = continuous_frame(79)
    for position in (2, 11, 12, 27, 38, 50, 67):
        frame.loc[position, 'high'] = math.nan
    for position in (5, 18, 30, 43, 62):
        frame.loc[position, 'close'] = math.nan
    pool = pool_with_verified_prices(frame)
    columns = columns_of(frame)
    bp, tr = bar_bounds(*(columns[field] for field in INPUTS))
    assert math.isnan(tr[2]) and math.isfinite(bp[2])
    assert math.isnan(bp[5]) and math.isfinite(tr[5])
    assert math.isnan(bp[6]) and math.isnan(tr[6])
    values = []
    for periods in ((2, 7, 7), (7, 2, 7), (7, 7, 2)):
        result = strict_uo_call(pool, periods)
        assert_uo(result, columns, periods, time_axis=time_of(frame), label=str(periods))
        np.testing.assert_array_equal(np.flatnonzero(np.isnan(result.uo)), np.arange(9))
        values.append(result.uo)
    # A sorting or deduplication error must change a distinguishable public answer.
    for left, right in itertools.combinations(values, 2):
        assert np.any(np.abs(left[9:] - right[9:]) > 1e-6)


def test_all_zero_windows_then_recovery_on_the_same_history():
    frame = frame_of([0, 8, 8, 8, 8, 8, 0, 0, 0, 0, 8, 8, 8, 8, 8],
                     [0] * 15, [0, 4, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0])
    pool = pool_with_verified_prices(frame)
    periods = (2, 4, 3)
    result = strict_uo_call(pool, periods)
    assert_uo(result, columns_of(frame), periods, time_axis=time_of(frame), label='zero windows')
    np.testing.assert_array_equal(np.flatnonzero(np.isnan(result.uo)), [0, 1, 2, 3, 7, 8, 9])
    np.testing.assert_array_equal(result.uo[[5, 6, 14]], [0., 0., 0.])
    assert result.uo[10] == 25.


@pytest.mark.parametrize('count, periods, first_known', [
    (2, (1, 1, 1), 1),
    (4, (4, 1, 2), None),
    (5, (4, 1, 2), 4),
    (5, (2, 1 << 200, 1), None),
])
def test_first_bar_and_unreachable_warmup(count, periods, first_known):
    frame = continuous_frame(count)
    pool = pool_with_verified_prices(frame)
    result = strict_uo_call(pool, periods)
    assert_uo(result, columns_of(frame), periods, time_axis=time_of(frame), label=str(periods))
    known = [] if first_known is None else list(range(first_known, count))
    np.testing.assert_array_equal(np.flatnonzero(np.isfinite(result.uo)), known)


def independent_scale_frame(series, typical, outlier):
    """Price rows with adjustable BP and TR, and no variation in the other series."""
    count = 33
    pressure = [0.] * count
    span = [2.] * count
    if series == 'BP':
        # The missing highs admit BP independently even when it exceeds nearby TR.
        for index in range(1, count, 2):
            pressure[index] = outlier if index == 17 else typical
            span[index] = math.nan
    else:
        pressure = [1.] * count
        span = [outlier if index == 17 else typical for index in range(count)]
        # Keep low at 0 to represent even the smallest TR. Insert independent BP
        # on alternating rows with a missing high, as on the BP fixture above.
        for index in range(count):
            if index % 2:
                pressure[index] = 0.
            else:
                span[index] = math.nan
    return frame_of(span, [-value for value in pressure], [0.] * count, opens=[0.] * count)


SCALE_CASES = [
    pytest.param(2.**-400, math.nextafter(2.**-400, 0.), id='below-min'),
    pytest.param(2.**-400, 2.**-400, id='at-min'),
    pytest.param(2.**-400, math.nextafter(2.**-400, math.inf), id='above-min'),
    pytest.param(2.**400, math.nextafter(2.**400, 0.), id='below-max'),
    pytest.param(2.**400, 2.**400, id='at-max'),
    pytest.param(2.**400, math.nextafter(2.**400, math.inf), id='above-max'),
    pytest.param(1., math.nextafter(2.**24, 0.), id='below-ratio'),
    pytest.param(1., 2.**24, id='at-ratio'),
    pytest.param(1., math.nextafter(2.**24, math.inf), id='above-ratio'),
]


@pytest.mark.parametrize('series', ['BP', 'TR'])
@pytest.mark.parametrize('typical, outlier', SCALE_CASES)
def test_scale_boundaries_and_outlier_eviction(series, typical, outlier):
    frame = independent_scale_frame(series, typical, outlier)
    columns = columns_of(frame)
    bp, tr = bar_bounds(*(columns[field] for field in INPUTS))
    target, other = (bp, tr) if series == 'BP' else (tr, bp)
    assert target[17] == outlier
    assert {v for v in target if math.isfinite(v) and v != 0.} == {typical, outlier}
    assert len({v for v in other if math.isfinite(v) and v != 0.}) == 1

    periods = (3, 5, 2)
    result = strict_uo_call(pool_with_verified_prices(frame), periods)
    expected = oracle_of(columns, periods)
    assert result.uo.dtype == np.dtype('float64')
    np.testing.assert_array_equal(time_of(result), time_of(frame))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(expected))
    # A relative comparison is necessary for the nonzero pressures near 2**-400.
    np.testing.assert_allclose(result.uo, expected, rtol=1e-12, atol=0.)
    reference = oracle_of(columns_of(independent_scale_frame(series, typical, typical)), periods)
    np.testing.assert_allclose(result.uo[27:], reference[27:], rtol=1e-12, atol=0.)


@pytest.mark.parametrize('policy', ['warn', 'raise'])
@pytest.mark.parametrize('anomaly, changed, expected', [
    pytest.param('negative BP', (4., -1., -2.), (0., 12.5, 60.), id='negative-bp'),
    pytest.param('infinite TR', (math.inf, -1., 0.), (math.nan, math.nan, 50.), id='infinite-tr'),
    pytest.param('infinite BP', (math.nan, -math.inf, 0.), (math.nan, math.nan, 50.),
                 id='infinite-bp'),
    pytest.param('overflowing TR', (1.5e308, -1.5e308, 0.), (math.nan, math.nan, 50.),
                 id='overflowed-tr'),
])
def test_late_anomaly_preserves_prefix_and_recovers_after_eviction(policy, anomaly, changed,
                                                                   expected):
    frame = frame_of([1.] * 12, [-1.] * 12, [0.] * 12, opens=[0.] * 12)
    # A different prefix checks that the result covers the whole original history.
    frame.loc[2, 'high'] = 3.
    expected_prefix = oracle_of(columns_of(frame.iloc[:7]), (2, 2, 2))
    frame.loc[7, list(INPUTS)] = list(changed)
    pool = pool_with_verified_prices(frame)
    result = strict_uo_call(pool, (2, 2, 2), policy)
    full_expected = np.r_[expected_prefix, expected, 50., 50.]
    assert result.uo.dtype == np.dtype('float64'), anomaly
    np.testing.assert_array_equal(time_of(result), time_of(frame))
    np.testing.assert_array_equal(np.isnan(result.uo), np.isnan(full_expected))
    np.testing.assert_allclose(result.uo, full_expected, rtol=1e-12, atol=0.)


@pytest.mark.parametrize('period, large_count, small_count, large, small', [
    pytest.param(72770, 32768, 40000, 2.**24, float.fromhex('0x1.0003fffffffffp+0'), id='72770'),
    pytest.param(131076, 65536, 65536, 2.**23, float.fromhex('0x1.0003000000001p+0'), id='131076'),
])
def test_long_window_recovers_after_eviction(period, large_count, small_count, large, small):
    # Two positive BP blocks of different magnitudes, then one surviving unit of BP.
    last_small = large_count + small_count
    last = period + last_small
    close = np.full(last + 1, 2.)
    close[:large_count + 1] += large
    low = close.copy()
    high = close.copy()
    low[1:large_count + 1] -= large
    small_block = slice(large_count + 1, last_small + 1)
    low[small_block] -= small
    high[small_block] = math.nextafter(4. - small, math.inf)
    low[last_small + 1], high[last_small + 1] = 1., 3.
    assert np.all((0. < low) & (low <= close) & (close <= high))
    frame = frame_of(high, low, close, opens=close)
    pool = pool_with_verified_prices(frame)
    periods = (period,) * 3

    bp, tr = bar_bounds(high, low, close)
    # Check only selected windows so work stays linear as the periods grow.
    last_large_in_window = period + large_count - 1
    rows = [period - 1, period, last_large_in_window, last_large_in_window + 1, last - 1, last]
    expected = [combine([pine_ratio(bp, tr, row, period)] * 3) for row in rows]
    assert expected[-1] == 50.

    result = strict_uo_call(pool, periods)
    assert result.uo.dtype == np.dtype('float64')
    np.testing.assert_array_equal(time_of(result), time_of(frame))
    np.testing.assert_array_equal(np.isnan(result.uo), np.arange(len(frame)) < period)
    actual = result.uo[rows]
    np.testing.assert_allclose(
        actual, expected, rtol=1e-12, atol=1e-12,
        err_msg=f'rows={rows}, last UO={actual[-1]:.17g}, expected={expected[-1]:.17g}',
    )
