"""Independent TASK-042 Weighted Moving Average (WMA) checks, written from the approved
contract `TASK-042.json` and its specification only.

Two independent oracles back every number, and neither of them is the implementation:

* hand-fixed contract vectors — the verbatim acceptance example on ``close=[1,4,2,8]``
  with ``period=3`` is ``[NaN, NaN, 5/2, 16/3]`` and pins the weight direction;
* an independent pure-Python scalar loop over the source table LTI provides: it keeps the
  last ``N`` observations that are not NaN, gives them weights ``1..N`` (oldest 1, newest N),
  divides by ``N(N+1)/2`` with ``math.fsum`` and carries the window across NaN bars.

A NumPy convolution with the coefficients in reversed order is used as a third cross-check
on NaN-free windows and as the weight-reversal mutant.

On the approved base ``d37042ee`` the WMA module and the ``wma`` MA_Type do not exist, so
every WMA-dependent check is honestly RED (``LTIExceptionIndicatorNotFound`` /
``ModuleNotFoundError`` / ``'wma' not in MA_Type``), while the oracle, negative-control,
kernel-math and catalog-validity checks stay GREEN. That split is recorded in the task
evidence. The tester never edits application source.
"""
import itertools
import math
from collections import deque

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
import live_trading_indicators.move_average as move_average
from live_trading_indicators.exceptions import (
    LTIExceptionBadParameterValue,
    LTIExceptionIndicatorNotFound,
)
from live_trading_indicators.move_average import MA_Type, ma_calculate
from support.source import LocalSource

SYMBOL = 'wma/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
BARS_PER_DAY = 1440

# Verbatim acceptance-criteria vector. close=[1,4,2,8], period=3 -> [nan, nan, 5/2, 16/3].
CLOSE_MANUAL = (1., 4., 2., 8.)
MANUAL_WMA = (math.nan, math.nan, 5.0 / 2.0, 16.0 / 3.0)


# ------------------------------------------------------------------------------ oracles

def wma_oracle(values, period):
    """Independent reference for the approved window: the last ``period`` observations that
    are NOT NaN, weights 1 (oldest) .. period (newest), divided by period(period+1)/2.

    Plain Python with a deque and ``math.fsum``; no broadcasting, no LTI code, no convolution.
    * Fewer than ``period`` observations gathered -> NaN.
    * A NaN bar never enters the window and never evicts anything; after warm-up the bar
      carries the last computed result, before warm-up it stays NaN.
    * ``0.0`` is a real observation (only NaN is a gap).
    """
    source = [float(v) for v in values]
    result = [math.nan] * len(source)
    window = deque()
    divisor = period * (period + 1) / 2.0
    last = math.nan
    warm = False
    for index, value in enumerate(source):
        if not math.isnan(value):
            window.append(value)
            if len(window) > period:
                window.popleft()
            if len(window) == period:
                warm = True
                last = math.fsum((weight + 1) * observation
                                 for weight, observation in enumerate(window)) / divisor
                result[index] = last
            # else: still warming up -> NaN
        else:
            # A gap bar: the window is preserved; carry the last result once warm.
            result[index] = last if warm else math.nan
    return np.array(result, dtype=np.float64)


def wma_reversed_direction_oracle(values, period):
    """The WRONG weight direction (newest 1 .. oldest period). Used only as a mutant: it must
    differ from the contract example wherever the window is not palindromic."""
    source = [float(v) for v in values]
    result = [math.nan] * len(source)
    window = deque()
    divisor = period * (period + 1) / 2.0
    for index, value in enumerate(source):
        if math.isnan(value):
            continue
        window.append(value)
        if len(window) > period:
            window.popleft()
        if len(window) == period:
            result[index] = math.fsum((period - weight) * observation
                                      for weight, observation in enumerate(window)) / divisor
    return np.array(result, dtype=np.float64)


def wma_calendar_window_oracle(values, period):
    """The WRONG 'last N calendar bars' rule: a window that is a plain trailing slice, so any
    NaN inside it poisons the result and a gap does not shift the window forward. Mutant only.
    """
    source = [float(v) for v in values]
    result = [math.nan] * len(source)
    divisor = period * (period + 1) / 2.0
    for index in range(len(source)):
        if index + 1 < period:
            continue
        window = source[index - period + 1:index + 1]
        if any(math.isnan(v) for v in window):
            continue
        result[index] = math.fsum((weight + 1) * observation
                                  for weight, observation in enumerate(window)) / divisor
    return np.array(result, dtype=np.float64)


def wma_zero_is_gap_oracle(values, period):
    """The WRONG rule that treats ``0.0`` as a missing bar. Mutant only; must diverge from the
    approved 'zero is an observation' rule whenever the window contains a zero."""
    source = [0.0 if v == 0.0 else float(v) for v in values]  # mark zeros
    result = [math.nan] * len(source)
    window = deque()
    divisor = period * (period + 1) / 2.0
    for index, value in enumerate(source):
        if math.isnan(value) or value == 0.0:  # zero treated as a gap
            continue
        window.append(value)
        if len(window) > period:
            window.popleft()
        if len(window) == period:
            result[index] = math.fsum((weight + 1) * observation
                                      for weight, observation in enumerate(window)) / divisor
    return np.array(result, dtype=np.float64)


