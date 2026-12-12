"""Independent TASK-039 Standard Deviation (StdDev) checks written from the approved contract only.

Two heterogeneous oracles back every number:

* hand-fixed contract vectors from the specification with an explicit NaN mask;
* an independent pure Python scalar collection of the last ``period`` non-NaN observations
  feeding ``statistics.pstdev`` / ``statistics.stdev`` (exact Fraction arithmetic in the
  standard library), applied field by field and on the full history before a slice is trimmed.

Neither BollingerBands, nor NumPy, nor any vectorized window of the implementation is used
as an expected value. On the approved base the StdDev module does not exist, so every
StdDev-dependent check is RED with ``LTIExceptionIndicatorNotFound`` while the oracle,
fixture and negative-control checks stay GREEN; that split is recorded in the task evidence.

Contract vectors are compared bit-exactly (their means and variances are binary-exact);
general oracle comparisons require an exact NaN mask, dtype and shape, and finite values
inside a documented float64 tolerance, because a two-pass or Welford kernel may differ from
the exact rational result in the last ulp. Catastrophic cancellation is caught separately
by the large-level/small-spread checks.
"""
import itertools
import math
import statistics

import matplotlib
matplotlib.use('Agg', force=True)
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.indicators_set import Indicators
from live_trading_indicators.indicators_set.BollingerBands import calc_std_deviations
from live_trading_indicators.rolling_statistics import calc_std_deviations_skip_nan
from support.source import LocalSource

SYMBOL = 'stddev/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'
SQRT8 = math.sqrt(8.0)

# The verbatim vectors of the approved acceptance criteria.
CLOSE_MANUAL = (10., 14., 14., 10.)
CLOSE_NAN_MANUAL = (10., math.nan, 14., math.nan, 14.)
MANUAL_CASES = (
    pytest.param('close', CLOSE_MANUAL, 2, 0, (None, 2., 0., 2.), id='close-p2-ddof0'),
    pytest.param('close', CLOSE_MANUAL, 2, 1, (None, SQRT8, 0., SQRT8), id='close-p2-ddof1'),
    pytest.param('close', CLOSE_NAN_MANUAL, 2, 0, (None, None, 2., 2., 0.), id='nangap-p2-ddof0'),
    pytest.param('close', CLOSE_NAN_MANUAL, 2, 1, (None, None, SQRT8, SQRT8, 0.), id='nangap-p2-ddof1'),
)

# The five frozen archive cases of the contract check, two datasets, all BollingerBands.
ARCHIVE_BB_CASES = (
    'legacy-d8172b622b0c285b-3730d821be62',
    'legacy-7ec927c77fa7f94c-251861ba56a6',
    'legacy-d66a5b76f02efd45-a1e81f4dc025',
    'legacy-5786c64212b651aa-70ce138aaf68',
    'legacy-7b53fde0b9197310-900359ccd1a8',
)


# ------------------------------------------------------------------------------- oracles

def std_oracle(values, period, ddof):
    """Independent reference: last ``period`` non-NaN observations, then the stdlib.

    Pure Python, no LTI code, no vectorization. A bar with a NaN input keeps the window and
    the answer of the previous known observation (skipping rule); fewer than ``period``
    observations give NaN; the divisor is ``period - ddof``, and ``period == 1`` with
    ``ddof == 1`` divides by zero, so it stays NaN on every bar.
    """
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(len(source)):
        window = []
        for position in range(index, -1, -1):
            value = source[position]
            if value == value:  # zero is an observation, NaN is skipped
                window.append(value)
                if len(window) == period:
                    break
        if len(window) < period or (period == 1 and ddof == 1):
            continue
        result[index] = (statistics.pstdev if ddof == 0 else statistics.stdev)(window)
    return np.array(result, dtype=np.float64)


def legacy_std_oracle(values, period):
    """The BollingerBands rule: the last ``period`` consecutive bars, NaN poisons, /N."""
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(period - 1, len(source)):
        window = source[index - period + 1:index + 1]
        if any(value != value for value in window):
            continue
        result[index] = statistics.pstdev(window)
    return np.array(result, dtype=np.float64)


def naive_two_moment(values, period):
    """The textbook one-pass formula; a known-wrong answer kept as a negative control."""
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(period - 1, len(source)):
        window = source[index - period + 1:index + 1]
        mean = sum(window) / len(window)
        mean_square = sum(value * value for value in window) / len(window)
        result[index] = math.sqrt(max(mean_square - mean * mean, 0.0))
    return np.array(result, dtype=np.float64)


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


