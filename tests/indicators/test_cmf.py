"""Independent TASK-041 Chaikin Money Flow (CMF) checks written from the approved contract only.

Every number is backed by a scalar oracle that shares nothing with the implementation: it walks
the bars in plain Python, computes the per-bar coefficient ``k = ((close-low)-(high-close))
/(high-low)`` (``k = 0`` on a flat bar, as in the accepted ADL), multiplies by that bar's volume,
and then sums **both** sums of **each** window with ``math.fsum``. CMF, its module-level helpers
and NumPy window sums are never used as an expected value.

Datasets are deliberately dyadic (ranges of 2, 4 or 8; the close at ``0, 1/4, 1/2, 3/4, 1`` of the
bar range; integer volumes). Then ``k`` is exactly ``2*position-1``, every bar flow and every
window sum is exact in binary floating point, and the only rounding left is the final
correctly rounded division. So the oracle comparison stays bit exact whatever window-summing
strategy the implementation chooses (sliding loop, NumPy convolution, cumsum or Numba), and only
the one deliberately non-dyadic vector is compared with a tolerance.

On the approved base ``CMF.py`` does not exist, so every CMF-dependent check is RED with
``LTIExceptionIndicatorNotFound`` (a missing module, not a bootstrap failure) while the oracle,
fixture, comparison-control and real-data-path checks stay GREEN. That split is recorded in the
task evidence, together with the mutation runs that prove each control is reachable.
"""
import gc
import inspect
import itertools
import math

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIException, LTIExceptionBadParameterValue, \
    LTIExceptionIndicatorNotFound
from live_trading_indicators.indicators_set import Indicators
from support.source import LocalSource