def wma_convolve_oracle(values, period):
    """A third reference for NaN-FREE windows only: NumPy convolution with the coefficients in
    REVERSED order (the natural vector form the contract prescribes)."""
    source = np.asarray(values, dtype=np.float64)
    n = source.size
    result = np.full(n, math.nan, dtype=np.float64)
    if period > n or not np.isfinite(source).all():
        return result
    weights = np.arange(1, period + 1, dtype=np.float64)          # oldest 1 .. newest N
    divisor = period * (period + 1) / 2.0
    full = np.convolve(source, weights[::-1])                     # reversed coefficients
    result[period - 1:] = full[period - 1:n] / divisor
    return result


# ---------------------------------------------------------------------------- comparison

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


def tolerance_problems(actual, expected, atol=1e-9, rtol=1e-12):
    """dtype/shape/NaN-mask stay exact; finite values may differ by the last bits because a
    convolution sums in a different order than ``math.fsum``. A wrong weight direction or a
    warm-up reset is orders of magnitude larger than this tolerance, so it is still caught."""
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
    diff = np.abs(actual[finite] - expected[finite])
    scale = atol + rtol * np.abs(expected[finite])
    bad = diff > scale
    if bad.any():
        position = int(np.flatnonzero(finite)[int(np.flatnonzero(bad)[0])])
        return [f'value index={position} actual={actual[position]!r} '
                f'expected={expected[position]!r} diff={diff[np.flatnonzero(bad)[0]]!r}']
    return []


# ------------------------------------------------------------------------------- fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def wma_frame(closes=None, volumes=None, count=24, *, nan_at=(), step=MINUTE):
    """Deterministic OHLCV. ``nan_at`` writes controlled empty bars (NaN OHLC, volume 0)."""
    if closes is None:
        index = np.arange(count, dtype=np.float64)
        closes = 100.0 + ((index * 7) % 23) - 0.5 * index
    else:
        closes = np.asarray(closes, dtype=np.float64)
    length = closes.size
    if volumes is None:
        volumes = np.arange(1.0, length + 1.0)
    else:
        volumes = np.asarray(volumes, dtype=np.float64)
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(step)),
        'open': closes + 1.0,
        'high': closes + 3.0,
        'low': np.maximum(closes - 1.0, 0.25),
        'close': closes,
        'volume': volumes,
    })
    for index in nan_at:
        frame.loc[index, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[index, 'volume'] = 0.0
    return frame


def distinct_fields(index):
    """Five OHLCV fields with independent shapes, so a hard-coded column cannot pass as `value`."""
    opening = 100.0 + (index * 3) % 17
    closing = opening + 2.0 + 0.25 * (index % 9)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 11),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 9),
        'close': closing,
        'volume': 5.0 + (index * 13) % 23,
    }


def distinct_frame(count=24):
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return pd.DataFrame({'time': pd.date_range('2024-01-01', periods=count,
                                               freq=pd.to_timedelta(MINUTE)), **fields})


def offline_pool(frame, **config):
    return lti.Indicators(frame, print_log=False, **config)


def column_of(ohlcv, field):
    """The source table exactly as LTI hands it to an indicator."""
    return np.asarray(ohlcv.data[field], dtype=np.float64)


def offline_ohlcv(pool):
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def panel_of(metadata):
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, f'expected one WMA line, got {metadata["layers"]}'
    described = metadata['series']['wma']
    return lines[0].get('panel') or described.get('scale') or lines[0].get('group') or 'price'


# --------------------------------------------------------------------------- oracle checks

def test_oracle_reproduces_the_contract_manual_vector():
    """The hand-fixed acceptance vector pins the weight direction and warm-up exactly."""
    result = wma_oracle(CLOSE_MANUAL, 3)
    np.testing.assert_array_equal(np.isnan(result), np.isnan(np.array(MANUAL_WMA)))
    np.testing.assert_array_equal(result[2:], [5.0 / 2.0, 16.0 / 3.0])


def test_reversed_weights_are_a_different_answer_than_the_contract():
    """A weight-reversal bug must NOT equal the manual example (the whole point of the AC)."""
    correct = wma_oracle(CLOSE_MANUAL, 3)
    reversed_weights = wma_reversed_direction_oracle(CLOSE_MANUAL, 3)
    assert vector_problems(reversed_weights, correct), 'the mutant silently matched the oracle'


def test_oracle_window_uses_last_n_observations_not_calendar_bars():
    """A NaN must be skipped (window keeps moving) rather than poisoning every overlapping bar."""
    values = [10., 12., math.nan, 11., 13., 9.]
    correct = wma_oracle(values, 3)
    calendar = wma_calendar_window_oracle(values, 3)
    # The window that gathers three real observations ends at index 3 (skip the gap at 2).
    assert math.isfinite(correct[3])
    assert math.isnan(calendar[3]), 'the calendar-window mutant agrees with the skip oracle'
    assert vector_problems(calendar, correct)


def test_oracle_treats_zero_as_an_observation_not_a_gap():
    """The window on a volume column with zeros keeps the zeros; the zero-as-gap mutant differs."""
    values = [0., 4., 0., 8., 0., 3.]
    correct = wma_oracle(values, 3)
    zero_gap = wma_zero_is_gap_oracle(values, 3)
    assert math.isfinite(correct[2]), 'zero bars must warm the window, not delay it'
    assert math.isnan(zero_gap[2]), 'the zero-as-gap mutant wrongly warmed on zeros'
    assert vector_problems(zero_gap, correct)