# ------------------------------------------------------------------------------ fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def make_frame(closes=None, volumes=None, *, count=None, nan_at=(), factor=1.0):
    """Deterministic valid OHLCV. ``nan_at`` writes controlled empty bars."""
    if closes is None:
        index = np.arange(count, dtype=np.float64)
        closes = (100.0 + ((index * 7) % 23) - 0.5 * index) * factor
    else:
        closes = np.asarray(closes, dtype=np.float64) * factor
    length = closes.size
    if volumes is None:
        volumes = np.arange(1.0, length + 1.0) * factor
    else:
        volumes = np.asarray(volumes, dtype=np.float64) * factor
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': closes - 1.0,
        'high': closes + 3.0,
        'low': np.maximum(closes - 2.0, 0.25),
        'close': closes,
        'volume': volumes,
    })
    for index in nan_at:
        frame.loc[index, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[index, 'volume'] = 0.0
    return frame


def distinct_fields(index):
    """Five OHLCV fields with independent shapes, so a hard-coded column cannot pass as `value`."""
    opening = 50.0 + (index * 5) % 19
    closing = opening + 1.5 + 0.25 * (index % 7)
    return {
        'open': opening,
        'high': np.maximum(opening, closing) + 1.0 + 0.125 * (index % 13),
        'low': np.minimum(opening, closing) - 1.0 - 0.0625 * (index % 7),
        'close': closing,
        'volume': 3.0 + (index * 11) % 29,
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
    """The whole source table through the public OHLCV proxy of an offline pool."""
    return pool.OHLCV.full_data(None, pool.offline_timeframe)


def same_values(left, right):
    """array_equal with NaN equal to NaN: stddev arrays carry a warmup of NaN."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def assert_stddev(result, source_values, period, ddof, *, time_axis, value, label):
    problems = close_problems(result.stddev, std_oracle(source_values, period, ddof))
    if len(result) != len(source_values):
        problems.append(f'length={len(result)} expected {len(source_values)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'parameters period={parameters.get("period")!r} expected {period!r}')
    if parameters.get('ddof') != ddof:
        problems.append(f'parameters ddof={parameters.get("ddof")!r} expected {ddof!r}')
    if parameters.get('value') != value:
        problems.append(f'parameters value={parameters.get("value")!r} expected {value!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def panel_of(metadata):
    """Resolve the drawing panel the same way the plot layout does."""
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, f'expected one stddev line, got {metadata["layers"]}'
    described = metadata['series']['stddev']
    return lines[0].get('panel') or described.get('scale') or lines[0].get('group') or 'price'


def as_list(values):
    return [None if math.isnan(value) else value for value in np.asarray(values, dtype=np.float64)]


# ------------------------------------------------------------------- StdDev-free controls

def test_cache_key_collision_hazard_is_real():
    # The pool cache keys raw keyword arguments, so `True`, `1.0` and `1` are one key until
    # the indicator normalizes them. This control shows the StdDev checks below are reachable.
    key = Indicators.key_from_args
    timeframe = lti.Timeframe.cast('1m')
    warm = key('StdDev', SYMBOL, timeframe, {'period': 1, 'ddof': 0, 'value': 'close'})
    cache = {warm: 'warmed period=1 ddof=0 result'}
    for period_alias in (True, 1.0, np.int64(1)):
        candidate = key('StdDev', SYMBOL, timeframe,
                        {'period': period_alias, 'ddof': 0, 'value': 'close'})
        assert candidate == warm and hash(candidate) == hash(warm)
        assert cache.get(candidate) == 'warmed period=1 ddof=0 result'
    # ddof shares the hazard: 0/False and 1/True/1.0 collapse on the raw key.
    other = key('StdDev', SYMBOL, timeframe, {'period': 2, 'ddof': 0, 'value': 'close'})
    assert key('StdDev', SYMBOL, timeframe, {'period': 2, 'ddof': False, 'value': 'close'}) == other
    assert key('StdDev', SYMBOL, timeframe, {'period': 2, 'ddof': 0.0, 'value': 'close'}) == other
    assert other not in cache
    with pytest.raises(TypeError):
        # Without validation an unhashable parameter fails on the internal cache key.
        cache[key('StdDev', SYMBOL, timeframe, {'period': [2], 'ddof': 0, 'value': 'close'})] = 'never'


def test_scalar_oracle_reproduces_the_contract_vectors():
    """The expected rows exist independently of any implementation and of the stdlib call shape."""
    np.testing.assert_array_equal(std_oracle(CLOSE_MANUAL, 2, 0),
                                  np.array([np.nan, 2., 0., 2.]))
    np.testing.assert_array_equal(std_oracle(CLOSE_MANUAL, 2, 1),
                                  np.array([np.nan, SQRT8, 0., SQRT8]))
    np.testing.assert_array_equal(std_oracle(CLOSE_NAN_MANUAL, 2, 0),
                                  np.array([np.nan, np.nan, 2., 2., 0.]))
    np.testing.assert_array_equal(std_oracle(CLOSE_NAN_MANUAL, 2, 1),
                                  np.array([np.nan, np.nan, SQRT8, SQRT8, 0.]))
    # period=1: zero from the first observation under ddof=0, NaN everywhere under ddof=1.
    np.testing.assert_array_equal(std_oracle(CLOSE_MANUAL, 1, 0), np.zeros(4))
    assert np.all(np.isnan(std_oracle(CLOSE_MANUAL, 1, 1)))
    # Not enough observations: everything NaN, also when NaN bars hide inside the history.
    assert np.all(np.isnan(std_oracle(CLOSE_MANUAL, 5, 0)))
    assert np.all(np.isnan(std_oracle((10., math.nan, 14., math.nan), 3, 0)))
    assert std_oracle((10., math.nan, 14., math.nan), 2, 0)[2:] == pytest.approx(2.0), \
        'with period=2 the two known bars complete the window'
    # A NaN on the current bar after warmup keeps the previous window and answer.
    gap = std_oracle((10., 14., math.nan, 14.), 2, 0)
    assert gap[2] == gap[1] == 2.0 and gap[3] == 0.0


def test_oracle_equals_the_stdlib_on_known_windows():
    """The oracle is exactly statistics.pstdev/stdev over the collected observations."""
    source = np.array([7.0, 0.0, 7.0, 12.5, 7.0, 3.0, 3.0, 3.0, math.nan, 8.0])
    for period in (1, 2, 3, 4, 5):
        for ddof in (0, 1):
            expected = std_oracle(source, period, ddof)
            observations, index = [], len(source) - 1
            for position in range(len(source) - 1, -1, -1):
                value = float(source[position])
                if value == value:
                    observations.append(value)
                if len(observations) == period:
                    break
            if len(observations) == period and not (period == 1 and ddof == 1):
                wanted = (statistics.pstdev if ddof == 0 else statistics.stdev)(observations)
                assert expected[index] == wanted, (period, ddof)
            else:
                assert math.isnan(expected[index]), (period, ddof)


def test_comparison_catches_legacy_poisoning_and_skip_substitution():
    """The two window rules differ exactly where the contract says they must differ."""
    expected_skip = std_oracle(CLOSE_NAN_MANUAL, 2, 0)
    poison = legacy_std_oracle(CLOSE_NAN_MANUAL, 2)
    assert np.all(np.isnan(poison)), 'the BollingerBands rule must stay all-NaN on this input'
    assert vector_problems(poison, expected_skip), 'NaN poisoning was not detected'
    # The skip rule on a gap-free history equals the legacy rule; substitution stays invisible
    # only for that finite case, so the checks below pin the NaN-carrying rows explicitly.
    finite = std_oracle(CLOSE_MANUAL, 2, 0)
    assert not vector_problems(legacy_std_oracle(CLOSE_MANUAL, 2), finite)
    assert vector_problems(std_oracle(CLOSE_NAN_MANUAL, 2, 1), expected_skip)


def test_comparison_catches_warmup_reset_on_a_slice():
    values = make_frame(count=12).close.to_numpy()
    full = std_oracle(values, 3, 0)
    assert not vector_problems(full[4:], full[4:])
    reset = full[4:].copy()
    reset[:2] = np.nan  # an implementation that forgot the history before the slice
    problems = vector_problems(reset, full[4:])
    assert problems and 'nan_mask' in problems[0], problems


def test_comparison_catches_catastrophic_cancellation():
    """The naive two-moment formula must fail where the exact oracle succeeds."""
    big = [100_000_000.0, 100_000_001.5, 100_000_000.25, 99_999_999.75, 100_000_002.0]
    exact = std_oracle(big, 5, 0)
    naive = naive_two_moment(big, 5)
    assert exact[-1] == pytest.approx(statistics.pstdev(big), rel=1e-15)
    assert exact[-1] > 0.0
    assert not math.isclose(naive[-1], exact[-1], rel_tol=1e-3, abs_tol=1e-3), \
        'the control no longer distinguishes the naive formula'
    assert close_problems(naive, exact), 'the naive answer slipped through close_problems'


def test_comparison_catches_dtype_and_shape_changes():
    expected = std_oracle(make_frame(count=8).close.to_numpy(), 2, 0)
    assert vector_problems(expected.astype(np.float32), expected)
    assert vector_problems(expected[:-1], expected)
    assert vector_problems(expected.tolist(), expected)
    assert not vector_problems(expected.copy(), expected)
    assert not close_problems(expected.copy(), expected)


@pytest.mark.parametrize('source', [
    pytest.param(lambda: {field: distinct_frame(24)[field].to_numpy(dtype=np.float64)
                          for field in VALUES}, id='offline-frame'),
    pytest.param(lambda: {value: row_column(minute_rows(), position)
                          for position, value in enumerate(VALUES, start=1)}, id='online-rows'),
])
def test_distinct_fixtures_are_valid_and_their_fields_differ(source):
    columns = source()
    assert np.all(columns['high'] >= np.maximum(columns['open'], columns['close']))
    assert np.all(columns['low'] <= np.minimum(columns['open'], columns['close']))
    assert np.all(columns['low'] > 0) and np.all(columns['volume'] >= 0)
    for period in (2, 4):
        for ddof in (0, 1):
            series = {field: std_oracle(values, period, ddof) for field, values in columns.items()}
            for first, second in itertools.combinations(VALUES, 2):
                assert vector_problems(series[first], series[second]), \
                    f'value {first} and {second} are indistinguishable at period={period} ddof={ddof}'
    # period=1 is the degenerate zero: it is equal for every field by definition of std.
    for ddof in (0, 1):
        for field, values in columns.items():
            single = std_oracle(values, 1, ddof)
            if ddof == 0:
                np.testing.assert_array_equal(single, np.zeros(len(values)))
            else:
                assert np.all(np.isnan(single))


def test_positive_control_existing_paths_and_legacy_helper_agree():
    """Pool, offline call and oracle harness work on the base: a StdDev failure is about StdDev.

    The legacy BollingerBands helper is compared against the stdlib oracle, not against itself:
    its published contract on gap-free history is the same ddof=0 number StdDev must return.
    """
    frame = make_frame(count=20)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    assert not close_problems(calc_std_deviations(close, 3), legacy_std_oracle(close, 3))
    assert not close_problems(calc_std_deviations(close, 3), std_oracle(close, 3, 0))
    bands = pool.BollingerBands(period=3, deviation=2)
    sigma = std_oracle(close, 3, 0)
    width = np.asarray(bands.up_line, dtype=np.float64) - np.asarray(bands.down_line, dtype=np.float64)
    finite = ~np.isnan(sigma)
    np.testing.assert_allclose(width[finite], 4.0 * sigma[finite], rtol=1e-9, atol=1e-9)
    assert np.array_equal(np.isnan(width), np.isnan(sigma))


# ----------------------------------------------------------------- StdDev manual vectors

@pytest.mark.parametrize('field, values, period, ddof, expected', MANUAL_CASES)
def test_manual_contract_vectors(field, values, period, ddof, expected):
    frame = make_frame(closes=values)
    untouched = frame.copy(deep=True)
    # The controlled empty bars must reach the kernel instead of being restored.
    pool = offline_pool(frame, restore_empty_bars=not any(v != v for v in values))

    result = pool.StdDev(period=period, value=field, ddof=ddof)
    wanted = np.array([np.nan if value is None else value for value in expected])
    problems = vector_problems(result.stddev, wanted)  # the contract rows are bit-exact
    if len(result) != len(values):
        problems.append(f'length={len(result)} expected {len(values)}')
    if result.stddev.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.stddev.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = dict(result.parameters or {})
    if (parameters.get('period'), parameters.get('ddof'), parameters.get('value')) \
            != (period, ddof, field):
        problems.append(f'parameters={parameters}')
    assert not problems, f'{field} period={period} ddof={ddof}: ' + '; '.join(problems)

    # The source table survives the call, and StdDev read exactly that column.
    pd.testing.assert_frame_equal(frame, untouched)
    assert same_values(column_of(offline_ohlcv(pool), field), np.array(values, dtype=np.float64))


def test_both_ddof_orders_in_one_pool_and_repeat_stability():
    """The acceptance rule: both call orders in one pool, values, masks and dates."""
    frame = make_frame(closes=CLOSE_MANUAL)
    pool = offline_pool(frame)
    d0 = pool.StdDev(period=2, value='close', ddof=0).stddev
    d1 = pool.StdDev(period=2, value='close', ddof=1).stddev
    assert vector_problems(d0, d1), 'ddof=0 and ddof=1 returned identical numbers'
    np.testing.assert_array_equal(d0, [np.nan, 2., 0., 2.])
    np.testing.assert_array_equal(d1, [np.nan, SQRT8, 0., SQRT8])

    # The reversed order on a second pool gives the same answer: the order is irrelevant.
    other = offline_pool(make_frame(closes=CLOSE_MANUAL))
    np.testing.assert_array_equal(other.StdDev(period=2, value='close', ddof=1).stddev, d1)
    np.testing.assert_array_equal(other.StdDev(period=2, value='close', ddof=0).stddev, d0)
    # Repeats inside one pool are stable and do not leak across modes.
    np.testing.assert_array_equal(pool.StdDev(period=2, value='close', ddof=0).stddev, d0)
    np.testing.assert_array_equal(pool.StdDev(period=2, value='close', ddof=1).stddev, d1)


# ------------------------------------------------------------------------ NaN window rule

def test_internal_nan_gap_skips_and_keeps_window_after_warmup():
    frame = make_frame(closes=CLOSE_NAN_MANUAL)
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    close = column_of(ohlcv, 'close')
    assert math.isnan(close[1]) and math.isnan(close[3]), 'controlled NaN must survive restore off'

    result = pool.StdDev(period=2, value='close')
    assert_stddev(result, close, 2, 0, time_axis=ohlcv.time, value='close', label='internal gap')
    assert result.stddev[2] == statistics.pstdev([10.0, 14.0]) == 2.0, \
        'the window must take the last two known observations, not the last two bars'
    assert result.stddev[3] == result.stddev[2], 'a NaN current bar must keep window and result'
    assert result.stddev[4] == 0.0, 'two equal observations give zero'

    ddof1 = pool.StdDev(period=2, value='close', ddof=1)
    assert_stddev(ddof1, close, 2, 1, time_axis=ohlcv.time, value='close', label='internal gap d1')
    np.testing.assert_array_equal(ddof1.stddev, [np.nan, np.nan, SQRT8, SQRT8, 0.])


def test_leading_and_repeated_nan_extend_the_warmup():
    closes = [math.nan, math.nan, 10.0, 14.0, math.nan, math.nan, math.nan, 18.0, 10.0, 14.0]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    close = column_of(offline_ohlcv(pool), 'close')
    result = pool.StdDev(period=3, value='close')
    assert_stddev(result, close, 3, 0, time_axis=time_of(frame), value='close', label='leading NaN')
    # Only observations 2, 3, 7 make three by bar 7; bars before stay NaN.
    np.testing.assert_array_equal(np.isnan(result.stddev), [1, 1, 1, 1, 1, 1, 1, 0, 0, 0])
    assert result.stddev[7] == pytest.approx(statistics.pstdev([18.0, 14.0, 10.0]), rel=1e-12)
    assert result.stddev[8] == pytest.approx(statistics.pstdev([10.0, 18.0, 14.0]), rel=1e-12)
    assert result.stddev[9] == pytest.approx(statistics.pstdev([14.0, 10.0, 18.0]), rel=1e-12)


def test_ohlcv_restore_happens_before_stddev():
    """The standard preparation normalizes gaps: keep a valid public check for that history."""
    frame = make_frame(closes=CLOSE_NAN_MANUAL)
    pool = offline_pool(frame)  # restore_empty_bars defaults to True
    close = column_of(offline_ohlcv(pool), 'close')
    assert np.all(np.isfinite(close)), 'the empty bars must be restored before StdDev'
    result = pool.StdDev(period=2, value='close')
    assert_stddev(result, close, 2, 0, time_axis=time_of(frame), value='close', label='after restore')
    # StdDev's warmup is only period-1 bars (MOM's is period): bar 0 has one observation.
    warmup = np.zeros(len(frame), dtype=bool)
    warmup[:1] = True
    assert np.array_equal(np.isnan(result.stddev), warmup), 'only the warmup may stay NaN'


# --------------------------------------------------------------------- window arithmetic

def test_zeros_are_observations_and_constant_history_is_zero():
    volumes = (0., 0., 0., 8., 0., 8., 8.)
    frame = make_frame(closes=[50.] * 7, volumes=volumes)
    pool = offline_pool(frame)
    on_volume = pool.StdDev(period=2, value='volume')
    assert_stddev(on_volume, np.asarray(volumes), 2, 0, time_axis=time_of(frame),
                  value='volume', label='zero volume observations')
    np.testing.assert_array_equal(on_volume.stddev,
                                  [np.nan, 0., 0., 4., 4., 4., 0.])
    # windows: (0,0)=0, (0,0)=0, (0,8)=4, (8,0)=4, (0,8)=4, (8,8)=0
    on_close = pool.StdDev(period=3, value='close')
    for ddof in (0, 1):
        constant = pool.StdDev(period=3, value='close', ddof=ddof)
        assert_stddev(constant, [50.] * 7, 3, ddof, time_axis=time_of(frame),
                      value='close', label=f'constant ddof={ddof}')
        np.testing.assert_array_equal(constant.stddev[2:], np.zeros(5))


def test_large_level_small_spread_keeps_precision():
    base = 100_000_000.0
    closes = [base, base + 1.5, base + 0.25, base - 0.25, base + 2.0, base, base - 1.5]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    result = pool.StdDev(period=4, value='close')
    expected = std_oracle(closes, 4, 0)
    problems = close_problems(result.stddev, expected, rtol=1e-10, atol=1e-9)
    assert not problems, 'large level: ' + '; '.join(problems)
    assert result.stddev[-1] > 0.5, 'the spread collapsed to zero'
    # A one-pass implementation loses everything here; the exact oracle keeps ~1.25.
    assert close_problems(naive_two_moment(closes, 4), expected, rtol=1e-10, atol=1e-9), \
        'the naive formula is not distinguishable on this series'


@pytest.mark.parametrize('ddof', [pytest.param(0, id='p1-ddof0'), pytest.param(1, id='p1-ddof1')])
def test_period_one_both_modes(ddof):
    closes = [10., 10., 14., math.nan, 14., 9.]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    close = column_of(offline_ohlcv(pool), 'close')
    result = pool.StdDev(period=1, value='close', ddof=ddof)
    assert_stddev(result, close, 1, ddof, time_axis=time_of(frame), value='close',
                  label=f'period=1 ddof={ddof}')
    if ddof == 0:
        np.testing.assert_array_equal(result.stddev[:4], [0., 0., 0., 0.])  # NaN bar keeps zero
        assert result.stddev[0] == 0.0, 'zero already from the first observation'
    else:
        assert np.all(np.isnan(result.stddev)), 'ddof=1 divides by zero on every bar'


@pytest.mark.parametrize('period, finite_count', [
    pytest.param(4, 3, id='n-2'),
    pytest.param(5, 2, id='n-1'),
    pytest.param(6, 1, id='n'),
    pytest.param(7, 0, id='n+1'),
    pytest.param(60, 0, id='huge'),
])
def test_period_at_and_beyond_history_length(period, finite_count):
    frame = make_frame(count=6)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    result = pool.StdDev(period=period, value='close')
    assert_stddev(result, close, period, 0, time_axis=time_of(frame), value='close',
                  label=f'period near n={len(frame)}')
    assert int(np.isfinite(result.stddev).sum()) == finite_count
    if period == 6:
        assert result.stddev[-1] == pytest.approx(statistics.pstdev(close), rel=1e-12)
    elif finite_count == 0:
        assert result.stddev.shape == (6,) and np.all(np.isnan(result.stddev))


def test_nan_bars_can_make_the_observation_count_never_reach_period():
    closes = [10., math.nan, 14., math.nan, 16.]  # only three observations
    frame = make_frame(closes=closes)
    pool = offline_pool(frame, restore_empty_bars=False)
    close = column_of(offline_ohlcv(pool), 'close')
    result = pool.StdDev(period=4, value='close')
    assert result.stddev.shape == (5,) and result.stddev.dtype == np.float64
    assert np.all(np.isnan(result.stddev))
    assert np.array_equal(time_of(result), time_of(frame))


def test_default_parameters_are_period20_close_ddof0():
    frame = make_frame(count=40)
    pool = offline_pool(frame)
    default = pool.StdDev()
    close = frame.close.to_numpy(dtype=np.float64)
    assert_stddev(default, close, 20, 0, time_axis=time_of(frame), value='close', label='defaults')
    assert int(np.flatnonzero(np.isfinite(default.stddev))[0]) == 19
    assert not close_problems(default.stddev, pool.StdDev(period=20, value='close', ddof=0).stddev)


def test_subrange_uses_pool_history_before_its_begin():
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    oracle_full = std_oracle(close, 4, 0)
    full = pool.StdDev(period=4, value='close')

    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = pool.StdDev(begin, period=4, value='close')
    problems = close_problems(sliced.stddev, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert math.isfinite(sliced.stddev[0]), 'the warmup must come from the history before the slice'
    assert sliced.stddev[0] == pytest.approx(statistics.pstdev(close[7:11]), rel=1e-12)
    assert not close_problems(sliced.stddev, full.stddev[10:])

    later = pool.StdDev(frame.time.iloc[18].to_datetime64().astype('datetime64[ms]'),
                        period=4, value='close', ddof=1)
    assert not close_problems(later.stddev, std_oracle(close, 4, 1)[18:]), 'later subrange differs'
    assert math.isfinite(later.stddev[0])


@pytest.mark.parametrize('value', VALUES)
def test_selected_value_field_is_used(value):
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    axis = time_of(frame)
    results = {field: pool.StdDev(period=3, value=field, ddof=1).stddev for field in VALUES}
    result = pool.StdDev(period=3, value=value, ddof=1)
    assert_stddev(result, frame[value].to_numpy(dtype=np.float64), 3, 1,
                  time_axis=axis, value=value, label=f'value={value}')
    for other in VALUES:
        if other != value:
            assert vector_problems(results[value], results[other]), \
                f'value={value} returned the same numbers as value={other}'


# ---------------------------------------------------------------- validation and cache

INVALID_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(2.0, id='float-equal-two'),
    pytest.param(np.float64(2.0), id='numpy-float'),
    pytest.param(2.5, id='non-integer-float'),
    pytest.param('20', id='digit-string'),
    pytest.param(b'20', id='bytes'),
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
INVALID_DDOFS = [
    pytest.param(True, id='bool-true'),
    pytest.param(False, id='bool-false'),
    pytest.param(np.bool_(True), id='numpy-bool'),
    pytest.param(0.0, id='float-equal-zero'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(np.float64(0.0), id='numpy-float-zero'),
    pytest.param(2, id='two'),
    pytest.param(-1, id='negative'),
    pytest.param(np.int64(2), id='numpy-two'),
    pytest.param(np.uint64(2), id='numpy-unsigned-two'),
    pytest.param('0', id='digit-string'),
    pytest.param(b'1', id='bytes'),
    pytest.param(None, id='none'),
    pytest.param([0], id='unhashable-list'),
    pytest.param({'ddof': 1}, id='unhashable-dict'),
    pytest.param({1}, id='unhashable-set'),
    pytest.param(np.array([0]), id='unhashable-array'),
]
INVALID_VALUES = [
    pytest.param('Close', id='wrong-case'),
    pytest.param('price', id='unknown-field'),
    pytest.param('stddev', id='own-field-name'),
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


def _warmed_pool():
    frame = distinct_frame(12)
    pool = offline_pool(frame)
    warm = pool.StdDev(period=1, value='close', ddof=0)
    return pool, frame, warm


@pytest.mark.parametrize('bad', INVALID_PERIODS, ids=[p.id for p in INVALID_PERIODS])
def test_invalid_period_is_bad_parameter_value_with_warm_cache(bad):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StdDev(period=bad, value='close', ddof=0)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_survives(pool, frame, warm)


@pytest.mark.parametrize('bad', INVALID_DDOFS, ids=[p.id for p in INVALID_DDOFS])
def test_invalid_ddof_is_bad_parameter_value_with_warm_cache(bad):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StdDev(period=2, value='close', ddof=bad)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_survives(pool, frame, warm)


@pytest.mark.parametrize('bad', INVALID_VALUES, ids=[p.id for p in INVALID_VALUES])
def test_invalid_value_is_bad_parameter_value_with_warm_cache(bad):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.StdDev(period=1, value=bad, ddof=0)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    _assert_cache_survives(pool, frame, warm)


def _assert_cache_survives(pool, frame, warm):
    """A rejected call must not reuse, and must not damage, the warmed result."""
    after = pool.StdDev(period=1, value='close', ddof=0)
    assert not vector_problems(after.stddev, warm.stddev)
    assert not vector_problems(after.stddev, std_oracle(frame.close.to_numpy(dtype=np.float64), 1, 0))


def test_invalid_alias_never_returns_a_cached_answer():
    pool, frame, warm = _warmed_pool()
    close = frame.close.to_numpy(dtype=np.float64)
    # ddof=0 and ddof=1 are the only valid values, so the ddof alias list excludes them.
    for alias in (True, 1.0, np.bool_(True), 0, -1, '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(period=alias, value='close', ddof=0)
    for alias in (True, False, 1.0, 0.0, np.bool_(True), 2, -1, '0'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(period=1, value='close', ddof=alias)
    two = pool.StdDev(period=2, value='close', ddof=0)
    assert not close_problems(two.stddev, std_oracle(close, 2, 0))
    assert vector_problems(two.stddev, warm.stddev), 'period=2 returned the period=1 cache'
    d1 = pool.StdDev(period=1, value='close', ddof=1)
    assert np.all(np.isnan(d1.stddev)), 'ddof=1 returned the ddof=0 cache'


@pytest.mark.parametrize('factory, parameter', [
    pytest.param(lambda: type('Field', (str,), {'__hash__': None})('close'), 'value', id='str-subclass'),
    pytest.param(lambda: type('Period', (int,), {'__hash__': None})(2), 'period', id='int-subclass'),
    pytest.param(lambda: type('Ddof', (int,), {'__hash__': None})(0), 'ddof', id='ddof-subclass'),
])
def test_unhashable_valid_field_is_rejected_before_cache_lookup(monkeypatch, factory, parameter):
    pool = offline_pool(make_frame(closes=CLOSE_MANUAL))
    warm = pool.StdDev(period=2, value='close', ddof=0).stddev.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail(f'unhashable {parameter} reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        call = {'period': 2, 'value': 'close', 'ddof': 0}
        call[parameter] = factory()
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(**call)
    assert not vector_problems(pool.StdDev(period=2, value='close', ddof=0).stddev, warm)


@pytest.mark.parametrize('period', [
    pytest.param(2**64, id='python-int-beyond-uint64'),
    pytest.param(np.uint64(2**64 - 1), id='numpy-uint64-max'),
])
def test_huge_valid_period_does_not_overflow_and_stays_all_nan(period):
    frame = make_frame(closes=CLOSE_MANUAL)
    pool = offline_pool(frame)
    warm = pool.StdDev(period=2, value='close', ddof=0).stddev.copy()
    result = pool.StdDev(period=period, value='close', ddof=1)
    assert type(result.parameters['period']) is int
    assert result.parameters['period'] == int(period)
    assert result.parameters['ddof'] == 1
    assert result.stddev.shape == (4,) and result.stddev.dtype == np.float64
    assert np.all(np.isnan(result.stddev)), 'a period beyond the history must stay NaN'
    assert np.array_equal(time_of(result), time_of(frame))
    assert not vector_problems(pool.StdDev(period=2, value='close', ddof=0).stddev, warm)


@pytest.mark.parametrize('period', [np.int64(2), np.int32(2), np.uint64(2), np.int16(2)])
@pytest.mark.parametrize('ddof', [np.int64(0), np.uint32(1)])
def test_numpy_integer_parameters_are_accepted(period, ddof):
    frame = make_frame(closes=CLOSE_MANUAL)
    pool = offline_pool(frame)
    result = pool.StdDev(period=period, value='close', ddof=ddof)
    plain = pool.StdDev(period=int(period), value='close', ddof=int(ddof))
    assert type(result.parameters['period']) is int and type(result.parameters['ddof']) is int
    assert not vector_problems(result.stddev, plain.stddev)
    assert_stddev(result, np.asarray(CLOSE_MANUAL), 2, int(ddof), time_axis=time_of(frame),
                  value='close', label=f'numpy period/ddof {type(period).__name__}/{type(ddof).__name__}')


def test_close_volume_switch_and_ddof_matrix_in_one_pool():
    """Every valid (value, ddof) variant coexists in one pool cache without collisions."""
    frame = distinct_frame(20)
    pool = offline_pool(frame)
    columns = {field: frame[field].to_numpy(dtype=np.float64) for field in ('close', 'volume')}
    seen = {}
    for order in (('close', 'volume'), ('volume', 'close')):
        for value in order:
            for ddof in (0, 1):
                result = pool.StdDev(period=3, value=value, ddof=ddof)
                assert_stddev(result, columns[value], 3, ddof, time_axis=time_of(frame),
                              value=value, label=f'repeat order={order} value={value} ddof={ddof}')
                key = (value, ddof)
                if key in seen:
                    assert not vector_problems(result.stddev, seen[key])
                seen[key] = result.stddev.copy()
    for first, second in itertools.combinations(seen, 2):
        assert vector_problems(seen[first], seen[second]), f'cache collision {first} vs {second}'


# --------------------------------------------------------- shared math with BollingerBands

def test_stddev_on_finite_history_equals_the_legacy_helper():
    """The extracted math is shared: on gap-free history StdDev(ddof=0) equals calc_std_deviations."""
    frame = make_frame(count=18)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    for period in (1, 2, 5):
        legacy = calc_std_deviations(close, period)
        mine = pool.StdDev(period=period, value='close', ddof=0).stddev
        assert not close_problems(mine, legacy), f'period={period} differs from the legacy helper'
        assert not close_problems(legacy, std_oracle(close, period, 0))


def test_skip_rule_belongs_to_stddev_not_to_the_legacy_helper():
    close = np.array(CLOSE_NAN_MANUAL, dtype=np.float64)
    legacy = calc_std_deviations(close, 2)
    assert np.all(np.isnan(legacy)), 'the BollingerBands rule must keep NaN poisoning'
    pool = offline_pool(make_frame(closes=CLOSE_NAN_MANUAL), restore_empty_bars=False)
    result = pool.StdDev(period=2, value='close')
    np.testing.assert_array_equal(result.stddev, [np.nan, np.nan, 2., 2., 0.])


@pytest.mark.parametrize('case_id', ARCHIVE_BB_CASES)
def test_archive_bands_width_equals_four_stddev(reference, case_id):
    """The five frozen archive cases: up_line - down_line == 2*deviation*stddev(ddof=0)."""
    case = reference.load_case(case_id)
    assert case.metadata['indicator'] == 'BollingerBands', case_id
    parameters = dict(case.metadata['parameters'])
    frame = pd.DataFrame({k: v.copy() for k, v in case.inputs.items()})
    frame['time'] = pd.to_datetime(frame.time, unit=case.dataset['time_unit'])
    close = frame['close'].to_numpy(dtype=np.float64)
    assert np.all(np.isfinite(close)), f'{case_id}: the archive history must be gap-free'

    pool = lti.Indicators(frame, symbol=case.dataset['symbol'], print_log=False)
    bands = pool.BollingerBands(**parameters)
    sigma = pool.StdDev(period=parameters['period'], value='close', ddof=0)
    assert np.array_equal(time_of(bands), time_of(sigma)), case_id

    width = np.asarray(bands.up_line, dtype=np.float64) - np.asarray(bands.down_line, dtype=np.float64)
    stddev = np.asarray(sigma.stddev, dtype=np.float64)
    assert np.array_equal(np.isnan(width), np.isnan(stddev)), case_id
    finite = ~np.isnan(stddev)
    assert finite.any(), case_id
    np.testing.assert_allclose(width[finite], 2.0 * parameters['deviation'] * stddev[finite],
                               rtol=1e-9, atol=1e-9, err_msg=f'{case_id}: bands vs 2*deviation*stddev')
    if parameters['deviation'] == 2:  # the explicit contract identity on the last bar
        assert width[-1] == pytest.approx(4.0 * stddev[-1], rel=1e-9, abs=1e-9), case_id
    # independent stdlib cross-check of the same stddev numbers
    assert not close_problems(stddev, std_oracle(close, parameters['period'], 0),
                              rtol=1e-9, atol=1e-6), case_id


# ----------------------------------------------------------------- declaration and plotting

@pytest.mark.parametrize('value', ['close', 'volume'])
def test_drawing_declares_one_stddev_line_and_output_series(value):
    module = __import__('live_trading_indicators.indicators_set.StdDev', fromlist=['DRAWING'])
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'stddev', \
        module.OUTPUT_SERIES

    frame = distinct_frame(18)
    pool = offline_pool(frame)
    result = pool.StdDev(period=3, value=value)
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['stddev'], metadata['series']
    described = metadata['series']['stddev']
    assert described['unit'] == ('volume' if value == 'volume' else 'price'), described
    assert described['source_field'] == value, described
    assert panel_of(metadata) not in (None, 'price', 'volume'), \
        'stddev must not share the price or volume panel'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['stddev'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'stddev'}, numeric


@pytest.mark.parametrize('value', ['close', 'volume'])
def test_plot_draws_stddev_on_its_own_panel(value):
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = pool.StdDev(period=3, value=value)
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'StdDev must add a panel of its own'
        holders = [axis for axis in fig.axes[2:] for line in axis.lines
                   if same_values(line.get_ydata(), result.stddev)]
        assert holders, 'the stddev line was not drawn on an extra panel'
        for axis in fig.axes[:2]:
            assert not any(same_values(line.get_ydata(), result.stddev) for line in axis.lines), \
                'stddev overlays the price or volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_stddev_panel_is_shared_by_all_values():
    pool = offline_pool(distinct_frame(20))
    panels = {value: panel_of(pool.StdDev(period=3, value=value).drawing_metadata())
              for value in VALUES}
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) not in (None, 'price', 'volume'), panels


def test_stddev_is_listed_and_documented():
    assert 'StdDev' in lti.indicators_list()
    assert 'StdDev(' in str(lti.help(2)), 'StdDev is missing from the indicator help'


# ------------------------------------------------------------------ real online local path

BARS_PER_DAY = 1440


def minute_rows(count=BARS_PER_DAY):
    """A complete UTC day of 1m bars: LTI gets a full grid, so nothing is restored."""
    fields = distinct_fields(np.arange(count, dtype=np.float64))
    return [(utc(START) + position * MINUTE,
             *(float(fields[value][position]) for value in VALUES))
            for position in range(count)]


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Real online path: a local adapter plus LTI's own SQLite producer and cache."""
    rows = minute_rows()
    source = LocalSource([{(SYMBOL, '1m'): rows}], history_start=START)
    database = lti_environment.work / 'stddev-online.sqlite'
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
    """The table LTI produced from SQLite: what StdDev is allowed to read."""
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path (adapter -> LTI SQLite -> OHLCV reader): the
    # columns must arrive unchanged before any StdDev arithmetic is judged.
    pool, source, rows = online_pool
    ohlcv = pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m'))
    assert np.array_equal(time_of(ohlcv), row_axis(rows)), 'the online axis was not preserved'
    assert len(ohlcv) == BARS_PER_DAY
    assert source.requests, 'the local adapter was never asked for bars'
    for position, value in enumerate(VALUES, start=1):
        assert same_values(online_table(pool, value), row_column(rows, position)), \
            f'stored column {value} differs from the adapter rows'


@pytest.mark.parametrize('value, period, ddof', [
    pytest.param('close', 2, 0, id='close-p2-ddof0'),
    pytest.param('close', 2, 1, id='close-p2-ddof1'),
    pytest.param('volume', 3, 0, id='volume-p3-ddof0'),
    pytest.param('volume', 3, 1, id='volume-p3-ddof1'),
])
def test_online_matches_the_scalar_oracle(online_pool, value, period, ddof):
    pool, _, rows = online_pool
    result = pool.StdDev(SYMBOL, '1m', START, START, period=period, value=value, ddof=ddof)
    table = online_table(pool, value)
    problems = close_problems(result.stddev, std_oracle(table, period, ddof))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    parameters = dict(result.parameters or {})
    if (parameters.get('period'), parameters.get('value'), parameters.get('ddof')) \
            != (period, value, ddof):
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must also follow from the adapter rows, not only from LTI's table.
    position = VALUES.index(value) + 1
    assert not close_problems(result.stddev, std_oracle(row_column(rows, position), period, ddof))


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    table = online_table(pool, 'close')
    oracle_full = std_oracle(table, 5, 0)
    full = pool.StdDev(SYMBOL, '1m', START, START, period=5, value='close')
    sliced = pool.StdDev(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                         period=5, value='close')
    problems = close_problems(sliced.stddev, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.stddev[0]), 'warmup was reset at the slice boundary'
    assert sliced.stddev[0] == pytest.approx(statistics.pstdev(table[716:721]), rel=1e-12)
    assert not close_problems(sliced.stddev, full.stddev[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    closes = online_table(pool, 'close')
    volumes = online_table(pool, 'volume')
    warm = pool.StdDev(SYMBOL, '1m', START, START, period=1, value='close', ddof=0)
    assert np.all(warm.stddev == 0.0)
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(SYMBOL, '1m', START, START, period=alias, value='close', ddof=0)
    for alias in (True, False, 1.0, 0.0, np.bool_(True), 2, '0'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(SYMBOL, '1m', START, START, period=1, value='close', ddof=alias)
    for alias in ('Price', '', ['close'], None):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.StdDev(SYMBOL, '1m', START, START, period=1, value=alias, ddof=0)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert not vector_problems(pool.StdDev(SYMBOL, '1m', START, START, period=1,
                                           value='close', ddof=0).stddev, warm.stddev)
    other = pool.StdDev(SYMBOL, '1m', START, START, period=4, value='volume', ddof=1)
    assert not close_problems(other.stddev, std_oracle(volumes, 4, 1))
    assert vector_problems(other.stddev, warm.stddev), 'different parameters returned one cache entry'
    numpy_int = pool.StdDev(SYMBOL, '1m', START, START, period=np.int64(4), value='volume',
                            ddof=np.int64(1))
    assert not close_problems(numpy_int.stddev, std_oracle(volumes, 4, 1))
    reversed_order = pool.StdDev(SYMBOL, '1m', START, START, period=4, value='volume', ddof=0)
    assert not close_problems(reversed_order.stddev, std_oracle(volumes, 4, 0))
    assert vector_problems(reversed_order.stddev, other.stddev), 'ddof modes collided on one pool'


@pytest.mark.parametrize('level', [1.0, 100_000_000.0, 100_000_000_000_000.0])
@pytest.mark.parametrize('ddof', [0, 1])
def test_adjacent_float64_prices_keep_sub_ulp_mean_precision(level, ddof):
    closes = [level, math.nextafter(level, math.inf)]
    frame = make_frame(closes=closes)
    pool = offline_pool(frame)
    ohlcv = offline_ohlcv(pool)
    np.testing.assert_array_equal(ohlcv.close, closes)
    result = pool.StdDev(period=2, ddof=ddof)
    np.testing.assert_array_equal(result.time, ohlcv.time)
    assert result.stddev.dtype == np.float64
    np.testing.assert_array_equal(np.isnan(result.stddev), [True, False])
    expected = (statistics.pstdev if ddof == 0 else statistics.stdev)(closes)
    assert result.stddev[1] == pytest.approx(expected, rel=1e-14, abs=0)


@pytest.mark.parametrize('level', [100_000_000.0, 100_000_000_000_000.0])
def test_bands_helper_and_stddev_share_precise_adjacent_price_math(level):
    closes = [level, math.nextafter(level, math.inf)]
    expected = statistics.pstdev(closes)
    legacy = calc_std_deviations(np.array(closes, dtype=np.float64), 2)
    public = offline_pool(make_frame(closes=closes)).StdDev(period=2).stddev
    np.testing.assert_array_equal(np.isnan(legacy), [True, False])
    assert legacy[1] == pytest.approx(expected, rel=1e-14, abs=0)
    np.testing.assert_array_equal(public, legacy)


@pytest.mark.parametrize('dtype', [np.uint8, np.uint32, np.uint64, np.int8, np.int64])
def test_legacy_bands_integer_windows_subtract_without_wraparound(dtype):
    values = np.array([14, 10, 14, 12], dtype=dtype)
    before = values.copy()
    values.flags.writeable = False
    expected = np.array([math.nan, 2.0, 2.0, 1.0])
    np.testing.assert_array_equal(calc_std_deviations(values, 2), expected)
    np.testing.assert_array_equal(calc_std_deviations(values=values, period=2), expected)
    np.testing.assert_array_equal(values, before)


@pytest.mark.parametrize('level', [1e-150, 1e180])
@pytest.mark.parametrize('ddof', [0, 1])
def test_public_stddev_retains_representable_extreme_scale_result(level, ddof):
    closes = [level, math.nextafter(level, math.inf)]
    pool = offline_pool(make_frame(closes=closes))
    source = offline_ohlcv(pool)
    np.testing.assert_array_equal(source.close, closes)
    result = pool.StdDev(period=2, ddof=ddof)
    expected = (statistics.pstdev if ddof == 0 else statistics.stdev)(closes)
    assert math.isfinite(expected) and expected > 0
    np.testing.assert_array_equal(result.time, source.time)
    np.testing.assert_array_equal(np.isnan(result.stddev), [True, False])
    assert result.stddev.dtype == np.float64
    assert result.stddev[1] == pytest.approx(expected, rel=1e-14, abs=0)


@pytest.mark.parametrize('values', [
    [-1e308, 1e308],
    [1e-300, 2e-300, 3e-300],
    [1e300, 2e300, 3e300],
])
def test_legacy_bands_scaled_norm_keeps_finite_extreme_results(values):
    source = np.array(values, dtype=np.float64)
    source.flags.writeable = False
    result = calc_std_deviations(source, len(source))
    expected = statistics.pstdev(values)
    np.testing.assert_array_equal(np.isnan(result), [True] * (len(values) - 1) + [False])
    assert result[-1] == pytest.approx(expected, rel=1e-14, abs=0)


@pytest.mark.parametrize('dtype, values, expected', [
    (np.bool_, [True, False, False, True], [math.nan, 0.5, 0.0, 0.5]),
    (np.complex64, [1+2j, 2-1j, 2-1j, 1+2j],
     [math.nan, math.sqrt(2.5), 0.0, math.sqrt(2.5)]),
    (np.complex128, [1+2j, 2-1j, 2-1j, 1+2j],
     [math.nan, math.sqrt(2.5), 0.0, math.sqrt(2.5)]),
])
@pytest.mark.parametrize('readonly', [False, True])
@pytest.mark.parametrize('keywords', [False, True])
def test_legacy_bands_boolean_and_complex_dtype_compatibility(dtype, values, expected,
                                                             readonly, keywords):
    source = np.array(values, dtype=dtype)
    source.flags.writeable = not readonly
    original = source.tobytes()
    result = (calc_std_deviations(values=source, period=2) if keywords
              else calc_std_deviations(source, 2))
    assert result.dtype == np.float64
    np.testing.assert_array_equal(np.isnan(result), np.isnan(expected))
    np.testing.assert_allclose(result, expected, rtol=1e-14, atol=0, equal_nan=True)
    assert source.tobytes() == original
    assert source.flags.writeable == (not readonly)


@pytest.mark.parametrize('dtype', [np.complex64, np.complex128])
@pytest.mark.parametrize('missing', [complex(math.nan, 0), complex(0, math.nan)])
def test_legacy_bands_complex_nan_component_poisons_only_containing_windows(dtype, missing):
    source = np.array([1+2j, missing, 2-1j, 2-1j, 1+2j], dtype=dtype)
    source.flags.writeable = False
    result = calc_std_deviations(source, 2)
    expected = [math.nan, math.nan, math.nan, 0.0, math.sqrt(2.5)]
    np.testing.assert_array_equal(np.isnan(result), np.isnan(expected))
    np.testing.assert_allclose(result, expected, rtol=1e-14, atol=0, equal_nan=True)


@pytest.mark.parametrize('shape', [(4, 2), (4, 2, 2)])
@pytest.mark.parametrize('layout', ['contiguous', 'fortran', 'strided'])
@pytest.mark.parametrize('dtype', [np.float64, np.complex128])
def test_legacy_bands_multidimensional_windows_preserve_flattened_std(shape, layout, dtype):
    values = np.arange(math.prod(shape), dtype=np.float64).reshape(shape)
    if dtype == np.complex128:
        values = values + 1j * values[::-1]
    if layout == 'fortran':
        values = np.asfortranarray(values)
    elif layout == 'strided':
        storage = np.empty((shape[0] * 2, *shape[1:]), dtype=dtype)
        storage[::2] = values
        values = storage[::2]
    values.flags.writeable = False
    before = values.tobytes()
    expected = [math.nan]
    for end in range(2, shape[0] + 1):
        window = [complex(value) for value in values[end - 2:end].flat]
        expected.append(math.hypot(statistics.pstdev([v.real for v in window]),
                                   statistics.pstdev([v.imag for v in window])))
    for result in (calc_std_deviations(values, 2),
                   calc_std_deviations(values=values, period=2)):
        assert result.shape == (shape[0],)
        assert result.dtype == np.float64
        np.testing.assert_allclose(result, expected, rtol=1e-14, atol=0, equal_nan=True)
    assert values.tobytes() == before
    assert not values.flags.writeable


@pytest.mark.parametrize('ddof', [0, 1])
def test_stddev_recovers_adjacent_price_spread_when_outlier_leaves(ddof):
    level = 1e14
    neighbor = math.nextafter(level, math.inf)
    closes = [math.nan, level + 2.0**40, level, math.nan, neighbor, level,
              math.nan, level, level, level]
    pool = offline_pool(make_frame(closes=closes), restore_empty_bars=False)
    np.testing.assert_array_equal(offline_ohlcv(pool).close, closes)
    actual = pool.StdDev(period=3, ddof=ddof).stddev
    expected = std_oracle(closes, 3, ddof)
    np.testing.assert_array_equal(np.isnan(actual), [True] * 4 + [False] * 6)
    assert 0 < expected[5] < math.ulp(level)
    np.testing.assert_allclose(actual, expected, rtol=1e-14, atol=0)
    assert actual[6] == actual[5]
    np.testing.assert_array_equal(actual[-2:], [0.0, 0.0])


@pytest.mark.parametrize('pair', [
    pytest.param((0.0, 3 * 2.0**-538), id='subnormal-squares'),
    pytest.param((0.0, 3 * 2.0**-600), id='squares-round-to-zero'),
    pytest.param((0.0, 16 * math.ulp(0.0)), id='subnormal-std'),
    pytest.param((0.0, 1e200), id='squares-overflow'),
    pytest.param((-1e308, 1e308), id='opposite-finite-extremes'),
])
def test_rolling_helpers_preserve_representable_std_across_exponents(pair):
    left, right = pair
    source = np.array([left, right, math.nan, right, right])
    expected_std = statistics.pstdev(pair)
    assert 0 < expected_std < math.inf
    consecutive = calc_std_deviations(source, 2)
    np.testing.assert_array_equal(np.isnan(consecutive), [True, False, True, True, False])
    np.testing.assert_allclose(consecutive[[1, 4]], [expected_std, 0.0], rtol=1e-14, atol=0)

    for ddof in (0, 1):
        expected = std_oracle(source, 2, ddof)
        skipped = calc_std_deviations_skip_nan(source, 2, ddof)
        np.testing.assert_array_equal(np.isnan(skipped), [True, False, False, False, False])
        np.testing.assert_allclose(skipped, expected, rtol=1e-14, atol=0)


def test_rolling_skip_distinguishes_overflow_from_an_invalid_divisor():
    maximum = float.fromhex('0x1.fffffffffffffp+1023')
    source = np.array([-maximum, maximum, math.nan, maximum])
    actual = calc_std_deviations_skip_nan(source, 2, 1)
    np.testing.assert_array_equal(actual, [math.nan, math.inf, math.inf, 0.0])
    for ddof in (2, 3):
        assert np.isnan(calc_std_deviations_skip_nan(source, 2, ddof)).all()


@pytest.mark.parametrize('dtype, tape', [
    (np.float64, [1e14, math.nextafter(1e14, math.inf), math.nan, 1e14, 1e14]),
    (np.float32, [8.0, 8.000001, math.nan, 9.0, 9.0]),
    (np.uint64, [2**63, 2**64 - 4096, 2**63, 4096, 0]),
    (np.int64, [-2**63, 2**63 - 4096, -2**63, 4096, 0]),
])
def test_bands_helper_accepts_negative_stride_readonly_vectors(dtype, tape):
    storage = np.array(tape, dtype=dtype)
    source = storage[::-1]
    source.flags.writeable = False
    result = calc_std_deviations(values=source, period=2)
    expected = legacy_std_oracle(source, 2)
    assert result.dtype == np.float64 and result.shape == source.shape
    np.testing.assert_array_equal(np.isnan(result), np.isnan(expected))
    np.testing.assert_allclose(result, expected, rtol=1e-14, atol=0)
    np.testing.assert_array_equal(storage, np.array(tape, dtype=dtype))
    assert not source.flags.writeable


def test_bands_helper_flattens_negative_stride_windows_with_nan():
    storage = np.array([[1.0, 4.0, 12.0], [3.0, math.nan, 8.0],
                        [11.0, 7.0, 5.0], [10.0, 2.0, 6.0]])
    source = storage[::-1, ::-1]
    source.flags.writeable = False
    expected = [math.nan, statistics.pstdev([6.0, 2.0, 10.0, 5.0, 7.0, 11.0]),
                math.nan, math.nan]
    result = calc_std_deviations(source, 2)
    assert result.dtype == np.float64 and result.shape == (4,)
    np.testing.assert_array_equal(np.isnan(result), [True, False, True, True])
    np.testing.assert_allclose(result, expected, rtol=1e-14, atol=0)


@pytest.mark.parametrize('period', [16, 17])
@pytest.mark.parametrize('level', [0.0, 2000.0, 1e14])
def test_rolling_window_selection_and_precision_across_gaps(period, level):
    step = math.ulp(level) if level == 1e14 else 0.125
    values = [level + step * ((index * 19) % 43 - 20) for index in range(75)]
    values[0] = values[23] = values[54] = math.nan
    values[29] = math.inf
    source = np.array(values)
    known = []
    consecutive_expected = []
    skipped_expected = {0: [], 1: []}

    for index, value in enumerate(values):
        if not math.isnan(value):
            known.append(value)
        consecutive = values[max(0, index + 1 - period):index + 1]
        skipped = known[-period:]
        consecutive_expected.append(
            statistics.pstdev(consecutive)
            if len(consecutive) == period and all(map(math.isfinite, consecutive)) else math.nan
        )
        valid_skipped = len(skipped) == period and all(map(math.isfinite, skipped))
        skipped_expected[0].append(statistics.pstdev(skipped) if valid_skipped else math.nan)
        skipped_expected[1].append(statistics.stdev(skipped) if valid_skipped else math.nan)

    with np.errstate(all='raise'):
        policy = np.geterr()
        actual_consecutive = calc_std_deviations(source, period)
        actual_skipped = {ddof: calc_std_deviations_skip_nan(source, period, ddof)
                          for ddof in skipped_expected}
        assert np.geterr() == policy

    for actual, expected in [(actual_consecutive, consecutive_expected),
                             *((actual_skipped[d], expected) for d, expected in skipped_expected.items())]:
        assert actual.dtype == np.float64 and actual.shape == source.shape
        np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected))
        np.testing.assert_allclose(actual, expected, rtol=1e-14, atol=0)


@pytest.mark.parametrize('mode, ddof', [('consecutive', 0), ('skip', 0), ('skip', 1)])
def test_rolling_preserves_small_variance_contributions_in_long_window(mode, ddof):
    period = 4096
    prices = [2e8] * 4 + [3e8, 1e8, 3e8, 1e8] + [2e8 + 1, 2e8 - 1] * 2044
    values = [math.nan, *prices, math.nan, 2e8 + 2, 2e8 - 2]
    source = np.array(values, dtype=np.float64)
    std = statistics.stdev if ddof else statistics.pstdev
    expected = np.full(source.shape, math.nan)

    for end in range(period, len(values) + 1):
        if mode == 'consecutive':
            window = values[end - period:end]
            if any(map(math.isnan, window)):
                continue
        else:
            window = [value for value in values[:end] if not math.isnan(value)][-period:]
            if len(window) < period:
                continue
        expected[end - 1] = std(window)

    with np.errstate(all='raise'):
        if mode == 'consecutive':
            actual = calc_std_deviations(source, period)
        else:
            actual = calc_std_deviations_skip_nan(source, period, ddof)

    assert actual.dtype == np.float64 and actual.shape == source.shape
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected))
    np.testing.assert_allclose(actual, expected, rtol=1e-14, atol=0)