SYMBOL = 'cmf/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
INPUTS = ('high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
DEFAULT_PERIOD = 20

# Verbatim vectors of the approved acceptance criteria.
MANUAL_HIGH = (12., 12., 10., 12., 12., 12.)
MANUAL_LOW = (8., 8., 10., 8., 8., 8.)
MANUAL_CLOSE = (12., 8., 10., 10., 10., 11.)
MANUAL_VOLUME = (30., 10., 10., 0., 0., 4.)
MANUAL_PERIOD = 2
MANUAL_EXPECTED = (math.nan, 0.5, -0.5, 0.0, math.nan, 0.5)

# A close at this fraction of the bar range makes k exactly 2*position-1.
POSITIONS = (0.0, 0.25, 0.5, 0.75, 1.0)
COEFFICIENTS = (-1.0, -0.5, 0.0, 0.5, 1.0)


# ------------------------------------------------------------------------------- the oracles

def bar_coefficient(high, low, close):
    """The contract coefficient of one bar: scalar, without NumPy and without any LTI code."""
    high, low, close = float(high), float(low), float(close)
    span = high - low
    if span == 0:
        return 0.0  # a flat bar carries no flow, exactly as the accepted ADL treats it
    return ((close - low) - (high - close)) / span


def bar_flow(high, low, close, volume):
    """The flow one bar contributes to the numerator: its coefficient times its own volume."""
    return bar_coefficient(high, low, close) * float(volume)


def cmf_window(high, low, close, volume):
    """One full window: the ratio of the two ``math.fsum`` sums, NaN for an empty denominator."""
    sum_flow = math.fsum(bar_flow(*bar) for bar in zip(high, low, close, volume))
    sum_volume = math.fsum(float(value) for value in volume)
    return sum_flow / sum_volume if sum_volume > 0 else math.nan


def cmf_oracle(high, low, close, volume, period):
    """Independent reference: a scalar loop over consecutive windows of ``period`` bars.

    A window is the last ``period`` bars including the current one; before the first full window
    the value is NaN. A zero sum of volumes gives NaN, and so does a volume the source skipped:
    ``math.fsum`` carries that NaN into both sums of the containing window, of that window only.
    """
    if period < 1:
        raise AssertionError(f'the oracle needs a positive period, got {period!r}')
    columns = [[float(value) for value in column] for column in (high, low, close, volume)]
    if len({len(column) for column in columns}) != 1:
        raise AssertionError('the oracle needs four columns of equal length')
    result = []
    for index in range(len(columns[0])):
        if index < period - 1:
            result.append(math.nan)
            continue
        window = [column[index - period + 1:index + 1] for column in columns]
        result.append(cmf_window(*window))
    return np.array(result, dtype=np.float64)


def oracle_of(columns, period):
    """``cmf_oracle`` over a ``{high, low, close, volume}`` mapping."""
    return cmf_oracle(columns['high'], columns['low'], columns['close'], columns['volume'],
                      period)


def unweighted_mean_oracle(columns, period):
    """A wrong answer for CMF: the plain mean of k, ignoring the volumes. Control only."""
    coefficients = [bar_coefficient(*bar) for bar in
                    zip(columns['high'], columns['low'], columns['close'])]
    return np.array([math.nan if index < period - 1 else
                     math.fsum(coefficients[index - period + 1:index + 1]) / period
                     for index in range(len(coefficients))])


def flat_volume_dropped_oracle(columns, period):
    """A wrong answer for CMF: a flat bar stays in the window but its volume leaves the
    denominator. Contract risk, used as a control only."""
    result = [math.nan] * len(columns['high'])
    for index in range(period - 1, len(columns['high'])):
        rows = zip(columns['high'][index - period + 1:index + 1],
                   columns['low'][index - period + 1:index + 1],
                   columns['close'][index - period + 1:index + 1],
                   columns['volume'][index - period + 1:index + 1])
        rows = list(rows)
        sum_flow = math.fsum(bar_flow(*row) for row in rows)
        sum_volume = math.fsum(float(row[3]) for row in rows if float(row[0]) != float(row[1]))
        result[index] = sum_flow / sum_volume if sum_volume > 0 else math.nan
    return np.array(result)


def cumsum_poisoned_oracle(columns, period):
    """A wrong answer for CMF: a rolling cumsum cannot forget a volume the source skipped."""
    flows = np.array([bar_flow(*bar) for bar in
                      zip(columns['high'], columns['low'], columns['close'], columns['volume'])])
    volumes = np.array([float(value) for value in columns['volume']])
    flow_sum = np.cumsum(flows)
    volume_sum = np.cumsum(volumes)
    result = np.full(len(flows), math.nan)
    for index in range(period - 1, len(flows)):
        before = flow_sum[index - period] if index >= period else 0.0
        volume_before = volume_sum[index - period] if index >= period else 0.0
        total = volume_sum[index] - volume_before
        result[index] = (flow_sum[index] - before) / total if total > 0 else math.nan
    return result


# --------------------------------------------------------------------- exact comparison core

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


def tolerance_problems(actual, expected, atol=1e-12):
    """Same structure as vector_problems, for the one vector that is not exact in binary."""
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        return ['nan_mask differs']
    finite = ~np.isnan(expected)
    delta = float(np.abs(actual[finite] - expected[finite]).max()) if finite.any() else 0.0
    return [] if delta <= atol else [f'delta={delta!r} exceeds atol={atol!r}']


def same_values(left, right):
    """array_equal with NaN equal to NaN: a CMF series always carries a warmup of NaN."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def as_vector(values):
    return np.asarray([math.nan if value is None else float(value) for value in values],
                      dtype=np.float64)


# ------------------------------------------------------------------------------ fixture data

def utc(value):
    return np.datetime64(value, 'ms')


def bar_columns(positions, volumes, *, lows=None, spans=None, flat_at=(), nan_volume_at=()):
    """Exact-in-binary OHLCV bars: no bar flow and no window sum needs any rounding.

    ``positions`` is the fraction of the bar range at which the bar closes, so its coefficient is
    exactly ``2*position-1``. ``flat_at`` makes a bar have ``high == low`` while it keeps its
    volume; ``nan_volume_at`` writes a volume the source skipped on a bar with valid prices.
    """
    count = len(positions)
    if len(volumes) != count:
        raise AssertionError('positions and volumes must be equally long')
    lows = [10.0] * count if lows is None else [float(value) for value in lows]
    spans = [4.0] * count if spans is None else [float(value) for value in spans]
    opening, high, low, close = [], [], [], []
    for index, position in enumerate(positions):
        if position not in POSITIONS:
            raise AssertionError(f'position {position!r} is not one of {POSITIONS}')
        base, span = lows[index], spans[index]
        if index in flat_at:
            span = 0.0
        if base <= 0 or base + span <= 0:
            raise AssertionError('a price bar must stay positive')
        low.append(base)
        high.append(base + span)
        close.append(base + position * span)
        opening.append(base + span / 2.0)  # the midpoint always lies inside [low, high]
    volume = [float(value) for value in volumes]
    for index in nan_volume_at:
        volume[index] = math.nan
    return {'open': opening, 'high': high, 'low': low, 'close': close, 'volume': volume}


def frame_of(columns, *, start=START, step=MINUTE):
    length = len(columns['close'])
    return pd.DataFrame({'time': pd.date_range(start, periods=length,
                                               freq=pd.to_timedelta(step)),
                         **{key: np.asarray(values, dtype=np.float64)
                            for key, values in columns.items()}})


def manual_frame(**overrides):
    columns = {'open': [10.] * 6, 'high': list(MANUAL_HIGH), 'low': list(MANUAL_LOW),
               'close': list(MANUAL_CLOSE), 'volume': list(MANUAL_VOLUME)}
    columns.update(overrides)
    return frame_of(columns)


def bars_frame(count=DEFAULT_PERIOD + 12, **kwargs):
    """Deterministic bars whose close position, range and volume all change bar by bar."""
    positions = kwargs.pop('positions', None) or [POSITIONS[index % len(POSITIONS)]
                                                  for index in range(count)]
    volumes = kwargs.pop('volumes', None) or [(index % 9) + 1 for index in range(count)]
    lows = kwargs.pop('lows', None) or [8.0 + 0.5 * (index % 5) for index in range(count)]
    spans = kwargs.pop('spans', None) or [4.0 if index % 3 else 2.0 for index in range(count)]
    return frame_of(bar_columns(positions, volumes, lows=lows, spans=spans, **kwargs))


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


def distinct_frame(count=24):
    """Each bar has its own range, close position and volume, so a wrong column cannot pass."""
    return frame_of(exact_fields(np.arange(count, dtype=np.float64)))


def columns_of(frame_or_columns):
    if isinstance(frame_or_columns, pd.DataFrame):
        return {field: np.asarray(frame_or_columns[field], dtype=np.float64) for field in INPUTS}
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


def assert_cmf(result, columns, period, *, time_axis, label):
    """Bit-exact contract comparison of one CMF series plus its axis, length and parameters."""
    expected = oracle_of(columns, period)
    problems = vector_problems(result.cmf, expected)
    if len(result) != len(expected):
        problems.append(f'length={len(result)} expected {len(expected)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'parameters period={parameters.get("period")!r} expected {period!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def panel_of(metadata):
    """Resolve the drawing panel the same way the plot layout does."""
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, f'expected one chaikin money flow line, got {metadata["layers"]}'
    described = metadata['series']['cmf']
    return lines[0].get('panel') or described.get('scale') or lines[0].get('group') or 'price'


def scale_of(metadata):
    return metadata['series']['cmf']['scale']


def layers_of(metadata, kind, scale):
    return [layer for layer in metadata['layers']
            if layer['kind'] == kind and layer.get('scale') == scale]


def cmf_module():
    """The module behind the public call. Absent on the approved base: that is a RED, not a skip."""
    import importlib

    name = 'live_trading_indicators.indicators_set.CMF'
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as error:
        assert error.name == name, error
        pytest.fail(f'{name}.py is absent: the approved CMF implementation is not in this tree')
    except LTIExceptionIndicatorNotFound as error:
        pytest.fail(f'{name} cannot be imported through the public catalog: {error}')


# --------------------------------------------------------------------------- numpy error state

@pytest.fixture
def caller_error_policy():
    """Set, expose and restore the caller's NumPy error policy.

    A public call that hides its division by moving the *global* policy, or that lets a masked
    division escape, is caught by comparing ``np.geterr()`` against this dict after the call.
    The pool is warmed before the policy is applied, so the arithmetic under test is CMF's own.
    """
    saved = np.geterr()
    policy = {'divide': 'raise', 'over': 'warn', 'under': 'ignore', 'invalid': 'raise'}
    np.seterr(**policy)
    try:
        yield policy
    finally:
        np.seterr(**saved)


def pool_warmed_under_default_policy(frame):
    """Create the pool and read its OHLCV table while NumPy is permissive."""
    pool = offline_pool(frame)
    offline_ohlcv(pool)
    return pool


# ------------------------------------------------------------------ CMF-free controls on base

def test_cache_key_collision_hazard_is_real():
    # The pool cache keys raw keyword arguments, so `True`, `1.0` and `1` are one key until CMF
    # normalizes them. This control shows the CMF validation checks below are reachable.
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('CMF', SYMBOL, timeframe, {'period': 1})
    cache = {warm: 'warmed period=1 result'}
    for alias in (True, 1.0, np.bool_(True), np.int64(1)):
        candidate = key('CMF', SYMBOL, timeframe, {'period': alias})
        assert candidate == warm and hash(candidate) == hash(warm), alias
        assert cache.get(candidate) == 'warmed period=1 result', alias
    assert key('CMF', SYMBOL, timeframe, {'period': 2}) not in cache
    with pytest.raises(TypeError):
        # Without validation an unhashable parameter fails on the internal cache key.
        cache[key('CMF', SYMBOL, timeframe, {'period': [2]})] = 'never'


def test_oracle_reproduces_the_contract_manual_vector():
    columns = manual_frame()
    actual = oracle_of(columns, MANUAL_PERIOD)
    expected = as_vector(MANUAL_EXPECTED)
    assert not vector_problems(actual, expected), actual
    assert np.array_equal(np.isnan(actual), [True, False, False, False, True, False])
    assert actual[3] == 0.0, 'a cancelled window is zero, not NaN'


def test_oracle_flat_bar_keeps_its_volume_in_the_denominator():
    columns = bar_columns([0.5, 1.0], [6.0, 2.0], flat_at=(0,))
    assert bar_coefficient(columns['high'][0], columns['low'][0], columns['close'][0]) == 0.0
    assert bar_flow(columns['high'][1], columns['low'][1], columns['close'][1],
                    columns['volume'][1]) == 2.0
    actual = oracle_of(columns, 2)
    assert math.isnan(actual[0])
    assert actual[1] == 0.25, f'the flat volume left the denominator: {actual[1]!r}'


def test_oracle_zero_volume_bars_and_a_zero_window():
    columns = bar_columns([1.0, 0.0, 0.5, 1.0, 0.0], [4.0, 0.0, 0.0, 8.0, 2.0])
    actual = oracle_of(columns, 2)
    assert actual[1] == 1.0, 'a zero-volume neighbour must not change the ratio'
    assert math.isnan(actual[2]), 'a full window whose volume sum is zero is NaN'
    assert actual[3] == 1.0, 'the first positive volume sum after the gap restarts the series'
    assert actual[4] == 0.6, 'the recovered window keeps weighting the bars by volume'


def test_oracle_nan_volume_poisons_only_the_containing_windows():
    columns = bar_columns([1.0, 0.5, 0.5, 0.0, 0.0, 1.0, 0.5, 1.0], [4.0] * 8, nan_volume_at=(2,))
    actual = oracle_of(columns, 2)
    assert [math.isnan(value) for value in actual] == [True, False, True, True, False, False,
                                                       False, False]
    assert actual[1] == 0.5 and actual[4] == -1.0 and actual[7] == 0.5, actual
    longer = oracle_of(columns, 3)
    assert [math.isnan(value) for value in longer] == [True, True, True, True, True, False, False,
                                                       False]
    assert longer[6] == 0.0, longer


def test_oracle_is_invariant_to_a_positive_volume_scale():
    columns = columns_of(distinct_frame(20))
    base = oracle_of(columns, 5)
    for factor in (0.25, 2.0, 3.0, 8.0):
        scaled = {key: list(values) for key, values in columns.items()}
        scaled['volume'] = [value * factor for value in scaled['volume']]
        assert not vector_problems(oracle_of(scaled, 5), base), f'factor={factor}'


def test_oracle_cancels_opposite_boundaries_to_zero():
    # The second acceptance vector: equal positive volumes, closes on opposite bounds.
    columns = bar_columns([1.0, 0.0], [7.0, 7.0], lows=[10.0, 16.0], spans=[4.0, 2.0])
    actual = oracle_of(columns, 2)
    assert not math.isnan(actual[1]) and actual[1] == 0.0, actual
    assert bar_coefficient(columns['high'][0], columns['low'][0], columns['close'][0]) == 1.0
    assert bar_coefficient(columns['high'][1], columns['low'][1], columns['close'][1]) == -1.0


def test_oracle_coefficient_is_the_close_position():
    columns = bar_columns(list(POSITIONS), [3.0] * len(POSITIONS))
    coefficients = [bar_coefficient(high, low, close) for high, low, close
                    in zip(columns['high'], columns['low'], columns['close'])]
    assert coefficients == list(COEFFICIENTS), coefficients
    assert [2.0 * position - 1.0 for position in POSITIONS] == list(COEFFICIENTS)


@pytest.mark.parametrize('period', [2, 3, 5, 8, 20])
def test_comparison_catches_unweighted_mean_of_coefficients(period):
    # The first documented risk: averaging k without volume weights. period=1 cannot tell the
    # two apart (one bar per window means k*v/v is k), so the control starts at two bars.
    columns = columns_of(bars_frame(26))
    expected = oracle_of(columns, period)
    assert not vector_problems(expected.copy(), expected)
    assert vector_problems(unweighted_mean_oracle(columns, period), expected), \
        f'an unweighted mean passed at period={period}'


def test_one_bar_window_weighting_is_the_coefficient_itself():
    # The period=1 identity the control above cannot show: the bar volume cancels, exactly.
    columns = bar_columns(list(POSITIONS), [3.0, 8.0, 1.0, 16.0, 5.0])
    assert not vector_problems(oracle_of(columns, 1), np.array(COEFFICIENTS))
    assert not vector_problems(unweighted_mean_oracle(columns, 1), np.array(COEFFICIENTS))


@pytest.mark.parametrize('period', [2, 3, 5])
def test_comparison_catches_dropping_a_flat_bar_volume(period):
    # The second documented risk: a flat bar losing its volume in the denominator.
    columns = bar_columns([POSITIONS[index % 5] for index in range(18)],
                          [1.0 + (index % 7) for index in range(18)], flat_at=(2, 9, 13))
    expected = oracle_of(columns, period)
    assert vector_problems(flat_volume_dropped_oracle(columns, period), expected), \
        f'a dropped flat volume passed at period={period}'


@pytest.mark.parametrize('wrong_value', [0.0, math.inf, -math.inf])
def test_comparison_catches_a_zero_volume_window_becoming_a_number(wrong_value):
    # The third documented risk: dividing by the volume sum without a mask.
    columns = bar_columns([1.0, 0.0, 0.5, 0.5], [4.0, 4.0, 0.0, 0.0])
    expected = oracle_of(columns, 2)
    assert expected[1] == 0.0 and expected[2] == -1.0, expected
    assert math.isnan(expected[3]), 'the fixture must contain a full zero volume window'
    broken = expected.copy()
    broken[3] = wrong_value
    assert vector_problems(broken, expected), f'a zero volume window returned {wrong_value!r}'


@pytest.mark.parametrize('period', [2, 3])
def test_comparison_catches_nan_volume_poisoning_of_later_windows(period):
    # A cumsum based implementation cannot forget a skipped bar once it leaves the window.
    columns = bar_columns([1.0, 0.5, 0.5, 0.5, 0.0, 0.0, 1.0, 0.5], [4.0] * 8, nan_volume_at=(2,))
    expected = oracle_of(columns, period)
    assert np.isfinite(expected[-1]), 'the window after the gap must be finite'
    assert vector_problems(cumsum_poisoned_oracle(columns, period), expected), \
        'a skipped volume poisoned every later window and the comparison did not notice'


def test_comparison_catches_percent_units():
    columns = columns_of(bars_frame(24))
    expected = oracle_of(columns, 4)
    assert np.nanmax(np.abs(expected)) <= 1.0, 'the oracle itself must stay a fraction'
    assert vector_problems(100.0 * expected, expected), 'percent units were not detected'


@pytest.mark.parametrize('wrong_period', [4, 6])
def test_comparison_catches_an_off_by_one_window(wrong_period):
    columns = columns_of(bars_frame(24))
    expected = oracle_of(columns, 5)
    assert vector_problems(oracle_of(columns, wrong_period), expected), \
        f'a window of {wrong_period} bars passed as a window of 5'


def test_comparison_catches_warmup_reset_on_a_slice():
    columns = columns_of(bars_frame(20))
    full = oracle_of(columns, 4)
    assert not vector_problems(full[6:], full[6:])
    reset = full[6:].copy()
    reset[:3] = np.nan  # an implementation that forgot the history before the slice
    problems = vector_problems(reset, full[6:])
    assert problems and 'nan_mask' in problems[0], problems


def test_comparison_catches_dtype_and_shape_changes():
    expected = oracle_of(columns_of(bars_frame(12)), 3)
    assert vector_problems(expected.astype(np.float32), expected)
    assert vector_problems(expected[:-1], expected)
    assert vector_problems(expected.tolist(), expected)
    assert not vector_problems(expected.copy(), expected)


def test_comparison_catches_a_reversed_sign():
    # ((close-low)-(high-close)) and its negation differ on every asymmetric window.
    expected = oracle_of(columns_of(bars_frame(20)), 4)
    assert np.nanmax(np.abs(expected)) > 0.0, 'the fixture needs an asymmetric window'
    assert vector_problems(-expected, expected), 'the coefficient sign is not checked'


def test_comparison_catches_a_single_column_shortcut():
    # An implementation that reuses one column in place of another must be visible to the oracle.
    columns = columns_of(distinct_frame(24))
    expected = oracle_of(columns, 3)
    donors = {'high': 'low', 'low': 'high', 'close': 'high', 'volume': 'close'}
    assert set(donors) == set(INPUTS)
    for field, donor in donors.items():
        assert not np.array_equal(columns[field], columns[donor]), f'{field} == {donor}'
        shortcut = {key: (columns[donor] if key == field else values)
                    for key, values in columns.items()}
        assert vector_problems(oracle_of(shortcut, 3), expected), \
            f'using {donor} instead of {field} is invisible to the oracle'


def test_fixtures_are_valid_ohlcv():
    for frame in (bars_frame(24), distinct_frame(24), manual_frame()):
        opening = np.asarray(frame['open'], dtype=np.float64)
        high = np.asarray(frame['high'], dtype=np.float64)
        low = np.asarray(frame['low'], dtype=np.float64)
        close = np.asarray(frame['close'], dtype=np.float64)
        volume = np.asarray(frame['volume'], dtype=np.float64)
        assert np.all(high >= np.maximum(opening, close))
        assert np.all(low <= np.minimum(opening, close))
        assert np.all(low > 0) and np.all(volume >= 0)
        assert np.isfinite(np.vstack((opening, high, low, close, volume))).all()


def test_oracle_reads_high_low_close_volume_and_ignores_open():
    columns = columns_of(distinct_frame(24))
    base = oracle_of(columns, 3)
    for field, direction in (('high', 1.0), ('low', -1.0), ('volume', 2.0)):
        changed = {key: list(values) for key, values in columns.items()}
        changed[field] = [value + direction for value in changed[field]]
        assert vector_problems(oracle_of(changed, 3), base), f'{field} does not reach the oracle'
    shifted = {key: list(values) for key, values in columns.items()}
    shifted['close'] = [low + 0.5 * (high - low) for high, low in zip(columns['high'],
                                                                      columns['low'])]
    assert vector_problems(oracle_of(shifted, 3), base), 'the close position does not matter'


def test_positive_control_existing_paths_and_oracles_agree():
    # Pool, offline call and the oracle harness work on the base: a CMF failure is about CMF.
    frame = bars_frame(24)
    pool = offline_pool(frame)
    close = np.asarray(frame['close'], dtype=np.float64)
    sma = pool.SMA(period=3, value='close').sma
    expected_sma = [math.nan if index < 2 else math.fsum(close[index - 2:index + 1]) / 3.0
                    for index in range(len(close))]
    assert not tolerance_problems(np.asarray(sma, dtype=np.float64), np.asarray(expected_sma))


def test_accepted_adl_shares_the_flow_definition():
    # The contract defines the flat bar rule "as in ADL", and ADL accumulates the same flow.
    saved = np.geterr()
    frame = bars_frame(40)
    try:
        adl = np.asarray(offline_pool(frame).ADL().adl, dtype=np.float64)
    finally:
        np.seterr(**saved)
    columns = columns_of(frame)
    flows = [bar_flow(*row) for row in zip(columns['high'], columns['low'], columns['close'],
                                          columns['volume'])]
    assert not tolerance_problems(adl, np.cumsum(np.asarray(flows)), atol=1e-9)


def test_adl_flow_definition_agrees_with_the_cmf_numerator_on_windows():
    # Same flow, another accepted implementation: window sums taken from ADL differences.
    saved = np.geterr()
    frame = bars_frame(36)
    columns = columns_of(frame)
    try:
        adl = np.asarray(offline_pool(frame).ADL().adl, dtype=np.float64)
    finally:
        np.seterr(**saved)
    period = 5
    volumes = columns['volume']
    for index in range(period - 1, len(adl)):
        start = index - period + 1
        numerator = adl[index] - (adl[start - 1] if start else 0.0)
        denominator = math.fsum(volumes[start:index + 1])
        hand = cmf_window(columns['high'][start:index + 1], columns['low'][start:index + 1],
                          columns['close'][start:index + 1], volumes[start:index + 1])
        assert abs(numerator / denominator - hand) <= 1e-12, index


# ------------------------------------------------------------------- CMF on an offline frame

@pytest.mark.parametrize('period', [2, 3, 4, 6])
def test_manual_contract_vector(period):
    frame = manual_frame()
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)

    result = pool.CMF(period=period)
    columns = columns_of(frame)
    expected = (as_vector(MANUAL_EXPECTED) if period == MANUAL_PERIOD else oracle_of(columns,
                                                                                      period))
    problems = vector_problems(result.cmf, expected)
    if len(result) != 6:
        problems.append(f'length={len(result)} expected 6')
    if result.cmf.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.cmf.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'parameters={parameters}')
    assert not problems, f'period={period}: ' + '; '.join(problems)

    # The source table survives the call, and CMF read exactly high, low, close and volume.
    pd.testing.assert_frame_equal(frame, untouched)
    ohlcv = offline_ohlcv(pool)
    for field in INPUTS:
        assert np.array_equal(column_of(ohlcv, field),
                              np.asarray(frame[field], dtype=np.float64)), field


def test_manual_case_is_a_fraction_and_never_a_percent():
    result = offline_pool(manual_frame()).CMF(period=MANUAL_PERIOD)
    values = np.asarray(result.cmf, dtype=np.float64)
    assert values[1] == 0.5, f'a percent series would say {values[1] * 100.0!r}'
    finite = values[~np.isnan(values)]
    assert np.all(np.abs(finite) <= 1.0), values


def test_cancellation_on_opposite_boundaries_is_exactly_zero():
    # Two bars, equal positive volumes, closes on the opposite bounds of their own ranges.
    columns = bar_columns([1.0, 0.0], [7.0, 7.0], lows=[10.0, 16.0], spans=[4.0, 2.0])
    frame = frame_of(columns)
    values = np.asarray(offline_pool(frame).CMF(period=2).cmf, dtype=np.float64)
    assert math.isnan(values[0]) and values[1] == 0.0, values
    assert not math.isnan(oracle_of(columns, 2)[1]), 'the oracle must agree that this cancels'


def test_period_one_is_the_bar_coefficient():
    count = 14
    columns = bar_columns([POSITIONS[index % 5] for index in range(count)],
                          [2.0 ** (index % 4) for index in range(count)])
    frame = frame_of(columns)
    result = offline_pool(frame).CMF(period=1)
    assert_cmf(result, columns, 1, time_axis=time_of(frame), label='period=1')
    for index in range(count):
        coefficient = bar_coefficient(columns['high'][index], columns['low'][index],
                                      columns['close'][index])
        assert result.cmf[index] == coefficient, f'bar {index}: {result.cmf[index]!r}'


def test_close_at_top_bottom_and_middle_of_the_range():
    columns = bar_columns(list(POSITIONS), [5.0] * 5)
    values = np.asarray(offline_pool(frame_of(columns)).CMF(period=1).cmf, dtype=np.float64)
    assert list(values) == list(COEFFICIENTS), values


def test_zero_volume_bars_and_a_fully_zero_window():
    columns = bar_columns([1.0, 0.0, 0.5, 1.0, 0.0], [4.0, 0.0, 0.0, 8.0, 2.0])
    frame = frame_of(columns)
    result = offline_pool(frame).CMF(period=2)
    assert_cmf(result, columns, 2, time_axis=time_of(frame), label='zero volumes')
    values = np.asarray(result.cmf, dtype=np.float64)
    assert values[1] == 1.0, 'a zero-volume neighbour must not change the ratio'
    assert math.isnan(values[2]), 'a full window with a zero volume sum is NaN'
    assert values[3] == 1.0, 'the first positive volume sum after the gap restarts the series'
    assert values[4] == 0.6, 'the restarted window still weights the bars by volume'


def test_flat_bar_volume_stays_in_the_denominator():
    columns = bar_columns([0.5, 1.0, 1.0], [6.0, 2.0, 2.0], flat_at=(0,))
    frame = frame_of(columns)
    result = offline_pool(frame).CMF(period=2)
    assert_cmf(result, columns, 2, time_axis=time_of(frame), label='flat bar volume')
    values = np.asarray(result.cmf, dtype=np.float64)
    assert math.isnan(values[0])
    assert values[1] == 0.25, f'a dropped flat volume gives 1.0, got {values[1]!r}'
    assert values[2] == 1.0


def test_flat_bar_with_volume_and_cancelled_flows_is_zero():
    columns = bar_columns([1.0, 0.5, 0.0], [3.0, 9.0, 3.0], flat_at=(1,))
    frame = frame_of(columns)
    result = offline_pool(frame).CMF(period=3)
    assert_cmf(result, columns, 3, time_axis=time_of(frame), label='flat middle bar')
    assert np.asarray(result.cmf, dtype=np.float64)[2] == 0.0


def test_heavier_volume_pulls_the_result_to_its_own_side():
    light = bar_columns([0.0, 1.0], [2.0, 6.0])
    heavy = bar_columns([0.0, 1.0], [6.0, 2.0])
    first = np.asarray(offline_pool(frame_of(light)).CMF(period=2).cmf, dtype=np.float64)
    second = np.asarray(offline_pool(frame_of(heavy)).CMF(period=2).cmf, dtype=np.float64)
    assert first[1] == 0.5, first
    assert second[1] == -0.5, second
    assert vector_problems(first, second), 'volumes do not weight the coefficient'


def test_old_bar_leaves_the_window_on_the_next_bar():
    columns = bar_columns([0.0, 1.0, 1.0, 1.0], [30.0, 10.0, 10.0, 10.0])
    values = np.asarray(offline_pool(frame_of(columns)).CMF(period=2).cmf, dtype=np.float64)
    assert math.isnan(values[0])
    assert values[1] == -0.5, values
    assert values[2] == 1.0 and values[3] == 1.0, 'the oldest bar must leave the window'


@pytest.mark.parametrize('count, period, finite', [
    pytest.param(19, 20, 0, id='one-bar-short'),
    pytest.param(20, 20, 1, id='exact-period'),
    pytest.param(21, 20, 2, id='two-full-windows'),
])
def test_window_reaches_its_first_full_size_exactly_once(count, period, finite):
    columns = bar_columns([POSITIONS[index % 5] for index in range(count)],
                          [1.0 + (index % 7) for index in range(count)])
    frame = frame_of(columns)
    result = offline_pool(frame).CMF(period=period)
    assert_cmf(result, columns, period, time_axis=time_of(frame),
               label=f'n={count} period={period}')
    values = np.asarray(result.cmf, dtype=np.float64)
    assert int(np.isfinite(values).sum()) == finite, values
    if finite:
        assert int(np.flatnonzero(np.isfinite(values))[0]) == period - 1, values


def test_period_longer_than_history_is_all_nan_with_full_metadata():
    frame = bars_frame(6)
    result = offline_pool(frame).CMF(period=9)
    assert result.cmf.shape == (6,), result.cmf.shape
    assert result.cmf.dtype == np.dtype('float64')
    assert np.isnan(result.cmf).all()
    assert np.array_equal(time_of(result), time_of(frame))
    assert dict(result.parameters or {}).get('period') == 9


def test_default_period_is_twenty():
    frame = bars_frame(DEFAULT_PERIOD + 8)
    pool = offline_pool(frame)
    default = pool.CMF()
    assert_cmf(default, columns_of(frame), DEFAULT_PERIOD, time_axis=time_of(frame),
               label='defaults')
    assert int(np.flatnonzero(np.isfinite(default.cmf))[0]) == DEFAULT_PERIOD - 1
    assert not vector_problems(default.cmf, pool.CMF(period=DEFAULT_PERIOD).cmf)
    assert 'CMF(period=20)' in str(lti.help(2)), 'the documented default is not 20'


def test_all_four_inputs_are_used_and_open_is_not():
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    period = 3
    reference = pool.CMF(period=period).cmf
    assert_cmf(pool.CMF(period=period), columns_of(frame), period, time_axis=time_of(frame),
               label='all four inputs')

    shifted = frame.copy(deep=True)
    shifted['open'] = np.minimum(np.asarray(frame['low'], dtype=np.float64) + 0.125,
                                 np.asarray(frame['close'], dtype=np.float64))
    assert not vector_problems(offline_pool(shifted).CMF(period=period).cmf, reference), \
        'open must not enter the coefficient'

    for field, transform in (
        ('high', lambda column: column + 1.0),
        ('low', lambda column: column - 1.0),
        ('close', lambda column: np.asarray(column, dtype=np.float64) * 0.0
         + np.asarray(frame['low'], dtype=np.float64)
         + 0.5 * (np.asarray(frame['high'], dtype=np.float64)
                  - np.asarray(frame['low'], dtype=np.float64))),
        ('volume', lambda column: np.arange(1.0, len(column) + 1.0)),
    ):
        changed = frame.copy(deep=True)
        changed[field] = transform(np.asarray(frame[field], dtype=np.float64))
        assert np.isfinite(np.asarray(changed[field], dtype=np.float64)).all()
        other = offline_pool(changed).CMF(period=period).cmf
        assert vector_problems(other, reference), f'{field} does not reach the calculation'


def test_cmf_has_no_value_parameter():
    # The contract fixes the call as CMF(period=20): there is no field selector and no switch.
    parameters = inspect.signature(cmf_module().get_indicator_out).parameters
    assert 'value' not in parameters, f'an unexpected parameter appeared: {sorted(parameters)}'
    with pytest.raises(TypeError):
        offline_pool(distinct_frame(20)).CMF(period=3, value='close')


def test_volume_scaling_invariance_on_exact_bars():
    frame = distinct_frame(26)
    pool = offline_pool(frame)
    base = pool.CMF(period=5).cmf
    for factor in (0.25, 2.0, 3.0, 8.0):
        scaled = frame.copy(deep=True)
        scaled['volume'] = np.asarray(frame['volume'], dtype=np.float64) * factor
        assert not vector_problems(offline_pool(scaled).CMF(period=5).cmf, base), f'x{factor}'
    uneven = frame.copy(deep=True)
    uneven['volume'] = np.asarray(frame['volume'], dtype=np.float64) \
        * np.where(np.arange(len(frame)) < len(frame) - 2, 3.0, 1.0)
    assert vector_problems(offline_pool(uneven).CMF(period=5).cmf, base), \
        'a per-bar volume change left the ratio untouched'


def test_only_the_window_of_a_changed_bar_reacts():
    frame = distinct_frame(26)
    before = offline_pool(frame).CMF(period=4).cmf.copy()
    changed = frame.copy(deep=True)
    changed.loc[len(frame) - 1, ['high', 'low', 'close']] = np.asarray(
        frame['close'], dtype=np.float64)[-1] + 6.0
    after = offline_pool(changed).CMF(period=4).cmf
    assert vector_problems(before, after), 'the last bar had no effect at all'
    assert not vector_problems(before[:-1], after[:-1]), 'a window leaked backwards'


@pytest.mark.parametrize('period', [1, 2, 3, 5, 7, 12, 20])
def test_matches_the_scalar_oracle_on_every_window(period):
    frame = distinct_frame(30)
    result = offline_pool(frame).CMF(period=period)
    assert_cmf(result, columns_of(frame), period, time_axis=time_of(frame),
               label=f'distinct period={period}')


@pytest.mark.parametrize('index, period', [
    pytest.param(5, 2, id='gap-in-a-two-bar-window'),
    pytest.param(6, 3, id='gap-in-a-three-bar-window'),
    pytest.param(9, 4, id='gap-in-a-four-bar-window'),
])
def test_a_skipped_volume_makes_only_containing_windows_nan(index, period):
    # Verified on the base: LTI passes a volume the source skipped through the OHLCV table
    # unchanged, so the public path can carry it. The contract wants NaN for the windows that
    # contain it and recovery once the gap has left the window.
    count = 14
    columns = bar_columns([POSITIONS[position % 5] for position in range(count)],
                          [4.0] * count, nan_volume_at=(index,))
    frame = frame_of(columns)
    pool = offline_pool(frame)
    assert math.isnan(column_of(offline_ohlcv(pool), 'volume')[index]), \
        'the OHLCV table normalized the skipped volume away'
    result = pool.CMF(period=period)
    assert_cmf(result, columns, period, time_axis=time_of(frame),
               label=f'skipped volume at {index} period={period}')
    values = np.asarray(result.cmf, dtype=np.float64)
    full = range(period - 1, count)
    inside = [position for position in full if position - period + 1 <= index <= position]
    after = [position for position in full if position < index]
    later = [position for position in full if position - period + 1 > index]
    assert inside and after and later, 'the fixture needs a full window on both sides of the gap'
    assert all(math.isnan(values[position]) for position in inside), values
    assert all(np.isfinite(values[position]) for position in after + later), \
        f'a skipped volume reached a window that does not contain it: {values}'


def test_a_restored_empty_bar_is_a_flat_bar_that_keeps_its_volume():
    columns = bar_columns([1.0, 0.5, 0.5, 0.0, 1.0], [4.0, 6.0, 6.0, 6.0, 4.0])
    frame = frame_of(columns)
    frame.loc[2, ['open', 'high', 'low', 'close']] = np.nan
    pool = offline_pool(frame)  # restore_empty_bars defaults to True
    ohlcv = offline_ohlcv(pool)
    table = table_columns(ohlcv)
    assert np.isfinite(table['close'][2]), 'the empty bar must be restored before CMF'
    assert table['high'][2] == table['low'][2], 'a restored bar is a flat bar'
    assert table['volume'][2] == 6.0, 'restoring prices must not delete the stored volume'
    result = pool.CMF(period=2)
    assert_cmf(result, table, 2, time_axis=ohlcv.time, label='after OHLCV restore')
    assert np.isfinite(np.asarray(result.cmf, dtype=np.float64)[2]), \
        'a restored flat bar keeps a positive volume sum'


def test_a_gap_in_the_prices_reaches_cmf_when_restore_is_off():
    columns = bar_columns([1.0, 0.5, 0.5, 0.0, 1.0], [4.0, 6.0, 0.0, 6.0, 4.0])
    frame = frame_of(columns)
    frame.loc[2, ['open', 'high', 'low', 'close']] = np.nan
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    table = table_columns(ohlcv)
    assert math.isnan(table['close'][2]), 'the controlled gap must survive without restore'
    result = pool.CMF(period=2)
    assert_cmf(result, table, 2, time_axis=ohlcv.time, label='gap without restore')
    values = np.asarray(result.cmf, dtype=np.float64)
    assert math.isnan(values[2]) and math.isnan(values[3]), values
    assert np.isfinite(values[4]), 'the window must recover once the gap has left it'


def test_non_dyadic_series_matches_the_oracle_within_tolerance():
    index = np.arange(34, dtype=np.float64)
    lows = 9.0 + 0.1 * (index % 7)
    highs = lows + 1.0 + 0.3 * np.sin(index) ** 2
    closes = lows + (highs - lows) * (0.5 + 0.25 * np.cos(index))
    volumes = 3.0 + 1.7 * np.abs(np.sin(index / 3.0))
    frame = pd.DataFrame({'time': pd.date_range(START, periods=len(index),
                                                freq=pd.to_timedelta(MINUTE)),
                          'open': (lows + highs) / 2.0, 'high': highs, 'low': lows,
                          'close': closes, 'volume': volumes})
    columns = columns_of(frame)
    result = offline_pool(frame).CMF(period=6)
    expected = oracle_of(columns, 6)
    assert np.array_equal(np.isnan(result.cmf), np.isnan(expected)), 'nan_mask differs'
    assert not tolerance_problems(result.cmf, expected), 'non-dyadic series differs from the oracle'
    assert np.all(np.abs(result.cmf[~np.isnan(result.cmf)]) <= 1.0)


# ------------------------------------------------------------- history, slicing and the cache

def test_subrange_uses_pool_history_before_its_begin():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    period = 4
    oracle_full = oracle_of(columns, period)
    full = pool.CMF(period=period)

    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = pool.CMF(begin, period=period)
    problems = vector_problems(sliced.cmf, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    parameters = dict(sliced.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'slice parameters={parameters}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert np.isfinite(sliced.cmf[0]), 'the warmup must come from the history before the slice'
    assert not vector_problems(sliced.cmf, full.cmf[10:])

    later = pool.CMF(frame.time.iloc[22].to_datetime64().astype('datetime64[ms]'), period=period)
    assert not vector_problems(later.cmf, oracle_full[22:]), 'a later subrange differs'
    assert np.isfinite(later.cmf[0])


def test_first_slice_value_equals_a_hand_window_over_the_pool_history():
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    period, begin_index = 5, 17
    sliced = pool.CMF(frame.time.iloc[begin_index].to_datetime64().astype('datetime64[ms]'),
                      period=period)
    window = {key: values[begin_index - period + 1:begin_index + 1]
              for key, values in columns.items()}
    hand = cmf_window(window['high'], window['low'], window['close'], window['volume'])
    assert sliced.cmf[0] == hand, f'{sliced.cmf[0]!r} != {hand!r}'


def test_slice_and_copy_keep_the_series_and_metadata():
    frame = distinct_frame(26)
    result = offline_pool(frame).CMF(period=4)
    expected = oracle_of(columns_of(frame), 4)
    for name, view in (('head', result[:6]), ('tail', result[8:]), ('copy', result.copy())):
        assert not vector_problems(view.cmf, expected[:6] if name == 'head'
                                   else expected[8:] if name == 'tail' else expected), name
        assert list(view.drawing_metadata()['series']) == ['cmf'], name
    assert not vector_problems(result[4:9].cmf, expected[4:9])


def test_repeated_calls_with_different_periods_on_one_pool():
    frame = distinct_frame(26)
    pool = offline_pool(frame)
    axis, columns = time_of(frame), columns_of(frame)
    seen = {}
    for period in (1, 2, 5, 20, 2):
        result = pool.CMF(period=period)
        assert_cmf(result, columns, period, time_axis=axis, label=f'repeat period={period}')
        seen[period] = result.cmf.copy()
    for first, second in itertools.combinations(seen, 2):
        assert vector_problems(seen[first], seen[second]), \
            f'periods {first} and {second} returned one series'
    assert not vector_problems(pool.CMF(period=2).cmf, seen[2])


def test_numpy_integer_period_is_accepted():
    frame = bars_frame(20)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    reference = pool.CMF(period=3).cmf
    for numpy_period in (np.int64(3), np.int16(3), np.uint64(3), np.uint32(3)):
        result = pool.CMF(period=numpy_period)
        assert_cmf(result, columns, 3, time_axis=time_of(frame),
                   label=f'numpy period {type(numpy_period).__name__}')
        assert not vector_problems(result.cmf, reference)
        assert type(result.parameters['period']) is int


@pytest.mark.parametrize('period', [
    pytest.param(2**64, id='python-int-beyond-uint64'),
    pytest.param(10**40, id='python-int-huge'),
    pytest.param(np.uint64(2**64 - 1), id='numpy-uint64-max'),
])
def test_huge_valid_period_does_not_overflow_and_keeps_metadata(period):
    frame = bars_frame(12)
    pool = offline_pool(frame)
    columns = columns_of(frame)
    warm = pool.CMF(period=2).cmf.copy()
    result = pool.CMF(period=period)
    assert result.cmf.shape == (12,), result.cmf.shape
    assert result.cmf.dtype == np.dtype('float64')
    assert np.isnan(result.cmf).all(), 'no window of that size can be full'
    assert type(result.parameters['period']) is int
    assert result.parameters['period'] == int(period)
    assert np.array_equal(time_of(result), time_of(frame))
    # The warm request must still answer unchanged after the huge one went through the cache.
    assert not vector_problems(pool.CMF(period=2).cmf, warm)
    assert not vector_problems(pool.CMF(period=2).cmf, oracle_of(columns, 2))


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


def _warmed_pool():
    frame = bars_frame(20)
    pool = offline_pool(frame)
    warm = pool.CMF(period=2)
    return pool, frame, warm


@pytest.mark.parametrize('period', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(period):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.CMF(period=period)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    # A rejected call must not reuse, and must not damage, the warmed result.
    after = pool.CMF(period=2)
    assert not vector_problems(after.cmf, warm.cmf)
    assert not vector_problems(after.cmf, oracle_of(columns_of(frame), 2))


def test_invalid_alias_never_returns_a_cached_answer():
    pool, frame, warm = _warmed_pool()
    columns = columns_of(frame)
    for alias in (True, 1.0, np.bool_(True), 0, -1, '2'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CMF(period=alias)
    five = pool.CMF(period=5)
    assert not vector_problems(five.cmf, oracle_of(columns, 5))
    assert vector_problems(five.cmf, warm.cmf), 'period=5 silently returned the period=2 cache'


def test_unhashable_period_is_rejected_before_normalization_and_cache(monkeypatch):
    class Period(int):
        __hash__ = None

    pool, frame, warm = _warmed_pool()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('unhashable period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CMF(period=Period(2))
    assert not vector_problems(pool.CMF(period=2).cmf, warm.cmf)


def test_a_rejected_call_leaves_the_series_and_the_error_policy_untouched():
    frame = bars_frame(20)
    pool = pool_warmed_under_default_policy(frame)
    warm = pool.CMF(period=2).cmf.copy()
    errors = np.geterr()
    try:
        np.seterr(divide='raise', invalid='raise')
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CMF(period=0)
        assert np.geterr() == {**errors, 'divide': 'raise', 'invalid': 'raise'}, \
            'a rejected call changed the caller error policy'
        assert not vector_problems(pool.CMF(period=2).cmf, warm)
    finally:
        np.seterr(**errors)


# ----------------------------------------------------------------- the caller's NumPy policy

def test_numpy_error_policy_survives_a_normal_call(caller_error_policy):
    # Flat bars (0/0) and a full zero volume window (0/0) must be masked, not silenced globally.
    columns = bar_columns([1.0, 0.5, 0.5, 0.0, 1.0], [4.0, 3.0, 0.0, 0.0, 8.0], flat_at=(1,))
    frame = frame_of(columns)
    pool = pool_warmed_under_default_policy(frame)
    result = pool.CMF(period=2)
    assert_cmf(result, columns, 2, time_axis=time_of(frame), label='caller policy raise')
    assert np.geterr() == caller_error_policy, 'the public call moved the global NumPy policy'


def test_numpy_error_policy_survives_a_rejected_call(caller_error_policy):
    pool = pool_warmed_under_default_policy(bars_frame(12))
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.CMF(period=-1)
    assert np.geterr() == caller_error_policy


def test_numpy_error_policy_survives_an_empty_volume_window(caller_error_policy):
    columns = bar_columns([0.5, 0.5, 0.0, 1.0], [0.0, 0.0, 5.0, 5.0])
    pool = pool_warmed_under_default_policy(frame_of(columns))
    result = pool.CMF(period=2)
    assert math.isnan(np.asarray(result.cmf, dtype=np.float64)[1]), \
        'a zero volume window must be NaN even while NumPy raises'
    assert np.geterr() == caller_error_policy


def test_numpy_error_policy_survives_a_skipped_volume(caller_error_policy):
    columns = bar_columns([1.0, 0.5, 0.0, 1.0], [4.0, 4.0, 4.0, 4.0], nan_volume_at=(1,))
    frame = frame_of(columns)
    pool = pool_warmed_under_default_policy(frame)
    result = pool.CMF(period=2)
    assert_cmf(result, columns, 2, time_axis=time_of(frame),
               label='caller policy with a skipped volume')
    assert np.geterr() == caller_error_policy


# ------------------------------------------------------------- declaration, metadata and plot

def test_drawing_declares_one_cmf_series_derived_from_the_declaration():
    module = cmf_module()
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'cmf', \
        module.OUTPUT_SERIES

    result = offline_pool(distinct_frame(20)).CMF(period=3)
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['cmf'], metadata['series']
    described = metadata['series']['cmf']
    assert described['unit'] not in (None, 'price', 'volume'), \
        f'money flow is a fraction, not {described["unit"]!r}'
    assert described['scale'] not in (None, 'price', 'volume'), described
    assert described['range'] == [-1.0, 1.0], f'the scale must be -1..+1, got {described["range"]}'
    assert panel_of(metadata) not in (None, 'price', 'volume'), \
        'CMF must not share the price or volume panel'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['cmf'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'cmf'}, numeric


def test_declaration_puts_the_line_on_its_own_scale_with_a_zero_level():
    metadata = offline_pool(distinct_frame(20)).CMF(period=3).drawing_metadata()
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1 and lines[0]['field'] == 'cmf', metadata['layers']
    scale = scale_of(metadata)

    limits = layers_of(metadata, 'axis_limits', scale)
    assert len(limits) == 1, f'expected axis limits on scale {scale!r}: {metadata["layers"]}'
    assert (limits[0]['min'], limits[0]['max']) == (-1, 1), limits[0]

    levels = [layer for layer in layers_of(metadata, 'level', scale) if layer['value'] == 0]
    assert len(levels) == 1, f'expected one zero level on scale {scale!r}: {metadata["layers"]}'


def test_plot_draws_cmf_on_its_own_panel():
    frame = distinct_frame(30)
    # IndicatorData holds its Indicators owner only weakly: keep the pool alive until the
    # figure is closed, otherwise a garbage collection can destroy it before and during plot.
    pool = offline_pool(frame)
    result = pool.CMF(period=3)
    try:
        fig = result.plot()
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'CMF must add a panel of its own'
        holders = [axis for axis in fig.axes[2:] for line in axis.lines
                   if same_values(line.get_ydata(), result.cmf)]
        assert holders, 'the cmf line was not drawn on an extra panel'
        for axis in fig.axes[:2]:
            assert not any(same_values(line.get_ydata(), result.cmf) for line in axis.lines), \
                'cmf overlays the price or volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close('all')
    assert not plt.get_fignums()


def test_plot_agrees_with_metadata_on_limits_and_zero_level():
    frame = distinct_frame(30)
    pool = offline_pool(frame)  # the owner must outlive the figure drawn from its result
    result = pool.CMF(period=3)
    metadata = result.drawing_metadata()
    limits = layers_of(metadata, 'axis_limits', scale_of(metadata))
    assert len(limits) == 1, metadata['layers']
    level_values = [layer['value'] for layer in layers_of(metadata, 'level', scale_of(metadata))]
    assert 0 in level_values, level_values

    try:
        fig = result.plot()
        panels = [axis for axis in fig.axes[2:] for line in axis.lines
                  if same_values(line.get_ydata(), result.cmf)]
        assert len(panels) == 1, f'the cmf line was drawn on {len(panels)} panels'
        panel = panels[0]
        assert panel.get_ylim() == (float(limits[0]['min']), float(limits[0]['max'])), \
            f'plot ylim {panel.get_ylim()} disagrees with metadata {limits[0]}'
        zeros = [line for line in panel.lines
                 if len(line.get_ydata()) == len(result)
                 and np.all(np.asarray(line.get_ydata(), dtype=np.float64) == 0.0)]
        assert zeros, f'the declared zero level was not drawn on the cmf panel'
        for axis in fig.axes[:2]:
            assert not any(len(line.get_ydata()) == len(result)
                           and np.all(np.asarray(line.get_ydata(), dtype=np.float64) == 0.0)
                           for line in axis.lines), 'the zero level leaked onto price or volume'
    finally:
        plt.close('all')
    assert not plt.get_fignums()


def test_plot_saves_a_non_blank_png(tmp_path):
    frame = distinct_frame(40)
    pool = offline_pool(frame)  # the owner must outlive the figure drawn from its result
    result = pool.CMF(period=4)
    try:
        fig = result.plot()
        assert matplotlib.get_backend().lower() == 'agg'
        filename = tmp_path / 'cmf.png'
        fig.savefig(filename)
        assert filename.read_bytes().startswith(b'\x89PNG\r\n\x1a\n')
        assert filename.stat().st_size > 1000
    finally:
        plt.close('all')
    assert not plt.get_fignums()


def test_library_weakref_owner_lifecycle_control():
    # Deterministic control for the weakref owner model (the library keeps the Indicators pool
    # behind a weak reference): a retained owner must survive a full collection and draw, and
    # after the owner is released the documented diagnostic failure must reproduce on every
    # owner-dependent call. This is the model the plot tests above have to respect.
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = pool.CMF(period=3)
    gc.collect()
    try:
        fig = result.plot()
        assert len(fig.axes) >= 3, 'the retained owner must draw after a full gc pass'
    finally:
        plt.close('all')

    del pool
    gc.collect()
    with pytest.raises(LTIException, match='destroyed'):
        result.source_ohlcv()
    try:
        with pytest.raises(LTIException, match='destroyed'):
            result.plot()
    finally:
        plt.close('all')
    assert not plt.get_fignums()


def test_cmf_is_listed_and_documented():
    assert 'CMF' in lti.indicators_list()
    assert 'CMF(' in str(lti.help(2)), 'CMF is missing from the indicator help'


# ------------------------------------------------------------- the real online local data path

BARS_PER_DAY = 1440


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
    database = lti_environment.work / 'cmf-online.sqlite'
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
    """The table LTI produced from SQLite: what CMF is allowed to read."""
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path (adapter -> LTI SQLite -> OHLCV reader): the columns
    # must arrive unchanged before any CMF arithmetic is judged. Green on the base, without CMF.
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
    result = pool.CMF(SYMBOL, '1m', START, START, period=7)
    table = {key: online_table(pool, key) for key in INPUTS}
    problems = vector_problems(result.cmf, oracle_of(table, 7))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != 7:
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must also follow from the adapter rows, not only from LTI's table.
    from_rows = {'high': row_column(rows, 2), 'low': row_column(rows, 3),
                 'close': row_column(rows, 4), 'volume': row_column(rows, 5)}
    assert not vector_problems(result.cmf, oracle_of(from_rows, 7))


def test_online_first_and_last_windows_are_hand_sums(online_pool):
    pool, _, rows = online_pool
    result = pool.CMF(SYMBOL, '1m', START, START, period=DEFAULT_PERIOD)
    values = np.asarray(result.cmf, dtype=np.float64)
    assert math.isnan(values[DEFAULT_PERIOD - 2]), 'the first full window is the first value'
    first = cmf_window(*[row_column(rows, index)[:DEFAULT_PERIOD] for index in (2, 3, 4, 5)])
    assert values[DEFAULT_PERIOD - 1] == first, f'{values[19]!r} != {first!r}'
    last = cmf_window(*[row_column(rows, index)[-DEFAULT_PERIOD:] for index in (2, 3, 4, 5)])
    assert values[-1] == last, f'{values[-1]!r} != {last!r}'
    assert int(np.isfinite(values).sum()) == BARS_PER_DAY - DEFAULT_PERIOD + 1


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    table = {key: online_table(pool, key) for key in INPUTS}
    oracle_full = oracle_of(table, 5)
    full = pool.CMF(SYMBOL, '1m', START, START, period=5)
    sliced = pool.CMF(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                      period=5)
    problems = vector_problems(sliced.cmf, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert np.isfinite(sliced.cmf[0]), 'warmup was reset at the slice boundary'
    assert not vector_problems(sliced.cmf, full.cmf[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    table = {key: online_table(pool, key) for key in INPUTS}
    warm = pool.CMF(SYMBOL, '1m', START, START, period=2)
    assert not vector_problems(warm.cmf, oracle_of(table, 2))
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '2'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.CMF(SYMBOL, '1m', START, START, period=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert not vector_problems(pool.CMF(SYMBOL, '1m', START, START, period=2).cmf, warm.cmf)
    other = pool.CMF(SYMBOL, '1m', START, START, period=11)
    assert not vector_problems(other.cmf, oracle_of(table, 11))
    assert vector_problems(other.cmf, warm.cmf), 'different parameters returned one cache entry'
    numpy_int = pool.CMF(SYMBOL, '1m', START, START, period=np.int64(11))
    assert not vector_problems(numpy_int.cmf, other.cmf)
    assert not vector_problems(pool.CMF(SYMBOL, '1m', START, START, period=2).cmf, warm.cmf)


def test_online_huge_period_is_all_nan_and_the_warm_answer_stays(online_pool):
    pool, _, _ = online_pool
    warm = pool.CMF(SYMBOL, '1m', START, START, period=3).cmf.copy()
    result = pool.CMF(SYMBOL, '1m', START, START, period=2**80)
    assert len(result) == BARS_PER_DAY
    assert np.isnan(result.cmf).all(), 'a period beyond the history has no full window'
    assert type(result.parameters['period']) is int and result.parameters['period'] == 2**80
    assert not vector_problems(pool.CMF(SYMBOL, '1m', START, START, period=3).cmf, warm)


@pytest.mark.parametrize('positions,volumes,period,expected', [
    pytest.param([1., 1., 1., 1., 1.], [.1, .2, 0., 0., .1], 2,
                 [math.nan, 1., 1., math.nan, 1.], id='decimal-zero-window'),
    pytest.param([1., 1., 0.], [.1, .2, .2], 2,
                 [math.nan, 1., 0.], id='decimal-exact-cancellation'),
    pytest.param([1., 0., 1.], [1e12, 1e-5, 1e-5], 1,
                 [1., -1., 1.], id='small-positive-after-large'),
])
def test_window_sums_discard_departed_bar_rounding(positions, volumes, period, expected):
    frame = frame_of(bar_columns(positions, volumes))
    pool = offline_pool(frame)
    result = pool.CMF(period=period)
    np.testing.assert_array_equal(offline_ohlcv(pool).volume, volumes)
    np.testing.assert_array_equal(result.time, time_of(frame))
    assert result.cmf.dtype == np.dtype('float64')
    oracle = oracle_of(columns_of(frame), period)
    np.testing.assert_array_equal(oracle, expected)
    np.testing.assert_array_equal(np.isnan(result.cmf), np.isnan(expected))
    np.testing.assert_array_equal(result.cmf, expected)
    np.testing.assert_array_equal(pool.CMF(period=period).cmf, expected)


@pytest.mark.parametrize('period', [2, 3])
@pytest.mark.parametrize('direction', [1., -1.], ids=['positive', 'negative'])
def test_first_representable_window_recovers_after_volume_overflow(period, direction):
    positions = (1. + direction * np.array([1., 1., 0., -1., 1., 1.])) / 2.
    volumes = [1e308, 1e308, math.nan, 1., 2., 3.]
    frame = frame_of(bar_columns(positions, volumes))
    pool = offline_pool(frame)
    result = pool.CMF(period=period)
    np.testing.assert_array_equal(offline_ohlcv(pool).volume, volumes)
    np.testing.assert_array_equal(result.time, time_of(frame))
    assert result.cmf.dtype == np.dtype('float64')
    # Windows ending before this point contain an unknown volume or a sum
    # outside float64. The first known, representable window must recover.
    first = 3 + period - 1
    assert np.isnan(result.cmf[:first]).all()
    table = columns_of(frame)
    for index in range(first, len(frame)):
        window = [table[key][index - period + 1:index + 1] for key in INPUTS]
        assert result.cmf[index] == cmf_window(*window)
    np.testing.assert_array_equal(pool.CMF(period=period).cmf, result.cmf)


@pytest.mark.parametrize('direction', [1., -1., 0.], ids=['upper', 'lower', 'middle'])
def test_finite_window_at_float64_limit_is_independent_of_departed_bar(direction):
    a = 2.0**970
    volumes = [a, math.nextafter(a, 0.), np.finfo(np.float64).max]
    frame = frame_of(bar_columns([(direction + 1.) / 2.] * 3, volumes))
    pool = offline_pool(frame)
    result = pool.CMF(period=2)
    np.testing.assert_array_equal(offline_ohlcv(pool).volume, volumes)
    np.testing.assert_array_equal(result.time, time_of(frame))
    expected = oracle_of(columns_of(frame), 2)
    np.testing.assert_array_equal(expected, [math.nan, direction, direction])
    np.testing.assert_array_equal(result.cmf, expected)
    # Remove the already departed bar from the input, not merely the output.
    # Start the shortened table at midnight as well: this comparison concerns
    # the values in the window, independently of the offline pool's day bounds.
    suffix_frame = frame.iloc[1:].copy()
    suffix_frame['time'] = frame['time'].to_numpy()[:len(suffix_frame)]
    suffix = offline_pool(suffix_frame).CMF(period=2)
    assert suffix.cmf[-1] == result.cmf[-1] == direction
    np.testing.assert_array_equal(pool.CMF(period=2).cmf, expected)