def test_oracle_carries_result_across_a_warm_nan_bar_but_not_before_warm():
    """Before N observations a gap bar stays NaN; after warm-up it carries the last result."""
    values = [10., math.nan, 11., math.nan, 13., math.nan, math.nan, 16.]
    result = wma_oracle(values, 3)
    assert math.isnan(result[1]), 'gap before warm-up must stay NaN'
    assert math.isnan(result[3]), 'gap before warm-up must stay NaN'
    assert math.isfinite(result[4]), 'the third observation completes the window'
    assert result[5] == result[4] and result[6] == result[4], 'warm gap bars must carry the result'
    assert math.isfinite(result[7]) and result[7] != result[4]


def test_comparison_catches_warmup_reset_on_a_slice():
    """The most dangerous WMA defect: a slice recomputed from its own begin."""
    values = wma_frame(count=14).close.to_numpy()
    full = wma_oracle(values, 3)
    reset = full[5:].copy()
    reset[:3] = np.nan  # an implementation that forgot the history before the slice
    problems = tolerance_problems(reset, full[5:])
    assert problems and 'nan_mask' in problems[0], problems


def test_comparison_catches_dtype_and_shape_changes():
    expected = wma_oracle(wma_frame(count=10).close.to_numpy(), 3)
    assert tolerance_problems(expected.astype(np.float32), expected)
    assert tolerance_problems(expected[:-1], expected)
    assert tolerance_problems(expected.tolist(), expected)
    assert not tolerance_problems(expected.copy(), expected)


def test_convolve_oracle_matches_scalar_oracle_on_nan_free_windows():
    """Reversed-coefficient convolution and the scalar fsum loop must agree on clean data."""
    for count, period in [(20, 3), (20, 5), (30, 9), (12, 1), (12, 12)]:
        values = wma_frame(count=count).close.to_numpy()[:count]
        conv = wma_convolve_oracle(values, period)
        scalar = wma_oracle(values, period)
        assert not tolerance_problems(conv, scalar), f'convolve vs scalar count={count} period={period}'


# ------------------------------------------------------------------- positive control (base)

def test_distinct_fixture_fields_are_pairwise_distinguishable():
    """The five OHLCV columns of the fixture produce five different WMA series at every small
    period, so a hard-coded column cannot satisfy `value`. Pure oracle check: GREEN on the base."""
    columns = {field: distinct_frame(24)[field].to_numpy(dtype=np.float64) for field in VALUES}
    for period in range(1, 8):
        series = {field: wma_oracle(values, period) for field, values in columns.items()}
        for first, second in itertools.combinations(VALUES, 2):
            assert vector_problems(series[first], series[second]), \
                f'value {first} and {second} are indistinguishable at period={period}'


def test_positive_control_existing_paths_and_oracles_agree():
    """The pool, the offline call and the oracle harness already work on the base: a WMA
    failure is therefore about WMA, not about the harness."""
    frame = wma_frame(count=24)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    sma = pool.SMA(period=3, value='close').sma
    sma_ref = np.array([math.nan if i < 2 else
                        math.fsum(close[i - 2:i + 1]) / 3 for i in range(len(close))])
    assert not tolerance_problems(sma, sma_ref)
    # MA('sma') is the same kernel WMA will join; its MA_Type still casts on the base.
    assert MA_Type.cast('sma') is MA_Type.sma
    assert MA_Type.cast('ema') is MA_Type.ema


# ------------------------------------------------------------------ base: WMA is not there yet

def test_wma_and_ma_wma_share_one_kernel_by_dispatch():
    """The kernel is the single connector named by the contract. Both the direct WMA module and
    MA(ma_type='wma') must resolve to the SAME move_average kernel and dispatch through it."""
    ma_module = __import__('live_trading_indicators.indicators_set.MA', fromlist=['ma_calculate'])
    wma_module = __import__('live_trading_indicators.indicators_set.WMA', fromlist=['kernel'])

    # MA always reaches ma_calculate; WMA must reach one of the shared move_average kernels.
    assert ma_module.ma_calculate is move_average.ma_calculate, 'MA does not import the shared kernel'
    kernel_attr = next(
        (name for name in ('ma_calculate', 'wma_calculate')
         if getattr(move_average, name, None) is not None
         and getattr(wma_module, name, None) is getattr(move_average, name)),
        None)
    assert kernel_attr is not None, \
        'WMA does not reuse the single shared move_average kernel'

    # Passive observer: spy each module's own kernel binding (forwarding to that attribute's own
    # original, so differing signatures are respected) and confirm both entrypoints dispatch.
    frame = wma_frame(count=24)
    pool = offline_pool(frame)
    observed = []

    def make_spy(module, attr):
        original = getattr(module, attr)

        def spy(*args, **kwargs):
            observed.append((module.__name__, attr, args, kwargs))
            return original(*args, **kwargs)
        return spy

    with monkeypatched(wma_module, kernel_attr, make_spy(wma_module, kernel_attr)), \
            monkeypatched(ma_module, 'ma_calculate', make_spy(ma_module, 'ma_calculate')):
        wma_out = pool.WMA(period=4, value='close')
        wma_seen = [e for e in observed if e[0] == wma_module.__name__]
        observed.clear()
        ma_out = pool.MA(period=4, value='close', ma_type='wma')
        ma_seen = [e for e in observed if e[0] == ma_module.__name__]
    assert wma_seen, 'WMA did not dispatch through the shared move_average kernel'
    assert any(e[1] == 'ma_calculate' and
               ((len(e[2]) >= 3 and e[2][2] is MA_Type.wma) or e[3].get('ma_type') is MA_Type.wma)
               for e in ma_seen), 'MA(wma) did not dispatch through ma_calculate with the wma type'
    # Identical kernel -> bit-identical numbers for the same window.
    assert not vector_problems(wma_out.wma, ma_out.move_average), \
        'WMA and MA(wma) produced different numbers from one kernel'


class monkeypatched:
    def __init__(self, obj, name, value):
        self.obj, self.name = obj, name
        self.value = value
        self._sentinel = object()

    def __enter__(self):
        self.old = getattr(self.obj, self.name, self._sentinel)
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *exc):
        if self.old is self._sentinel:
            delattr(self.obj, self.name)
        else:
            setattr(self.obj, self.name, self.old)
        return False


# ------------------------------------------------------------------- direct WMA on DataFrame

@pytest.mark.parametrize('period, expected', [
    pytest.param(3, MANUAL_WMA, id='period3-manual'),
    pytest.param(1, (1., 4., 2., 8.), id='period1-tracks-value'),
])
def test_manual_contract_vector_direct_call(period, expected):
    frame = wma_frame(closes=CLOSE_MANUAL)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)

    result = pool.WMA(period=period, value='close')
    expected_array = np.array(expected, dtype=np.float64)
    problems = vector_problems(result.wma, expected_array)
    if len(result) != 4:
        problems.append(f'length={len(result)} expected 4')
    if result.wma.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.wma.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period or parameters.get('value') != 'close':
        problems.append(f'parameters={parameters}')
    assert not problems, f'period={period}: ' + '; '.join(problems)

    pd.testing.assert_frame_equal(frame, untouched)
    assert np.array_equal(column_of(offline_ohlcv(pool), 'close'),
                          frame.close.to_numpy(dtype=np.float64))


def test_default_period_is_nine_and_value_is_close():
    frame = wma_frame(count=25)
    pool = offline_pool(frame)
    default = pool.WMA()
    close = frame.close.to_numpy(dtype=np.float64)
    assert not tolerance_problems(default.wma, wma_oracle(close, 9))
    parameters = dict(default.parameters or {})
    assert parameters.get('period') == 9, parameters
    assert parameters.get('value') == 'close', parameters
    assert int(np.flatnonzero(np.isfinite(default.wma))[0]) == 8, 'first value at bar N-1'
    assert not tolerance_problems(default.wma, pool.WMA(period=9, value='close').wma)


@pytest.mark.parametrize('value', VALUES)
def test_selected_value_field_is_used(value):
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    axis = time_of(frame)
    results = {field: pool.WMA(period=3, value=field).wma for field in VALUES}
    result = pool.WMA(period=3, value=value)
    assert not tolerance_problems(result.wma,
                                  wma_oracle(frame[value].to_numpy(dtype=np.float64), 3))
    if not np.array_equal(time_of(result), axis):
        pytest.fail('time axis changed')
    for other in VALUES:
        if other != value:
            assert vector_problems(results[value], results[other]), \
                f'value={value} returned the same numbers as value={other}'


def test_constant_series_is_the_constant_after_warmup():
    frame = wma_frame(closes=np.full(9, 7.0))
    pool = offline_pool(frame)
    result = pool.WMA(period=4, value='close')
    expected = np.array([np.nan, np.nan, np.nan, 7.0, 7.0, 7.0, 7.0, 7.0, 7.0])
    assert not vector_problems(result.wma, expected)


def test_zero_is_an_observation_on_volume_and_on_the_kernel():
    zeros = np.array([0., 0., 0., 0., 0., 0., 0., 0., 0., 0.])
    frame = wma_frame(closes=np.arange(1.0, 11.0), volumes=zeros)
    pool = offline_pool(frame)
    result = pool.WMA(period=3, value='volume')
    # Every window of zeros has a zero-weighted sum -> exactly 0 after warm-up.
    assert not vector_problems(result.wma, np.array([np.nan, np.nan] + [0.0] * 8))
    # And the scalar oracle treats the zeros as real observations (window completes at bar 2).
    assert math.isfinite(wma_oracle(zeros, 3)[2])


def test_history_shorter_than_period_is_all_nan_of_length_n():
    frame = wma_frame(count=3)
    pool = offline_pool(frame)
    result = pool.WMA(period=5, value='close')
    assert result.wma.shape == (3,), result.wma.shape
    assert result.wma.dtype == np.dtype('float64')
    assert np.all(np.isnan(result.wma))
    assert np.array_equal(time_of(result), time_of(frame))


@pytest.mark.parametrize('period, finite_count', [
    pytest.param(4, 0, id='n-plus-1'),
    pytest.param(3, 1, id='equal-n'),
    pytest.param(2, 2, id='n-minus-1'),
])
def test_period_around_history_length(period, finite_count):
    frame = wma_frame(count=3)
    pool = offline_pool(frame)
    result = pool.WMA(period=period, value='close')
    assert not tolerance_problems(result.wma, wma_oracle(frame.close.to_numpy(dtype=np.float64), period))
    assert int(np.isfinite(result.wma).sum()) == finite_count


@pytest.mark.parametrize('period', [
    pytest.param(2**64, id='python-int-beyond-uint64'),
    pytest.param(np.uint64(2**64 - 1), id='numpy-uint64-max'),
])
def test_huge_valid_period_all_nan_without_building_weights(period):
    """period longer than history must return all-NaN of the right length, preserve metadata
    and NOT allocate a weight array of length `period` (no Numba overflow / memory blowup)."""
    frame = wma_frame(closes=CLOSE_MANUAL)
    pool = offline_pool(frame)
    warm = pool.WMA(period=1, value='close').wma.copy()

    # Guard against the hazard: a convolution whose coefficient array is longer than the data.
    real_convolve = np.convolve

    def guarded_convolve(a, v, *args, **kwargs):
        if np.size(v) > np.size(a):
            pytest.fail(f'built a weight/coefficient array of length {np.size(v)} '
                        f'against {np.size(a)} observations for period={period!r}')
        return real_convolve(a, v, *args, **kwargs)

    with monkeypatched(np, 'convolve', guarded_convolve):
        result = pool.WMA(period=period, value='close')

    assert result.wma.shape == (4,) and np.isnan(result.wma).all(), result.wma
    parameters = dict(result.parameters or {})
    assert type(parameters['period']) is int, 'period metadata must stay a plain int'
    assert parameters['period'] == int(period), parameters
    assert not tolerance_problems(pool.WMA(period=1, value='close').wma, warm)


# --------------------------------------------------------------------- gaps before/after warm

def test_gaps_before_and_after_warmup_skip_and_carry():
    values = [10., math.nan, 11., math.nan, 13., math.nan, math.nan, 16.]
    frame = wma_frame(closes=values)
    # restore_empty_bars=False keeps the controlled NaN bars for the kernel to see.
    pool = offline_pool(frame, restore_empty_bars=False)
    close = column_of(offline_ohlcv(pool), 'close')
    assert math.isnan(close[1]) and math.isnan(close[3]), 'the empty bars must survive without restore'

    result = pool.WMA(period=3, value='close')
    assert not tolerance_problems(result.wma, wma_oracle(close, 3))
    assert math.isnan(result.wma[1]) and math.isnan(result.wma[3]), 'pre-warm gap stays NaN'
    assert result.wma[5] == result.wma[4] == result.wma[6], 'post-warm gap carries the result'


def test_internal_repeat_nan_keeps_window_and_time_axis():
    values = [5., 6., 7., math.nan, math.nan, 8., 9., math.nan, 10., 11.]
    frame = wma_frame(closes=values)
    pool = offline_pool(frame, restore_empty_bars=False)
    close = column_of(offline_ohlcv(pool), 'close')
    result = pool.WMA(period=3, value='close')
    oracle = wma_oracle(close, 3)
    problems = tolerance_problems(result.wma, oracle)
    if not np.array_equal(np.isnan(result.wma), np.isnan(oracle)):
        problems.append('NaN mask differs from the independent oracle')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('time axis changed by the gaps')
    assert not problems, '; '.join(problems)
    # After warm-up the two interior NaN bars carry the same value; the window was not reset.
    assert math.isfinite(result.wma[5])


# --------------------------------------------------------------------------- direct kernel

def test_kernel_itself_skips_and_carries_when_ohlcv_normalizes():
    """Feed a NaN series straight to the ma_calculate kernel: the approved skip/carry window
    is a property of the kernel, independent of whether OHLCV normalized the gaps."""
    values = np.array([4., math.nan, 6., 7., math.nan, 9., 2.], dtype=np.float64)
    out = ma_calculate(values, 3, MA_Type.wma)
    assert not tolerance_problems(out, wma_oracle(values, 3))
    assert out.dtype == np.dtype('float64')


def test_kernel_convolve_and_public_direct_wma_agree_no_nan():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    direct = ma_calculate(close, 7, MA_Type.wma)
    assert not tolerance_problems(direct, wma_convolve_oracle(close, 7))
    assert not tolerance_problems(direct, wma_oracle(close, 7))
    assert not tolerance_problems(pool.WMA(period=7, value='close').wma, direct)


# ------------------------------------------------------------------------------ MA_Type

def test_ma_type_keeps_old_values_and_adds_only_wma():
    """The five historical values are frozen; 'wma' is the only new member and cannot collide."""
    old = {'ema': 1, 'sma': 2, 'mma': 3, 'ema0': 4, 'mma0': 5}
    by_name = {member.name: member.value for member in MA_Type}
    for name, value in old.items():
        assert by_name.get(name) == value, f'{name} must keep its numeric value'
        assert MA_Type.cast(name) is getattr(MA_Type, name)
    assert 'wma' in by_name, by_name
    assert by_name['wma'] not in (1, 2, 3, 4, 5), 'the new type must not reuse an old value'
    assert MA_Type.cast('wma') is MA_Type.wma


def test_old_ma_numerical_types_are_preserved():
    """Adding WMA must not change the arithmetic of the historical types (sma, ema0, ...)."""
    frame = wma_frame(count=40)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)

    sma_ref = np.array([math.nan if i < 2 else math.fsum(close[i - 2:i + 1]) / 3
                        for i in range(len(close))])
    assert not tolerance_problems(pool.MA(period=3, ma_type='sma').move_average, sma_ref)
    assert not tolerance_problems(pool.SMA(period=3).sma, sma_ref)

    # ema0 is an EMA seeded on the first bar with alpha = 2/(period+1) (no SMA warm-up seed).
    alpha = 2.0 / (3 + 1)
    ema = np.empty(len(close), dtype=np.float64)
    ema[0] = close[0]
    for i in range(1, len(close)):
        ema[i] = close[i] * alpha + ema[i - 1] * (1.0 - alpha)
    assert not tolerance_problems(pool.MA(period=3, ma_type='ema0').move_average, ema)


def test_both_entrypoints_produce_identical_numbers():
    """Direct WMA and MA(ma_type='wma') are bit-identical for every field and period: one kernel."""
    frame = distinct_frame(26)
    pool = offline_pool(frame)
    for value in VALUES:
        for period in (1, 2, 5, 9):
            wma = pool.WMA(period=period, value=value).wma
            ma = pool.MA(period=period, value=value, ma_type='wma').move_average
            assert not vector_problems(wma, ma), f'value={value} period={period} diverges'


# --------------------------------------------------------------------------- subrange/history

def test_full_history_is_used_before_the_subrange_is_trimmed():
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    oracle_full = wma_oracle(close, 4)
    full = pool.WMA(period=4, value='close')

    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = pool.WMA(begin, period=4, value='close')
    problems = tolerance_problems(sliced.wma, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert math.isfinite(sliced.wma[0]), 'warm-up must come from history before the slice'
    assert not tolerance_problems(sliced.wma, full.wma[10:])


def test_repeated_calls_with_different_parameters_on_one_pool():
    frame = distinct_frame(20)
    pool = offline_pool(frame)
    columns = {field: frame[field].to_numpy(dtype=np.float64) for field in VALUES}
    seen = {}
    for period, value in [(1, 'close'), (2, 'close'), (3, 'volume'), (7, 'open'), (1, 'close')]:
        result = pool.WMA(period=period, value=value)
        assert not tolerance_problems(result.wma, wma_oracle(columns[value], period)), \
            f'repeat period={period} value={value}'
        seen[(period, value)] = result.wma.copy()
    assert vector_problems(seen[(1, 'close')], seen[(2, 'close')])
    assert vector_problems(seen[(2, 'close')], seen[(3, 'volume')])
    assert not tolerance_problems(pool.WMA(period=2, value='close').wma, seen[(2, 'close')])


def test_source_mutation_is_local_to_the_window():
    """Changing one close bar must move WMA only for the `period` results whose window holds
    it, and leave earlier bars untouched (real source mutation, not an oracle self-check)."""
    frame = distinct_frame(16)
    before = offline_pool(frame).WMA(period=3, value='close').wma
    changed = frame.copy(deep=True)
    index = 8
    new_close = float(frame.close.iloc[index]) + 500.0
    changed.loc[index, ['open', 'high', 'low', 'close']] = new_close
    after = offline_pool(changed).WMA(period=3, value='close').wma
    assert not tolerance_problems(before[:index], after[:index]), 'a change leaked to earlier bars'
    assert tolerance_problems(before[index:index + 3], after[index:index + 3]), \
        'the changed bar had no effect on its own window'
    assert not tolerance_problems(before[index + 3:], after[index + 3:]), 'the effect leaked past the window'


# ---------------------------------------------------------------- invalid parameters and cache

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(2.0, id='float-equal-two'),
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
INVALID_VALUES = [
    pytest.param('Close', id='wrong-case'),
    pytest.param('price', id='unknown-field'),
    pytest.param('wma', id='field-name-not-value'),
    pytest.param('', id='empty-string'),
    pytest.param('close ', id='trailing-space'),
    pytest.param(b'close', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param(0, id='integer'),
    pytest.param(True, id='bool'),
    pytest.param(['close'], id='unhashable-list'),
    pytest.param({'close'}, id='unhashable-set'),
    pytest.param(np.array(['close']), id='unhashable-array'),
]


def test_numpy_integer_period_is_accepted():
    frame = wma_frame(count=12)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    reference = pool.WMA(period=2, value='close')
    for numpy_period in (np.int64(2), np.int16(2), np.uint64(2)):
        result = pool.WMA(period=numpy_period, value='close')
        assert not tolerance_problems(result.wma, wma_oracle(close, 2)), \
            f'numpy period {type(numpy_period).__name__}'
        assert not vector_problems(result.wma, reference.wma)


def test_cache_key_collision_hazard_is_real():
    """The pool cache keys raw kwargs, so True, 1.0 and 1 are one key until WMA normalizes them.
    This control shows the validation below is reachable and necessary."""
    key = lti.Indicators.key_from_args
    tf = lti.Timeframe.cast('1m')
    warm = key('WMA', SYMBOL, tf, {'period': 1, 'value': 'close'})
    cache = {warm: 'warmed period=1 result'}
    for alias in (True, 1.0, np.int64(1)):
        candidate = key('WMA', SYMBOL, tf, {'period': alias, 'value': 'close'})
        assert candidate == warm and hash(candidate) == hash(warm)
    with pytest.raises(TypeError):
        cache[key('WMA', SYMBOL, tf, {'period': ['close'], 'value': 'close'})] = 'never'


def _warmed_pool():
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = pool.WMA(period=1, value='close')
    return pool, frame, warm


@pytest.mark.parametrize('period', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(period):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.WMA(period=period, value='close')
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = pool.WMA(period=1, value='close')
    assert not vector_problems(after.wma, warm.wma)
    assert not tolerance_problems(after.wma, wma_oracle(frame.close.to_numpy(dtype=np.float64), 1))


@pytest.mark.parametrize('value', INVALID_VALUES)
def test_invalid_value_is_bad_parameter_value_with_warm_cache(value):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.WMA(period=1, value=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = pool.WMA(period=1, value='close')
    assert not vector_problems(after.wma, warm.wma)
    assert not tolerance_problems(after.wma, wma_oracle(frame.close.to_numpy(dtype=np.float64), 1))


def test_invalid_parameter_is_rejected_before_the_cache_lookup(monkeypatch):
    """The MOM lesson: reject bool / float / nonpositive / unhashable / unknown field BEFORE the
    shared cache can collide equal values of different types."""
    pool = offline_pool(wma_frame(closes=CLOSE_MANUAL))
    warm = pool.WMA(period=1, value='close').wma.copy()

    def unexpected_cache_lookup(*args, **kwargs):
        pytest.fail('an invalid parameter reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
    for bad in (True, 1.0, 0, -2, '1', ['close'], {'period': 1}):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.WMA(period=bad, value='close')
    for bad in ('Price', '', ['close'], None):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.WMA(period=1, value=bad)
    # A rejected call must not damage the warmed result; an ordinary valid follow-up is correct.
    monkeypatch.undo()
    assert not tolerance_problems(pool.WMA(period=1, value='close').wma, warm)


def test_unhashable_valid_field_is_rejected_before_cache_lookup(monkeypatch):
    class Field(str):
        __hash__ = None

    pool = offline_pool(wma_frame(closes=CLOSE_MANUAL))
    warm = pool.WMA(period=1, value='close').wma.copy()

    def unexpected(*args, **kwargs):
        pytest.fail('unhashable value reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.WMA(period=1, value=Field('close'))
    monkeypatch.undo()
    assert not tolerance_problems(pool.WMA(period=1, value='close').wma, warm)


def test_unhashable_integer_period_rejected_before_normalization(monkeypatch):
    class Period(int):
        __hash__ = None

    pool = offline_pool(wma_frame(closes=CLOSE_MANUAL))
    warm = pool.WMA(period=1, value='close').wma.copy()

    def unexpected(*args, **kwargs):
        pytest.fail('unhashable period reached the indicator cache')

    monkeypatch.setattr(pool, 'get_indicator_out_cached', unexpected)
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.WMA(period=Period(1), value='close')
    monkeypatch.undo()
    assert not tolerance_problems(pool.WMA(period=1, value='close').wma, warm)


# --------------------------------------------------------------- declaration, help and plot

def test_drawing_declares_one_wma_line_and_output_series():
    module = __import__('live_trading_indicators.indicators_set.WMA', fromlist=['DRAWING'])
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'wma', \
        module.OUTPUT_SERIES

    frame = distinct_frame(18)
    pool = offline_pool(frame)
    result = pool.WMA(period=3, value='close')
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['wma'], metadata['series']
    described = metadata['series']['wma']
    assert described['unit'] == 'price', described
    assert described['source_field'] == 'close', described
    assert panel_of(metadata) == 'price', 'WMA is a moving average: it overlays the price panel'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['wma'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'wma'}, numeric


@pytest.mark.parametrize('value, unit', [('close', 'price'), ('volume', 'volume')])
def test_output_units_follow_the_selected_field(value, unit):
    pool = offline_pool(distinct_frame(20))
    described = pool.WMA(period=3, value=value).drawing_metadata()['series']['wma']
    assert described['unit'] == unit, described
    assert described['source_field'] == value, described


def test_plot_overlays_wma_on_the_price_panel():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = pool.WMA(period=4, value='close')
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) == 2, 'WMA must not open an extra panel: price + volume only'
        holders = [line for line in fig.axes[0].lines
                   if _same_values(line.get_ydata(), result.wma)]
        assert holders, 'the wma line was not drawn on the price panel'
        for axis in fig.axes[1:]:
            assert not any(_same_values(line.get_ydata(), result.wma) for line in axis.lines), \
                'wma must not be drawn on the volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def _same_values(left, right):
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


# ---------------------------------------------------------------------------- catalog / LWMA

def test_only_one_new_name_wma_in_the_catalog_no_lwma():
    names = lti.indicators_list()
    assert 'WMA' in names, 'WMA must be exported by the catalog'
    assert 'LWMA' not in names, 'LWMA is a synonym in the help, never a second module/name'
    # No catalog alias: importing a LWMA indicator module must fail.
    assert importlib_find('live_trading_indicators.indicators_set.LWMA') is None


def importlib_find(name):
    import importlib.util
    return importlib.util.find_spec(name)


def test_lwma_call_is_indicator_not_found():
    pool = offline_pool(distinct_frame(10))
    with pytest.raises(LTIExceptionIndicatorNotFound):
        pool.LWMA(period=3, value='close')


def test_wma_is_documented_with_the_lwma_synonym():
    assert 'WMA(' in str(lti.help(2)), 'WMA is missing from the one-line indicator help'
    module = __import__('live_trading_indicators.indicators_set.WMA', fromlist=['__doc__'])
    doc = module.__doc__ or ''
    assert 'Linear Weighted Moving Average' in doc, doc
    assert 'LWMA' in doc, 'the LWMA synonym must appear in the help'
    # The help text lists WMA but never advertises LWMA as a callable name.
    assert 'WMA(' in str(lti.help(0))


# --------------------------------------------------------------- real online local SQLite path

def minute_rows(count=BARS_PER_DAY, *, close_zero_at=None):
    """A complete UTC day of 1m bars: LTI gets a full grid, so nothing is restored."""
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    closes = fields['close'].copy()
    if close_zero_at is not None:
        closes[close_zero_at] = 0.0
    rows = []
    for position in range(count):
        rows.append((utc(START) + position * MINUTE,
                     float(fields['open'][position]),
                     float(fields['high'][position]),
                     float(fields['low'][position]),
                     float(closes[position]),
                     float(fields['volume'][position])))
    return rows


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'wma-online.sqlite'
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
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def test_online_table_matches_the_adapter_rows(online_pool):
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(VALUES, start=1):
        assert _same_values(online_table(pool, value), row_column(rows, position)), \
            f'stored column {value} differs from the adapter rows'


def test_online_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    result = pool.WMA(SYMBOL, '1m', START, START, period=5, value='close')
    table = online_table(pool, 'close')
    problems = tolerance_problems(result.wma, wma_oracle(table, 5))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    assert not problems, 'online: ' + '; '.join(problems)
    assert not tolerance_problems(result.wma, wma_oracle(row_column(rows, 4), 5))


@pytest.mark.parametrize('value', VALUES)
def test_online_selected_value_uses_the_stored_field(online_pool, value):
    pool, _, rows = online_pool
    position = {'open': 1, 'high': 2, 'low': 3, 'close': 4, 'volume': 5}[value]
    result = pool.WMA(SYMBOL, '1m', START, START, period=2, value=value)
    assert not tolerance_problems(result.wma, wma_oracle(online_table(pool, value), 2))
    assert not tolerance_problems(result.wma, wma_oracle(row_column(rows, position), 2))
    for other in VALUES:
        if other != value:
            assert vector_problems(result.wma,
                                   pool.WMA(SYMBOL, '1m', START, START, period=2, value=other).wma), \
                f'online value={value} returned the numbers of {other}'


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    table = online_table(pool, 'close')
    oracle_full = wma_oracle(table, 6)
    full = pool.WMA(SYMBOL, '1m', START, START, period=6, value='close')
    sliced = pool.WMA(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                      period=6, value='close')
    problems = tolerance_problems(sliced.wma, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.wma[0]), 'warm-up was reset at the slice boundary'
    assert not tolerance_problems(sliced.wma, full.wma[720:])


def test_online_zero_close_is_normalized_to_nan_yet_history_is_retained(monkeypatch, lti_environment):
    """The online path turns a zero close into NaN. With restore disabled, WMA must apply the
    skip/carry window over that normalized column and keep the history around the gap."""
    rows = minute_rows(count=200, close_zero_at=120)
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'wma-zero.sqlite'
    pool = lti.Indicators(source.install(monkeypatch), START, START,
                          quotation_database=str(database), print_log=False,
                          restore_empty_bars=False)
    try:
        table = online_table(pool, 'close')
        assert math.isnan(table[120]), 'a zero close must arrive as NaN on the online path'
        result = pool.WMA(SYMBOL, '1m', START, START, period=3, value='close')
        assert not tolerance_problems(result.wma, wma_oracle(table, 3))
        assert math.isfinite(result.wma[121]) and math.isfinite(result.wma[122]), \
            'a normalized gap must not reset warm-up or the public history'
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    closes = online_table(pool, 'close')
    volumes = online_table(pool, 'volume')
    warm = pool.WMA(SYMBOL, '1m', START, START, period=1, value='close')
    assert not tolerance_problems(warm.wma, wma_oracle(closes, 1))
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.WMA(SYMBOL, '1m', START, START, period=alias, value='close')
    for alias in ('Price', '', ['close'], None):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.WMA(SYMBOL, '1m', START, START, period=1, value=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert not tolerance_problems(pool.WMA(SYMBOL, '1m', START, START, period=1,
                                           value='close').wma, warm.wma)
    other = pool.WMA(SYMBOL, '1m', START, START, period=4, value='volume')
    assert not tolerance_problems(other.wma, wma_oracle(volumes, 4))
    assert vector_problems(other.wma, warm.wma), 'different parameters returned one cache entry'
    numpy_int = pool.WMA(SYMBOL, '1m', START, START, period=np.int64(4), value='volume')
    assert not tolerance_problems(numpy_int.wma, wma_oracle(volumes, 4))


@pytest.mark.parametrize('numpy_period', [
    pytest.param(np.int8(12), id='int8-12'),
    pytest.param(np.int16(200), id='int16-200'),
    pytest.param(np.uint8(20), id='uint8-20'),
    pytest.param(np.uint16(300), id='uint16-300'),
])
@pytest.mark.parametrize('numpy_first', [True, False], ids=['numpy-first', 'python-first'])
@pytest.mark.parametrize('source', ['constant', 'varying', 'gaps'])
def test_numpy_integer_periods_match_both_public_paths_before_and_after_cache(
        numpy_period, numpy_first, source):
    """MA(wma) must not overflow a NumPy scalar or cache its incorrect arithmetic."""
    period = int(numpy_period)
    closes = np.full(period + 12, 10., dtype=np.float64)
    if source != 'constant':
        closes += np.arange(len(closes)) % 7
    frame = wma_frame(closes=closes, nan_at=(1, period + 3) if source == 'gaps' else ())
    pool = offline_pool(frame, restore_empty_bars=False)
    expected = wma_oracle(frame.close.to_numpy(dtype=np.float64), period)
    periods = (numpy_period, period) if numpy_first else (period, numpy_period)
    for request_period in periods:
        # MA goes first to exercise the original NumPy value before any equivalent
        # Python int can supply a cached result for that public entry point.
        average = pool.MA(period=request_period, ma_type='wma', value='close')
        weighted = pool.WMA(period=request_period, value='close')
        for out, values in ((average, average.move_average), (weighted, weighted.wma)):
            np.testing.assert_array_equal(time_of(out), time_of(frame))
            np.testing.assert_array_equal(np.isnan(values), np.isnan(expected))
            assert values.dtype == np.dtype('float64')
            np.testing.assert_allclose(values, expected, rtol=1e-12, atol=1e-12)
            assert int(out.parameters['period']) == period
        np.testing.assert_array_equal(average.move_average, weighted.wma)
    np.testing.assert_array_equal(frame.close.to_numpy(dtype=np.float64),
                                  offline_ohlcv(pool).close)
