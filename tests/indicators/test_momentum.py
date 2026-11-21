"""Independent TASK-036 / TASK-037 Momentum (MOM) checks written from the contracts only.

Two heterogeneous oracles back every number:

* hand-fixed contract vectors with an explicit NaN mask;
* an independent pure Python scalar loop over the source table LTI provides, for all five
  OHLCV fields, and on full history before a slice is trimmed.

Neither MOM, nor ROC, nor a vectorized difference of the implementation is used as the
expected value. On the approved base the MOM module does not exist, so every MOM-dependent
check is RED with ``LTIExceptionIndicatorNotFound`` while the oracle, fixture and
negative-control checks stay GREEN; that split is recorded in the task evidence.

TASK-037 adds the checks a replaceable numerical core needs. The core may stay the accepted
``@njit(cache=True)`` loop or become the vectorized NumPy form of the specification, so every
check below is written against the contract and against the array the core is handed, never
against one of the two cores: none of them imports ``mom_calculate``, tests the type of a
dispatcher, or measures time (the contract forbids a timing threshold in ordinary pytest).
"""
import hashlib
import itertools
import math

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

SYMBOL = 'mom/test'
VALUES = ('open', 'high', 'low', 'close', 'volume')
MINUTE = np.timedelta64(1, 'm')
START = '2024-01-01'

# Verbatim vectors of the approved acceptance criteria.
CLOSE_MANUAL = (10., 13., 11., 16., 16., 12.)
VOLUME_MANUAL = (0., 8., 3., 0., 3., 2.)
MANUAL_CASES = (
    pytest.param('close', CLOSE_MANUAL, 2, (None, None, 1., 3., 5., -4.), id='close-p2'),
    pytest.param('close', CLOSE_MANUAL, 1, (None, 3., -2., 5., 0., -4.), id='close-p1'),
    pytest.param('volume', CLOSE_MANUAL, 2, (None, None, 3., -8., 0., 2.), id='volume-p2'),
)


# ------------------------------------------------------------------------------ oracles

def mom_oracle(values, period):
    """Independent reference: plain Python loop for mom[t] = x[t] - x[t-period].

    No broadcasting, no LTI code, no window sums. NaN propagates through the subtraction,
    and the first ``min(period, n)`` entries stay NaN because no bar ``t - period`` exists.
    """
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(len(source)):
        if index >= period:
            result[index] = source[index] - source[index - period]
    return np.array(result, dtype=np.float64)


def roc_like(values, period):
    """The relative form LTI's ROC returns; a wrong answer for MOM, used as a control."""
    source = [float(value) for value in values]
    result = [math.nan] * len(source)
    for index in range(len(source)):
        if index >= period:
            result[index] = (source[index] - source[index - period]) / source[index - period]
    return np.array(result, dtype=np.float64)


def sma_oracle(values, period):
    source = [float(value) for value in values]
    return np.array([math.nan if index < period - 1 else
                     math.fsum(source[index - period + 1:index + 1]) / period
                     for index in range(len(source))])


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
    """Same structure as vector_problems, for legacy indicators that sum in another order."""
    if not isinstance(actual, np.ndarray) or actual.dtype != np.dtype('float64'):
        return [f'dtype={getattr(actual, "dtype", type(actual).__name__)} expected float64']
    if actual.shape != expected.shape:
        return [f'shape={actual.shape} expected {expected.shape}']
    if not np.array_equal(np.isnan(actual), np.isnan(expected)):
        return ['nan_mask differs']
    finite = ~np.isnan(expected)
    delta = float(np.abs(actual[finite] - expected[finite]).max()) if finite.any() else 0.0
    return [] if delta <= atol else [f'delta={delta!r} exceeds atol={atol!r}']


# ------------------------------------------------------------------------------ fixtures

def utc(value):
    return np.datetime64(value, 'ms')


def make_frame(closes=None, volumes=None, *, count=None, nan_at=(), factor=1.0, step=MINUTE):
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
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(step)),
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
    """Every OHLCV field has its own shape, so a hard-coded column cannot pass as `value`."""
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
    """array_equal with NaN equal to NaN: momentum arrays carry a warmup of NaN."""
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    return left.shape == right.shape and np.array_equal(left, right, equal_nan=True)


def time_of(frame_or_result):
    return np.asarray(frame_or_result.time, dtype='datetime64[ms]')


def assert_mom(result, source_values, period, *, time_axis, value, label):
    problems = vector_problems(result.mom, mom_oracle(source_values, period))
    if len(result) != len(source_values):
        problems.append(f'length={len(result)} expected {len(source_values)}')
    if not np.array_equal(time_of(result), np.asarray(time_axis, dtype='datetime64[ms]')):
        problems.append(f'time axis first={result.time[0]!r} last={result.time[-1]!r} '
                        f'expected first={time_axis[0]!r} last={time_axis[-1]!r}')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period:
        problems.append(f'parameters period={parameters.get("period")!r} expected {period!r}')
    if parameters.get('value') != value:
        problems.append(f'parameters value={parameters.get("value")!r} expected {value!r}')
    assert not problems, f'{label}: ' + '; '.join(problems)


def panel_of(metadata):
    """Resolve the drawing panel the same way the plot layout does."""
    lines = [layer for layer in metadata['layers'] if layer['kind'] == 'line']
    assert len(lines) == 1, f'expected one momentum line, got {metadata["layers"]}'
    described = metadata['series']['mom']
    return lines[0].get('panel') or described.get('scale') or lines[0].get('group') or 'price'


# ------------------------------------------------------------------- MOM-free controls

def test_cache_key_collision_hazard_is_real():
    # The pool cache keys raw keyword arguments, so `True`, `1.0` and `1` are one key until
    # the indicator normalizes them. This control shows the MOM check below is reachable.
    key = Indicators.key_from_args
    warm = key('MOM', SYMBOL, lti.Timeframe.cast('1m'), {'period': 1, 'value': 'close'})
    cache = {warm: 'warmed period=1 result'}
    for alias in (True, 1.0, np.int64(1)):
        candidate = key('MOM', SYMBOL, lti.Timeframe.cast('1m'), {'period': alias, 'value': 'close'})
        assert candidate == warm and hash(candidate) == hash(warm)
        assert cache.get(candidate) == 'warmed period=1 result'
    assert key('MOM', SYMBOL, lti.Timeframe.cast('1m'), {'period': 2, 'value': 'close'}) not in cache
    with pytest.raises(TypeError):
        # Without validation an unhashable parameter fails on the internal cache key.
        cache[key('MOM', SYMBOL, lti.Timeframe.cast('1m'),
                  {'period': ['close'], 'value': 'close'})] = 'never'


def test_scalar_oracle_reproduces_the_contract_vectors():
    np.testing.assert_array_equal(mom_oracle(CLOSE_MANUAL, 2)[:2], np.full(2, np.nan))
    np.testing.assert_array_equal(mom_oracle(CLOSE_MANUAL, 2)[2:], [1., 3., 5., -4.])
    np.testing.assert_array_equal(mom_oracle(CLOSE_MANUAL, 1)[1:], [3., -2., 5., 0., -4.])
    np.testing.assert_array_equal(mom_oracle(VOLUME_MANUAL, 2)[2:], [3., -8., 0., 2.])
    for period in (6, 7):
        assert mom_oracle(CLOSE_MANUAL, period).size == 6
        assert np.all(np.isnan(mom_oracle(CLOSE_MANUAL, period)))


def test_comparison_catches_warmup_reset_on_a_slice():
    # The most dangerous MOM defect: a slice recomputed from its own begin.
    values = make_frame(count=12).close.to_numpy()
    full = mom_oracle(values, 3)
    assert not vector_problems(full[4:], full[4:])
    reset = full[4:].copy()
    reset[:3] = np.nan  # an implementation that forgot the history before the slice
    problems = vector_problems(reset, full[4:])
    assert problems and 'nan_mask' in problems[0], problems


def test_comparison_catches_period_error():
    values = make_frame(count=12).close.to_numpy()
    expected = mom_oracle(values, 3)
    for wrong_period in (1, 2, 4, 5):
        assert vector_problems(mom_oracle(values, wrong_period), expected), \
            f'period {wrong_period} substitution went unnoticed'


def test_comparison_catches_roc_substitution():
    values = make_frame(count=12).close.to_numpy()
    expected = mom_oracle(values, 3)
    assert vector_problems(roc_like(values, 3), expected)
    # A ratio is scale invariant, the approved absolute difference is not.
    assert not vector_problems(roc_like(8.0 * values, 3), roc_like(values, 3))
    assert vector_problems(8.0 * mom_oracle(values, 3), mom_oracle(values, 3))


def test_comparison_catches_nan_poisoning_of_a_finite_pair():
    values = [10., 12., 11., 9., 14., math.nan, 13., 15., 12., 16., 11., 17.]
    expected = mom_oracle(values, 3)
    assert math.isnan(expected[8]), 'one pair member is the empty bar'
    assert expected[7] == values[7] - values[4], 'the NaN bar lies between two finite ends'
    poisoned = expected.copy()
    poisoned[7] = math.nan
    assert vector_problems(poisoned, expected), 'NaN between finite ends was not detected'
    leaking = expected.copy()
    leaking[8] = values[8] - 0.0  # an implementation that turns the missing bar into zero
    assert not math.isnan(leaking[8])
    assert vector_problems(leaking, expected), 'a NaN endpoint that produced a number'


def test_comparison_catches_dtype_and_shape_changes():
    expected = mom_oracle(make_frame(count=8).close.to_numpy(), 2)
    assert vector_problems(expected.astype(np.float32), expected)
    assert vector_problems(expected[:-1], expected)
    assert vector_problems(expected.tolist(), expected)
    assert not vector_problems(expected.copy(), expected)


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
    for period in range(1, 8):
        moms = {field: mom_oracle(values, period) for field, values in columns.items()}
        for first, second in itertools.combinations(VALUES, 2):
            assert vector_problems(moms[first], moms[second]), \
                f'value {first} and {second} are indistinguishable at period={period}'


def test_positive_control_existing_paths_and_oracles_agree():
    # Pool, offline call and oracle harness work on the base: a MOM failure is about MOM.
    # ROC stays a ratio, so it can never satisfy the MOM expectation.
    frame = make_frame(count=20)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    # SMA sums its window in another order, so only its structure is compared exactly.
    assert not tolerance_problems(pool.SMA(period=3, value='close').sma, sma_oracle(close, 3))
    roc = pool.ROC(period=3, value='close').roc
    assert not vector_problems(roc, roc_like(close, 3))
    assert vector_problems(roc, mom_oracle(close, 3)), 'ROC equals the MOM reference'


# --------------------------------------------------------------------- MOM on DataFrame

@pytest.mark.parametrize('field, values, period, expected', MANUAL_CASES)
def test_manual_contract_vectors(field, values, period, expected):
    volumes = VOLUME_MANUAL if field == 'volume' else None
    frame = make_frame(values, volumes=volumes)
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame)

    result = pool.MOM(period=period, value=field)
    problems = vector_problems(result.mom,
                               np.array([np.nan if value is None else value for value in expected]))
    if len(result) != 6:
        problems.append(f'length={len(result)} expected 6')
    if result.mom.dtype != np.dtype('float64'):
        problems.append(f'dtype={result.mom.dtype} expected float64')
    if not np.array_equal(time_of(result), time_of(frame)):
        problems.append('the result must keep the original time axis')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != period or parameters.get('value') != field:
        problems.append(f'parameters={parameters}')
    assert not problems, f'{field} period={period}: ' + '; '.join(problems)

    # The source table survives the call, and MOM read exactly that column.
    pd.testing.assert_frame_equal(frame, untouched)
    assert np.array_equal(column_of(offline_ohlcv(pool), field),
                          frame[field].to_numpy(dtype=np.float64))


@pytest.mark.parametrize('period, finite_count', [
    pytest.param(5, 1, id='n-1'),
    pytest.param(6, 0, id='n'),
    pytest.param(7, 0, id='n+1'),
])
def test_period_around_history_length(period, finite_count):
    frame = make_frame(count=6)
    pool = offline_pool(frame)
    result = pool.MOM(period=period)
    assert_mom(result, frame.close.to_numpy(dtype=np.float64), period,
               time_axis=time_of(frame), value='close', label=f'period near n={len(frame)}')
    assert int(np.isfinite(result.mom).sum()) == finite_count
    if finite_count == 0:
        assert result.mom.shape == (6,) and np.all(np.isnan(result.mom))


def test_history_shorter_than_period_is_all_nan_of_length_n():
    frame = make_frame(count=3)
    pool = offline_pool(frame)
    result = pool.MOM(period=5)
    assert result.mom.shape == (3,), result.mom.shape
    assert result.mom.dtype == np.dtype('float64')
    assert np.all(np.isnan(result.mom))
    assert np.array_equal(time_of(result), time_of(frame))


def test_default_period_is_ten():
    frame = make_frame(count=25)
    pool = offline_pool(frame)
    default = pool.MOM()
    close = frame.close.to_numpy(dtype=np.float64)
    assert_mom(default, close, 10, time_axis=time_of(frame), value='close', label='defaults')
    assert int(np.flatnonzero(np.isfinite(default.mom))[0]) == 10
    assert not vector_problems(default.mom, pool.MOM(period=10, value='close').mom)


@pytest.mark.parametrize('value', VALUES)
def test_selected_value_field_is_used(value):
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    axis = time_of(frame)
    results = {field: pool.MOM(period=3, value=field).mom for field in VALUES}
    result = pool.MOM(period=3, value=value)
    assert_mom(result, frame[value].to_numpy(dtype=np.float64), 3,
               time_axis=axis, value=value, label=f'value={value}')
    for other in VALUES:
        if other != value:
            assert vector_problems(results[value], results[other]), \
                f'value={value} returned the same numbers as value={other}'


def test_nan_between_finite_pair_is_ignored_and_nan_endpoint_propagates():
    frame = make_frame(count=12, nan_at=(5,))
    pool = offline_pool(frame, restore_empty_bars=False)
    ohlcv = offline_ohlcv(pool)
    close = column_of(ohlcv, 'close')
    assert math.isnan(close[5]), 'the controlled empty bar must survive without restore'

    result = pool.MOM(period=3, value='close')
    assert_mom(result, close, 3, time_axis=ohlcv.time, value='close', label='controlled NaN')
    assert math.isnan(result.mom[8]), 'NaN on one end of the pair must give NaN'
    assert result.mom[7] == close[7] - close[4], 'NaN between finite ends must not matter'
    assert math.isfinite(result.mom[7])
    assert np.array_equal(np.isnan(result.mom), np.isnan(mom_oracle(close, 3)))
    # The same data through the default restore path is a different, also valid, answer.
    restored = offline_pool(frame).MOM(period=3, value='close')
    assert vector_problems(restored.mom, result.mom)


def test_ohlcv_restore_happens_before_mom():
    frame = make_frame(count=12, nan_at=(5,))
    pool = offline_pool(frame)  # restore_empty_bars defaults to True
    ohlcv = offline_ohlcv(pool)
    close = column_of(ohlcv, 'close')
    assert math.isfinite(close[5]), 'the empty bar must be restored before MOM'
    result = pool.MOM(period=3, value='close')
    assert_mom(result, close, 3, time_axis=ohlcv.time, value='close', label='after restore')
    warmup = np.zeros(len(frame), dtype=bool)
    warmup[:3] = True
    assert np.array_equal(np.isnan(result.mom), warmup), 'only the warmup may stay NaN'


def test_subrange_uses_pool_history_before_its_begin():
    frame = distinct_frame(24)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    oracle_full = mom_oracle(close, 4)
    full = pool.MOM(period=4, value='close')

    begin = frame.time.iloc[10].to_datetime64().astype('datetime64[ms]')
    sliced = pool.MOM(begin, period=4, value='close')
    problems = vector_problems(sliced.mom, oracle_full[10:])
    if not np.array_equal(time_of(sliced), time_of(frame)[10:]):
        problems.append('the slice axis is not the requested range')
    if len(sliced) != len(frame) - 10:
        problems.append(f'slice length={len(sliced)} expected {len(frame) - 10}')
    assert not problems, 'subrange: ' + '; '.join(problems)
    assert math.isfinite(sliced.mom[0]) and math.isfinite(sliced.mom[1]), \
        'the warmup must come from the history before the slice'
    assert sliced.mom[0] == close[10] - close[6]
    assert not vector_problems(sliced.mom, full.mom[10:])

    later = pool.MOM(frame.time.iloc[18].to_datetime64().astype('datetime64[ms]'),
                     period=4, value='close')
    assert not vector_problems(later.mom, oracle_full[18:]), 'later subrange differs'
    assert math.isfinite(later.mom[0])


def test_repeated_calls_with_different_parameters_on_one_pool():
    frame = distinct_frame(20)
    pool = offline_pool(frame)
    axis = time_of(frame)
    columns = {field: frame[field].to_numpy(dtype=np.float64) for field in VALUES}
    seen = {}
    for period, value in [(1, 'close'), (2, 'close'), (3, 'volume'), (7, 'open'), (1, 'close')]:
        result = pool.MOM(period=period, value=value)
        assert_mom(result, columns[value], period, time_axis=axis, value=value,
                   label=f'repeat period={period} value={value}')
        seen[(period, value)] = result.mom.copy()
    assert vector_problems(seen[(1, 'close')], seen[(2, 'close')])
    assert vector_problems(seen[(2, 'close')], seen[(3, 'volume')])
    assert not vector_problems(pool.MOM(period=2, value='close').mom, seen[(2, 'close')])


def test_numpy_integer_period_is_accepted():
    frame = make_frame(count=12)
    pool = offline_pool(frame)
    close = frame.close.to_numpy(dtype=np.float64)
    reference = pool.MOM(period=2, value='close')
    for numpy_period in (np.int64(2), np.int16(2), np.uint64(2)):
        result = pool.MOM(period=numpy_period, value='close')
        assert_mom(result, close, 2, time_axis=time_of(frame), value='close',
                   label=f'numpy period {type(numpy_period).__name__}')
        assert not vector_problems(result.mom, reference.mom)


@pytest.mark.parametrize('period', [
    pytest.param(2**64, id='python-int-beyond-uint64'),
    pytest.param(np.uint64(2**64 - 1), id='numpy-uint64-max'),
])
def test_large_valid_period_preserves_metadata_and_returns_all_nan(period):
    frame = make_frame(closes=CLOSE_MANUAL)
    pool = offline_pool(frame)
    warm = pool.MOM(period=1).mom.copy()
    result = pool.MOM(period=period)
    assert_mom(result, frame.close.to_numpy(dtype=np.float64), int(period),
               time_axis=time_of(frame), value='close', label='large valid period')
    assert type(result.parameters['period']) is int
    assert result.parameters['period'] == int(period)
    assert result.mom.shape == (6,) and np.isnan(result.mom).all()
    assert not vector_problems(pool.MOM(period=1).mom, warm)


def test_unhashable_valid_field_is_rejected_before_cache_lookup(monkeypatch):
    class Field(str):
        __hash__ = None

    pool = offline_pool(make_frame(closes=CLOSE_MANUAL))
    warm = pool.MOM(period=1, value='close').mom.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('invalid value reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MOM(period=1, value=Field('close'))
    assert not vector_problems(pool.MOM(period=1, value='close').mom, warm)


def test_unhashable_integer_period_is_rejected_before_normalization_and_cache(monkeypatch):
    class Period(int):
        __hash__ = None

    pool = offline_pool(make_frame(closes=CLOSE_MANUAL))
    warm = pool.MOM(period=1, value='close').mom.copy()
    with monkeypatch.context() as patch:
        def unexpected_cache_lookup(*args, **kwargs):
            pytest.fail('unhashable period reached the indicator cache')

        patch.setattr(pool, 'get_indicator_out_cached', unexpected_cache_lookup)
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MOM(period=Period(1), value='close')
    assert not vector_problems(pool.MOM(period=1, value='close').mom, warm)


def test_output_is_an_absolute_difference_not_a_normalized_series():
    small, large = make_frame(count=16), make_frame(count=16, factor=8.0)
    small_pool, large_pool = offline_pool(small), offline_pool(large)
    for value in VALUES:
        base = small_pool.MOM(period=3, value=value).mom
        scaled = large_pool.MOM(period=3, value=value).mom
        assert not vector_problems(scaled, 8.0 * base), f'value={value} is not a plain difference'
        assert vector_problems(scaled, base), f'value={value} ignored the input scale (a ratio)'

    # Locality: only the changed bar and its pair partner may react.
    frame = distinct_frame(16)
    before = offline_pool(frame).MOM(period=3, value='close').mom
    changed = frame.copy(deep=True)
    changed.loc[len(frame) - 1, list(VALUES[:4])] = frame.close.iloc[-1] + 500.0
    changed_pool = offline_pool(changed)
    after = changed_pool.MOM(period=3, value='close').mom
    assert vector_problems(before, after), 'the last bar had no effect at all'
    assert not vector_problems(before[:-1], after[:-1]), 'a window or smoothing kernel leaked backwards'
    source = offline_ohlcv(changed_pool)
    assert after[-1] == source.close[-1] - source.close[-4]


# ------------------------------------------------------------- invalid parameters and cache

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
    warm = pool.MOM(period=1, value='close')
    return pool, frame, warm


@pytest.mark.parametrize('period', INVALID_PERIODS)
def test_invalid_period_is_bad_parameter_value_with_warm_cache(period):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.MOM(period=period, value='close')
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    # A rejected call must not reuse, and must not damage, the warmed result.
    after = pool.MOM(period=1, value='close')
    assert not vector_problems(after.mom, warm.mom)
    assert not vector_problems(after.mom, mom_oracle(frame.close.to_numpy(dtype=np.float64), 1))


@pytest.mark.parametrize('value', INVALID_VALUES)
def test_invalid_value_is_bad_parameter_value_with_warm_cache(value):
    pool, frame, warm = _warmed_pool()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.MOM(period=1, value=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    after = pool.MOM(period=1, value='close')
    assert not vector_problems(after.mom, warm.mom)
    assert not vector_problems(after.mom, mom_oracle(frame.close.to_numpy(dtype=np.float64), 1))


def test_invalid_alias_never_returns_a_cached_answer():
    pool, frame, warm = _warmed_pool()
    close = frame.close.to_numpy(dtype=np.float64)
    for alias in (True, 1.0, np.bool_(True), 0, -1, '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MOM(period=alias, value='close')
    two = pool.MOM(period=2, value='close')
    assert not vector_problems(two.mom, mom_oracle(close, 2))
    assert vector_problems(two.mom, warm.mom), 'period=2 silently returned the period=1 cache'


# --------------------------------------------------------------- declaration and plotting

@pytest.mark.parametrize('value', ['close', 'volume'])
def test_drawing_declares_one_mom_line_and_output_series(value):
    module = __import__('live_trading_indicators.indicators_set.MOM', fromlist=['DRAWING'])
    assert module.OUTPUT_SERIES == module.DRAWING.output_series(), \
        'OUTPUT_SERIES is not derived from the DRAWING declaration'
    assert len(module.OUTPUT_SERIES) == 1 and module.OUTPUT_SERIES[0]['name'] == 'mom', \
        module.OUTPUT_SERIES

    frame = distinct_frame(18)
    pool = offline_pool(frame)
    result = pool.MOM(period=3, value=value)
    metadata = result.drawing_metadata()
    assert list(metadata['series']) == ['mom'], metadata['series']
    described = metadata['series']['mom']
    assert described['unit'] == ('volume' if value == 'volume' else 'price'), described
    assert described['source_field'] == value, described
    assert panel_of(metadata) not in (None, 'price', 'volume'), \
        'momentum must not share the price or volume panel'

    assert result.data['output_series'] == module.OUTPUT_SERIES
    for name, view in (('slice', result[:5]), ('copy', result.copy())):
        assert view.data['output_series'] == module.OUTPUT_SERIES, name
        assert list(view.drawing_metadata()['series']) == ['mom'], name
    numeric = {key for key, data in result.data.items()
               if isinstance(data, np.ndarray) and data.dtype.kind in 'iufc'}
    assert numeric == {'mom'}, numeric


@pytest.mark.parametrize('value', ['close', 'volume'])
def test_plot_draws_mom_on_its_own_panel(value):
    frame = distinct_frame(30)
    pool = offline_pool(frame)
    result = pool.MOM(period=3, value=value)
    fig = result.plot()
    try:
        assert matplotlib.get_backend().lower() == 'agg'
        assert len(fig.axes) >= 3, 'MOM must add a panel of its own'
        holders = [axis for axis in fig.axes[2:] for line in axis.lines
                   if same_values(line.get_ydata(), result.mom)]
        assert holders, 'the mom line was not drawn on an extra panel'
        for axis in fig.axes[:2]:
            assert not any(same_values(line.get_ydata(), result.mom) for line in axis.lines), \
                'mom overlays the price or volume panel'
        assert fig.axes[0].patches and fig.axes[1].patches, 'candles and volume must stay'
    finally:
        plt.close(fig)
    assert not plt.get_fignums()


def test_momentum_panel_is_shared_by_all_values():
    pool = offline_pool(distinct_frame(20))
    panels = {value: panel_of(pool.MOM(period=3, value=value).drawing_metadata())
              for value in VALUES}
    assert len(set(panels.values())) == 1, panels
    assert next(iter(panels.values())) not in (None, 'price', 'volume'), panels


def test_mom_is_listed_and_documented():
    assert 'MOM' in lti.indicators_list()
    assert 'MOM(' in str(lti.help(2)), 'MOM is missing from the indicator help'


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
    database = lti_environment.work / 'mom-online.sqlite'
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
    """The table LTI produced from SQLite: what MOM is allowed to read."""
    return column_of(pool.OHLCV.full_data(SYMBOL, lti.Timeframe.cast('1m')), value)


def test_online_table_matches_the_adapter_rows(online_pool):
    # Positive control of the real data path (adapter -> LTI SQLite -> OHLCV reader): the
    # columns must arrive unchanged before any MOM arithmetic is judged.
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
    result = pool.MOM(SYMBOL, '1m', START, START, period=3, value='close')
    table = online_table(pool, 'close')
    problems = vector_problems(result.mom, mom_oracle(table, 3))
    if not np.array_equal(time_of(result), row_axis(rows)):
        problems.append('the online time axis differs from the source table')
    parameters = dict(result.parameters or {})
    if parameters.get('period') != 3 or parameters.get('value') != 'close':
        problems.append(f'parameters={parameters}')
    assert not problems, 'online: ' + '; '.join(problems)
    # The same numbers must also follow from the adapter rows, not only from LTI's table.
    assert not vector_problems(result.mom, mom_oracle(row_column(rows, 4), 3))


@pytest.mark.parametrize('value', VALUES)
def test_online_selected_value_uses_the_stored_field(online_pool, value):
    pool, _, rows = online_pool
    position = {'open': 1, 'high': 2, 'low': 3, 'close': 4, 'volume': 5}[value]
    result = pool.MOM(SYMBOL, '1m', START, START, period=2, value=value)
    problems = vector_problems(result.mom, mom_oracle(online_table(pool, value), 2))
    assert not problems, f'online value={value}: ' + '; '.join(problems)
    assert not vector_problems(result.mom, mom_oracle(row_column(rows, position), 2))
    for other in VALUES:
        if other != value:
            assert vector_problems(result.mom, pool.MOM(SYMBOL, '1m', START, START,
                                                        period=2, value=other).mom), \
                f'online value={value} returned the numbers of {other}'


def test_online_subrange_keeps_warmup_from_earlier_history(online_pool):
    pool, _, rows = online_pool
    table = online_table(pool, 'close')
    oracle_full = mom_oracle(table, 5)
    full = pool.MOM(SYMBOL, '1m', START, START, period=5, value='close')
    sliced = pool.MOM(SYMBOL, '1m', utc(START) + 720 * MINUTE, utc(START) + 1439 * MINUTE,
                      period=5, value='close')
    problems = vector_problems(sliced.mom, oracle_full[720:])
    if not np.array_equal(time_of(sliced), row_axis(rows, 720)):
        problems.append('the online slice axis is wrong')
    if len(sliced) != BARS_PER_DAY - 720:
        problems.append(f'slice length={len(sliced)} expected {BARS_PER_DAY - 720}')
    assert not problems, 'online slice: ' + '; '.join(problems)
    assert math.isfinite(sliced.mom[0]), 'warmup was reset at the slice boundary'
    assert sliced.mom[0] == table[720] - table[715]
    assert not vector_problems(sliced.mom, full.mom[720:])


def test_online_repeated_and_invalid_calls(online_pool):
    pool, source, rows = online_pool
    closes = online_table(pool, 'close')
    volumes = online_table(pool, 'volume')
    warm = pool.MOM(SYMBOL, '1m', START, START, period=1, value='close')
    assert not vector_problems(warm.mom, mom_oracle(closes, 1))
    requests_after_warm = len(source.requests)

    for alias in (True, 1.0, np.bool_(True), 0, -2, '1'):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MOM(SYMBOL, '1m', START, START, period=alias, value='close')
    for alias in ('Price', '', ['close'], None):
        with pytest.raises(LTIExceptionBadParameterValue):
            pool.MOM(SYMBOL, '1m', START, START, period=1, value=alias)
    assert len(source.requests) == requests_after_warm, 'a rejected call re-read the source'

    assert not vector_problems(pool.MOM(SYMBOL, '1m', START, START, period=1,
                                        value='close').mom, warm.mom)
    other = pool.MOM(SYMBOL, '1m', START, START, period=4, value='volume')
    assert not vector_problems(other.mom, mom_oracle(volumes, 4))
    assert vector_problems(other.mom, warm.mom), 'different parameters returned one cache entry'
    numpy_int = pool.MOM(SYMBOL, '1m', START, START, period=np.int64(4), value='volume')
    assert not vector_problems(numpy_int.mom, mom_oracle(volumes, 4))


# ----------------------------------------------------------------- TASK-037 kernel choice
#
# TASK-037 keeps every rule of TASK-036 and may replace only the numerical core of MOM: the
# accepted `@njit(cache=True)` loop, or one new float64 array whose prefix is NaN and whose
# tail comes from `np.subtract(values[p:], values[:-p], out=result[p:])`. Expected values
# below still come only from the fixed contract vectors and from `mom_oracle`; the NumPy form
# appears exactly once, as the alternative core that must satisfy the same oracle, and never
# as an expectation for the shipped module.

LONG_HISTORY = 5_000          # slice arithmetic becomes visible, the suite stays a second-scale
MIXED_HISTORY = 600
# The primary lag of the measurement profile and its two controls.
KERNEL_PERIODS = (1, 10, 252)
# Empty bars at both ends of the history and in its middle, plus NaN and zero volumes.
EMPTY_BAR_ROWS = (0, 1, 2, 300, 597, 598, 599)
NAN_VOLUME_ROWS = (5, 247, 452)
ZERO_VOLUME_ROWS = (3, 6, 9, 250, 453)
INTERIOR_EMPTY_ROW = 300
# LTI marks the shared offline table read only (`Indicators.init_offline_source`), while a day
# decoded from the quotation database keeps its own writeable buffers. The benchmark has to
# reproduce both, and an in-place core is only silently destructive on the second one.
OFFLINE_TABLE_IS_WRITEABLE = False
ONLINE_TABLE_IS_WRITEABLE = True


def mixed_frame(count=MIXED_HISTORY):
    """Valid OHLCV carrying empty bars, NaN volumes and zero volumes at fixed rows."""
    index = np.arange(count, dtype=np.float64)
    closes = 100.0 + 0.5 * index - ((index * 7) % 11)
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': closes - 1.0,
        'high': closes + 3.0,
        'low': np.maximum(closes - 2.0, 0.25),
        'close': closes,
        'volume': 5.0 + (index * 13) % 23,
    })
    for row in EMPTY_BAR_ROWS:
        frame.loc[row, ['open', 'high', 'low', 'close']] = np.nan
        frame.loc[row, 'volume'] = 0.0
    for row in NAN_VOLUME_ROWS:
        frame.loc[row, 'volume'] = np.nan
    for row in ZERO_VOLUME_ROWS:
        frame.loc[row, 'volume'] = 0.0
    return frame


def zero_volume_frame(count=300):
    """Every sixth bar starts a block of two empty-volume bars: zero minus zero is reachable."""
    index = np.arange(count, dtype=np.float64)
    closes = 100.0 + 0.25 * index
    volumes = np.where(np.arange(count) % 6 < 2, 0.0, 4.0 + (index % 5))
    return pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=count, freq=pd.to_timedelta(MINUTE)),
        'open': closes - 1.0,
        'high': closes + 3.0,
        'low': np.maximum(closes - 2.0, 0.25),
        'close': closes,
        'volume': volumes,
    })


def table_columns(pool, *, symbol=None):
    """The five columns exactly as LTI hands them to an indicator, plus the axis length."""
    if symbol is None:
        ohlcv = offline_ohlcv(pool)
    else:
        ohlcv = pool.OHLCV.full_data(symbol, lti.Timeframe.cast('1m'))
    return {field: np.asarray(ohlcv.data[field]) for field in VALUES}, len(ohlcv.time)


def kernel_input_layout(column):
    """dtype, shape, placement and write permissions of the array a kernel receives."""
    return (column.dtype, column.ndim, column.shape, column.flags['C_CONTIGUOUS'],
            column.flags['F_CONTIGUOUS'], column.flags['ALIGNED'], column.strides,
            column.flags['WRITEABLE'])


def assert_kernel_input_layout(columns, length, *, writeable, label):
    layouts = {field: kernel_input_layout(columns[field]) for field in VALUES}
    assert len(set(layouts.values())) == 1, f'{label}: fields differ in layout: {layouts}'
    dtype, ndim, shape, c_order, f_order, aligned, strides, is_writeable = layouts['close']
    assert dtype == np.dtype('float64'), f'{label}: dtype={dtype}'
    assert ndim == 1 and shape == (length,), f'{label}: shape={shape} expected ({length},)'
    assert c_order and f_order, f'{label}: the real field is contiguous, layout={layouts}'
    assert aligned and strides == (dtype.itemsize,), f'{label}: strides={strides}'
    assert is_writeable is writeable, f'{label}: writeable={is_writeable} expected {writeable}'


def digest_columns(columns):
    """A byte digest of the whole source table: an in-place kernel cannot hide from it."""
    digest = hashlib.sha256()
    for field in VALUES:
        values = np.ascontiguousarray(columns[field], dtype=np.float64)
        digest.update(field.encode('utf-8'))
        digest.update(values.tobytes())
    return digest.hexdigest()


def first_finite_index(values):
    finite = np.flatnonzero(np.isfinite(values))
    return int(finite[0]) if finite.size else None


# ------------------------------------------------------------------ the kernel input itself

def test_offline_source_table_is_the_kernel_input_of_the_contract():
    frame = distinct_frame(LONG_HISTORY)
    pool = offline_pool(frame)
    columns, length = table_columns(pool)
    assert length == LONG_HISTORY
    assert_kernel_input_layout(columns, length, writeable=OFFLINE_TABLE_IS_WRITEABLE,
                               label='offline table')
    for field in VALUES:
        assert np.array_equal(columns[field], frame[field].to_numpy(dtype=np.float64)), field


def test_online_source_table_is_the_kernel_input_of_the_contract(online_pool):
    pool, _, rows = online_pool
    columns, length = table_columns(pool, symbol=SYMBOL)
    assert length == len(rows)
    assert_kernel_input_layout(columns, length, writeable=ONLINE_TABLE_IS_WRITEABLE,
                               label='online table')
    for position, field in enumerate(VALUES, start=1):
        assert np.array_equal(columns[field], row_column(rows, position)), field


def test_mom_leaves_the_offline_source_table_unchanged():
    frame = mixed_frame()
    untouched = frame.copy(deep=True)
    pool = offline_pool(frame, restore_empty_bars=False)
    columns, length = table_columns(pool)
    before = digest_columns(columns)
    for value in VALUES:
        for period in (*KERNEL_PERIODS, 2**64):
            result = pool.MOM(period=period, value=value)
            assert result.mom.shape == (length,)
    assert digest_columns(table_columns(pool)[0]) == before, 'the shared table was rewritten'
    pd.testing.assert_frame_equal(frame, untouched)


def test_mom_does_not_write_into_the_writeable_online_table(online_pool):
    # Nothing protects this table: a core that uses its input as the output buffer would
    # corrupt the pool instead of failing, and the next indicator would read the damage.
    pool, source, rows = online_pool
    columns, length = table_columns(pool, symbol=SYMBOL)
    assert columns['close'].flags['WRITEABLE'], 'the online table is the unprotected input'
    before = digest_columns(columns)
    buffers = {field: columns[field].ctypes.data for field in VALUES}
    for value in VALUES:
        for period in (*KERNEL_PERIODS, 2**64):
            result = pool.MOM(SYMBOL, '1m', START, START, period=period, value=value)
            assert result.mom.shape == (length,)
    after, _ = table_columns(pool, symbol=SYMBOL)
    assert digest_columns(after) == before, 'MOM modified the quotation table of the pool'
    assert {field: after[field].ctypes.data for field in VALUES} == buffers, 'the table swapped'
    assert len(source.requests) == 1, 'the result calls re-read the source'


def test_each_computation_returns_a_new_array_that_does_not_alias_the_source():
    pool = offline_pool(distinct_frame(LONG_HISTORY))
    columns, length = table_columns(pool)
    results = {period: pool.MOM(period=period, value='close') for period in KERNEL_PERIODS}
    for period, result in results.items():
        mom = result.mom
        assert isinstance(mom, np.ndarray) and mom.dtype == np.dtype('float64')
        assert mom.shape == (length,), f'period={period}: shape={mom.shape}'
        assert mom.flags['WRITEABLE'] and mom.flags['C_CONTIGUOUS'], f'period={period}'
        assert not any(np.shares_memory(mom, columns[field]) for field in VALUES), \
            f'period={period}: the result shares memory with the source table'
    buffers = {result.mom.ctypes.data for result in results.values()}
    assert len(buffers) == len(results), 'two parameter sets returned one result buffer'


# --------------------------------------------------------------- numbers on longer history

@pytest.mark.parametrize('period', [pytest.param(value, id=f'p{value}') for value in KERNEL_PERIODS])
def test_long_history_matches_the_scalar_oracle_for_every_field(period):
    frame = distinct_frame(LONG_HISTORY)
    pool = offline_pool(frame)
    columns, length = table_columns(pool)
    axis = time_of(frame)
    for field in VALUES:
        result = pool.MOM(period=period, value=field)
        values = columns[field]
        assert_mom(result, values, period, time_axis=axis, value=field,
                   label=f'n={length} {field} period={period}')
        assert first_finite_index(result.mom) == period, \
            f'{field}: the first finite bar is not index {period}'
        assert result.mom[-1] == values[-1] - values[-1 - period], \
            f'{field}: the last bar does not use the pair ({length - 1}, {length - 1 - period})'


def test_online_long_history_matches_the_scalar_oracle(online_pool):
    pool, _, rows = online_pool
    columns, length = table_columns(pool, symbol=SYMBOL)
    assert length == BARS_PER_DAY
    for period in (10, 252):
        for field in VALUES:
            result = pool.MOM(SYMBOL, '1m', START, START, period=period, value=field)
            values = columns[field]
            assert_mom(result, values, period, time_axis=row_axis(rows), value=field,
                       label=f'online n={length} {field} period={period}')
            assert first_finite_index(result.mom) == period
            assert result.mom[-1] == values[-1] - values[-1 - period]


@pytest.mark.parametrize('period, finite_count', [
    pytest.param(1, 999, id='p1'),
    pytest.param(999, 1, id='n-1'),
    pytest.param(1000, 0, id='n'),
    pytest.param(1001, 0, id='n+1'),
    pytest.param(2**64, 0, id='beyond-uint64'),
])
def test_warmup_prefix_is_exactly_min_period_of_n_bars(period, finite_count):
    count = 1_000
    frame = distinct_frame(count)
    pool = offline_pool(frame)
    columns, length = table_columns(pool)
    result = pool.MOM(period=period, value='close')
    warmup = min(int(period), count)
    expected_nan = np.zeros(count, dtype=bool)
    expected_nan[:warmup] = True
    problems = vector_problems(result.mom, mom_oracle(columns['close'], warmup))
    if not np.array_equal(np.isnan(result.mom), expected_nan):
        wrong = int(np.flatnonzero(np.isnan(result.mom) != expected_nan)[0])
        problems.append(f'nan mask boundary at index={wrong}, warmup={warmup}')
    if int(np.isfinite(result.mom).sum()) != finite_count:
        problems.append(f'finite count={int(np.isfinite(result.mom).sum())} expected {finite_count}')
    if first_finite_index(result.mom) != (None if finite_count == 0 else warmup):
        problems.append(f'first finite index={first_finite_index(result.mom)} expected {warmup}')
    if period == count - 1 and result.mom[-1] != columns['close'][-1] - columns['close'][0]:
        problems.append('the single finite bar is not x[n-1] - x[0]')
    if result.mom.shape != (count,):
        problems.append(f'shape={result.mom.shape} expected ({count},)')
    if dict(result.parameters)['period'] != int(period):
        problems.append(f'parameters={dict(result.parameters)}')
    assert not problems, f'period={period}: ' + '; '.join(problems)


@pytest.mark.parametrize('period', [
    pytest.param(3, id='p3'),
    pytest.param(7, id='p7'),
])
def test_empty_bars_nan_and_zero_volumes_follow_the_contract(period):
    frame = mixed_frame()
    pool = offline_pool(frame, restore_empty_bars=False)
    columns, length = table_columns(pool)
    axis = time_of(frame)

    close, volume = columns['close'], columns['volume']
    assert list(np.flatnonzero(np.isnan(close))) == sorted(EMPTY_BAR_ROWS), 'empty bars changed'
    assert list(np.flatnonzero(np.isnan(volume))) == sorted(NAN_VOLUME_ROWS), 'NaN bars changed'
    assert np.isfinite(volume).sum() == length - len(NAN_VOLUME_ROWS)

    for field in VALUES:
        result = pool.MOM(period=period, value=field)
        assert_mom(result, columns[field], period, time_axis=axis, value=field,
                   label=f'mixed n={length} {field} period={period}')

    # Contract spots, stated separately so a failure names the rule that broke.
    mom = pool.MOM(period=period, value='close').mom
    assert math.isnan(close[INTERIOR_EMPTY_ROW])
    assert math.isnan(mom[INTERIOR_EMPTY_ROW + period]), 'a NaN end of the pair gave a number'
    across = INTERIOR_EMPTY_ROW + 1
    assert math.isfinite(close[across]) and math.isfinite(close[across - period])
    assert math.isfinite(mom[across]), 'the NaN bar between finite ends poisoned the pair'
    assert mom[across] == close[across] - close[across - period]
    assert math.isnan(close[-1]) and math.isnan(mom[-1]), 'NaN on the last bar is not NaN'
    assert math.isfinite(mom[-1 - period]), 'a finite pair near the end became NaN'

    volumes = pool.MOM(period=period, value='volume').mom
    assert math.isnan(volume[NAN_VOLUME_ROWS[0]])
    assert math.isnan(volumes[NAN_VOLUME_ROWS[0] + period]), 'a NaN volume gave a number'
    zero_pairs = [row for row in ZERO_VOLUME_ROWS
                  if row >= period and volume[row - period] == 0.0]
    if zero_pairs:  # at period=3 the fixture pairs three of its zero-volume bars
        assert all(volumes[row] == 0.0 for row in zero_pairs), \
            f'a zero-minus-zero pair is not zero: {[(row, volumes[row]) for row in zero_pairs]}'
    zero_ends = [row for row in range(period, length)
                 if (volume[row] == 0.0) != (volume[row - period] == 0.0)
                 and not math.isnan(volume[row]) and not math.isnan(volume[row - period])]
    assert zero_ends, 'the fixture has no pair with exactly one zero end'
    assert all(volumes[row] == volume[row] - volume[row - period] for row in zero_ends)


@pytest.mark.parametrize('period, one_sided_exists, receivers_exist', [
    # A block of two zero bars every sixth bar: at period=1 a zero can pair with a neighbouring
    # zero and with a number, at period=6 the blocks line up so that every zero pairs with zero.
    pytest.param(1, True, True, id='p1-adjacent-and-single-zeros'),
    pytest.param(6, False, False, id='p6-aligned-zero-blocks'),
])
def test_zero_volume_bars_are_ordinary_numbers_for_the_kernel(period, one_sided_exists,
                                                              receivers_exist):
    frame = zero_volume_frame()
    pool = offline_pool(frame)  # the default restore path must keep a zero volume a zero
    columns, length = table_columns(pool)
    volume = columns['volume']
    assert np.isfinite(volume).all(), 'a zero volume was turned into a missing bar'
    zeros = np.flatnonzero(volume == 0.0)
    assert zeros.size == frame.shape[0] // 3, f'unexpected zero pattern: {zeros[:10]}'

    result = pool.MOM(period=period, value='volume')
    assert_mom(result, volume, period, time_axis=time_of(frame), value='volume',
               label=f'zero volumes period={period}')
    assert not np.isnan(result.mom[period:]).any(), 'NaN appeared away from the warmup prefix'
    both_zero = [row for row in zeros if row >= period and volume[row - period] == 0.0]
    assert both_zero, 'the fixture has no zero-minus-zero pair'
    assert all(result.mom[row] == 0.0 for row in both_zero)
    one_sided = [row for row in zeros if row >= period and volume[row - period] > 0.0]
    assert bool(one_sided) is one_sided_exists, \
        f'period={period}: the zero pattern changed, one_sided={one_sided[:5]}'
    assert all(result.mom[row] == -volume[row - period] for row in one_sided)
    receivers = [row + period for row in zeros
                 if row + period < length and volume[row + period] > 0.0]
    assert bool(receivers) is receivers_exist, f'period={period}: receivers={receivers[:5]}'
    assert all(result.mom[row] == volume[row] for row in receivers)


def test_a_clamped_very_large_period_does_not_leak_into_later_results():
    # Both cores must clamp `period >= n` to the history length; a clamped value that reaches
    # the metadata or the cache key, or a scratch buffer the next call reuses, is a defect.
    count = 2_000
    frame = distinct_frame(count)
    pool = offline_pool(frame)
    columns, length = table_columns(pool)
    axis = time_of(frame)
    huge = 2**64
    for warm in (huge, np.uint64(2**64 - 1)):
        result = pool.MOM(period=warm, value='close')
        assert result.mom.shape == (count,) and np.isnan(result.mom).all(), f'period={warm!r}'
        parameters = dict(result.parameters)
        assert type(parameters['period']) is int and parameters['period'] == int(warm), parameters
    for period in (1, count - 1, count, count + 1, 252):
        result = pool.MOM(period=period, value='volume')
        assert_mom(result, columns['volume'], period, time_axis=axis, value='volume',
                   label=f'after the clamped warm-up period={period}')
    all_nan = pool.MOM(period=huge, value='close')
    assert np.isnan(all_nan.mom).all() and all_nan.mom.shape == (count,)
    assert not vector_problems(all_nan.mom, pool.MOM(period=huge, value='close').mom)


INVALID_AT_LONG_HISTORY_PERIODS = [
    pytest.param(True, id='bool-true'),
    pytest.param(1.0, id='float-equal-one'),
    pytest.param(0, id='zero'),
    pytest.param(-3, id='negative'),
    pytest.param([2], id='unhashable-list'),
    pytest.param(np.array([2]), id='unhashable-array'),
]
INVALID_AT_LONG_HISTORY_VALUES = [
    pytest.param('Close', id='wrong-case'),
    pytest.param('price', id='unknown-field'),
    pytest.param(None, id='none'),
    pytest.param(['close'], id='unhashable-list'),
]


@pytest.mark.parametrize('period', INVALID_AT_LONG_HISTORY_PERIODS)
def test_invalid_period_is_rejected_before_a_long_history_is_touched(period):
    count = 2_000
    pool = offline_pool(distinct_frame(count))
    columns, _ = table_columns(pool)
    before = digest_columns(columns)
    warm_small = pool.MOM(period=252, value='close').mom.copy()
    warm_all_nan = pool.MOM(period=2**64, value='close').mom.copy()
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.MOM(period=period, value='close')
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert digest_columns(table_columns(pool)[0]) == before, 'a rejected call touched the table'
    assert not vector_problems(pool.MOM(period=252, value='close').mom, warm_small)
    assert np.array_equal(pool.MOM(period=2**64, value='close').mom, warm_all_nan, equal_nan=True)


@pytest.mark.parametrize('value', INVALID_AT_LONG_HISTORY_VALUES)
def test_invalid_value_is_rejected_before_a_long_history_is_touched(value):
    count = 2_000
    pool = offline_pool(distinct_frame(count))
    columns, _ = table_columns(pool)
    before = digest_columns(columns)
    warmed = {field: pool.MOM(period=252, value=field).mom.copy() for field in VALUES}
    with pytest.raises(LTIExceptionBadParameterValue) as caught:
        pool.MOM(period=252, value=value)
    assert 'unhashable' not in str(caught.value).lower(), 'failed on the internal cache key'
    assert digest_columns(table_columns(pool)[0]) == before, 'a rejected call touched the table'
    for field in VALUES:
        assert not vector_problems(pool.MOM(period=252, value=field).mom, warmed[field]), field


def test_the_offline_public_call_has_no_implementation_switch():
    # The contract forbids a user-visible switch between the two cores: only period and value
    # may reach the calculation, so an extra keyword must fail before any indicator runs.
    pool = offline_pool(distinct_frame(200))
    reference = mom_oracle(table_columns(pool)[0]['close'], 10)
    assert not vector_problems(pool.MOM(period=10, value='close').mom, reference)
    for switch in ('impl', 'engine', 'backend', 'numpy', 'numba', 'kernel'):
        for alias in ('numpy', True):
            with pytest.raises(TypeError):
                pool.MOM(period=10, value='close', **{switch: alias})
    assert not vector_problems(pool.MOM(period=10, value='close').mom, reference)


def test_the_online_public_call_has_no_implementation_switch(online_pool):
    pool, _, rows = online_pool
    reference = mom_oracle(row_column(rows, VALUES.index('close') + 1), 10)
    computed = pool.MOM(SYMBOL, '1m', START, START, period=10, value='close').mom
    assert not vector_problems(computed, reference)
    for switch in ('impl', 'engine', 'backend', 'numpy', 'numba', 'kernel'):
        for alias in ('numpy', True):
            with pytest.raises(TypeError):
                pool.MOM(SYMBOL, '1m', START, START, period=10, value='close', **{switch: alias})
    assert not vector_problems(pool.MOM(SYMBOL, '1m', START, START, period=10, value='close').mom,
                               reference)


# ------------------------------------------------------------- the cache and the measurement

def test_a_repeated_public_call_is_a_cache_hit_the_benchmark_must_exclude(online_pool):
    # TASK-037 requires the public offline MOM to compute on every measured call. This control
    # shows what a measurement must avoid: an identical repeat returns the warmed result and
    # does not recompute, while a new parameter set really does run the core again. No timing
    # is involved: the table itself is mutated, so only recomputation can reveal the change.
    pool, source, _ = online_pool
    columns, length = table_columns(pool, symbol=SYMBOL)
    assert columns['close'].flags['WRITEABLE'], 'this control needs the unprotected table'
    warm = pool.MOM(SYMBOL, '1m', START, START, period=10, value='close')
    warmed_value = float(warm.mom[1000])
    requests = len(source.requests)

    columns['close'][1000] += 1234.0
    identical = pool.MOM(SYMBOL, '1m', START, START, period=10, value='close')
    assert float(identical.mom[1000]) == warmed_value, (
        'the identical call recomputed from the mutated table: the result cache the contract '
        'relies on is gone, so the benchmark premise has to be re-checked')
    recomputed = pool.MOM(SYMBOL, '1m', START, START, period=11, value='close')
    assert recomputed.mom[1000] == columns['close'][1000] - columns['close'][989], \
        'a new period did not run the core on the current table'
    assert len(source.requests) == requests, 'a cached or computed call re-read the source'
    assert vector_problems(identical.mom, recomputed.mom), 'two periods returned one answer'


# ------------------------------------------------ the alternative core and the comparison's bite

def buffer_digest(*arrays):
    digest = hashlib.sha256()
    for array in arrays:
        digest.update(np.ascontiguousarray(array, dtype=np.float64).tobytes())
    return digest.hexdigest()


def numpy_kernel_of_the_spec(values, period):
    """The alternative core TASK-037 measures, written from the specification sentence: one new
    float64 array, NaN in the prefix, `np.subtract(values[p:], values[:-p], out=result[p:])`.

    It appears exactly once, as a second candidate that must satisfy the same independent
    oracle. No number of the shipped module is ever compared against it, so whichever core the
    measurements select, the expectations of this file stay unchanged.
    """
    source = np.asarray(values, dtype=np.float64)
    length = source.size
    result = np.empty(length, dtype=np.float64)
    warmup = period if period < length else length
    result[:warmup] = np.nan
    if period < length:
        np.subtract(source[period:], source[:-period], out=result[period:])
    return result


SPEC_KERNEL_CASES = [
    pytest.param(lambda: np.asarray(CLOSE_MANUAL, dtype=np.float64), 2, id='manual-close-p2'),
    pytest.param(lambda: np.asarray(CLOSE_MANUAL, dtype=np.float64), 1, id='manual-close-p1'),
    pytest.param(lambda: np.asarray(VOLUME_MANUAL, dtype=np.float64), 2, id='manual-volume-p2'),
    pytest.param(lambda: np.arange(6, dtype=np.float64) + 10.0, 6, id='period-equals-n'),
    pytest.param(lambda: np.arange(6, dtype=np.float64) + 10.0, 7, id='period-exceeds-n'),
    pytest.param(lambda: np.arange(6, dtype=np.float64) + 10.0, 2**64, id='period-beyond-uint64'),
]


@pytest.mark.parametrize('source, period', SPEC_KERNEL_CASES)
def test_the_spec_numpy_form_satisfies_the_same_scalar_oracle(source, period):
    values = source()
    expected = mom_oracle(values, min(int(period), values.size))
    problems = vector_problems(numpy_kernel_of_the_spec(values, int(period)), expected)
    assert not problems, f'{values[:3]} period={period}: ' + '; '.join(problems)


def test_the_spec_numpy_form_runs_on_the_read_only_offline_table():
    pool = offline_pool(mixed_frame())
    columns, length = table_columns(pool)
    for field in VALUES:
        column = columns[field]
        assert not column.flags['WRITEABLE'], 'the contract input is the protected table'
        for period in (3, 7, 252):
            problems = vector_problems(numpy_kernel_of_the_spec(column, period),
                                       mom_oracle(column, period))
            assert not problems, f'{field} period={period}: ' + '; '.join(problems)


def test_the_spec_numpy_form_leaves_its_input_alone():
    source = np.array(zero_volume_frame(120).volume.to_numpy(dtype=np.float64))
    before = buffer_digest(source)
    result = numpy_kernel_of_the_spec(source, 6)
    assert buffer_digest(source) == before, 'the described form wrote into its input'
    assert not np.shares_memory(result, source), 'the described form returned the input buffer'


def kernel_with_shifted_output(values, period):
    """Defect: the tail is written from `p + 1`, so bar `p` keeps NaN and every pair shifts."""
    source = np.asarray(values, dtype=np.float64)
    length = source.size
    result = np.empty(length, dtype=np.float64)
    result[:min(period, length)] = np.nan
    if period + 1 < length:
        np.subtract(source[period + 1:], source[:-period - 1], out=result[period + 1:])
    return result


def kernel_without_a_nan_prefix(values, period):
    """Defect: the warmup is zeroed instead of filled with NaN, hiding a missing first pair."""
    source = np.asarray(values, dtype=np.float64)
    length = source.size
    result = np.zeros(length, dtype=np.float64)
    if period < length:
        np.subtract(source[period:], source[:-period], out=result[period:])
    return result


def kernel_with_the_wrong_out_slice(values, period):
    """Defect: the difference is written to `result[:n - p]` instead of `result[p:]`."""
    source = np.asarray(values, dtype=np.float64)
    length = source.size
    result = np.full(length, np.nan, dtype=np.float64)
    if period < length:
        np.subtract(source[period:], source[:-period], out=result[:length - period])
    return result


def kernel_in_place_of_the_source(values, period):
    """Defect: the input buffer is reused as the output, destroying the pool's own table.

    NumPy buffers the overlap, so the returned numbers stay correct: only the destroyed input
    reveals it. That is why this file also digests the table, on both of its paths.
    """
    source = np.asarray(values, dtype=np.float64)  # writeable input: the quotation table's case
    length = source.size
    if period < length:
        np.subtract(source[period:], source[:-period], out=source[period:])
    source[:min(period, length)] = np.nan
    return source


def kernel_masking_zero_volumes(values, period):
    """Defect: a mask borrowed from a ratio indicator leaves a zero endpoint at NaN."""
    source = np.asarray(values, dtype=np.float64)
    length = source.size
    result = np.full(length, np.nan, dtype=np.float64)
    if period < length:
        np.subtract(source[period:], source[:-period], out=result[period:],
                    where=source[:-period] != 0.0)
    return result


def comparison_defect_sources():
    """Real LTI tables of both paths: short, long, with NaN, with zeros, and all five fields."""
    offline = table_columns(offline_pool(mixed_frame()))[0]
    long_table = table_columns(offline_pool(distinct_frame(LONG_HISTORY)))[0]
    zeros = table_columns(offline_pool(zero_volume_frame()))[0]
    return [('mixed-close', offline['close'], 3), ('mixed-volume', offline['volume'], 3),
            ('mixed-volume', offline['volume'], 7), ('long-close', long_table['close'], 252),
            ('long-volume', long_table['volume'], 10), ('zero-volume', zeros['volume'], 6),
            ('zero-volume', zeros['volume'], 1)]


def test_comparison_catches_a_shifted_numpy_output_slice():
    for label, values, period in comparison_defect_sources():
        defects = vector_problems(kernel_with_shifted_output(values, period),
                                  mom_oracle(values, period))
        assert defects, f'{label} period={period}: a one bar shift went unnoticed'


def test_comparison_catches_a_kernel_without_a_nan_prefix():
    caught = 0
    for label, values, period in comparison_defect_sources():
        defects = vector_problems(kernel_without_a_nan_prefix(values, period),
                                  mom_oracle(values, period))
        assert defects and 'nan_mask' in defects[0], \
            f'{label} period={period}: a zeroed warmup went unnoticed: {defects}'
        caught += 1
    assert caught == len(comparison_defect_sources())


def test_comparison_catches_a_kernel_written_into_the_wrong_out_slice():
    for label, values, period in comparison_defect_sources():
        defects = vector_problems(kernel_with_the_wrong_out_slice(values, period),
                                  mom_oracle(values, period))
        assert defects, f'{label} period={period}: the misplaced tail went unnoticed'


def test_comparison_catches_a_kernel_written_into_its_own_input():
    # The numbers of an in-place core stay correct (NumPy buffers the overlap), so the scalar
    # oracle alone cannot see this defect. The digest of the source table is the check that
    # bites, which is what `test_mom_does_not_write_into_the_writeable_online_table` uses.
    pool = offline_pool(zero_volume_frame(120))
    volume = table_columns(pool)[0]['volume']
    for period in (1, 6):
        reference = mom_oracle(volume, period)
        source = np.array(volume, dtype=np.float64)  # writeable, like the quotation table
        before = buffer_digest(source)
        result = kernel_in_place_of_the_source(source, period)
        assert result is source and np.shares_memory(result, source), \
            'the defect under test no longer writes into its input'
        assert buffer_digest(source) != before, 'the input survived: this control proves nothing'
        finite = ~np.isnan(result) & ~np.isnan(reference)
        assert np.array_equal(result[finite], reference[finite]), \
            f'period={period}: the oracle would have caught it, so the digest control is moot'


def test_the_writeable_quotation_table_is_guarded_by_the_same_digest_control(online_pool):
    # The same defect on the table LTI keeps between calls: the digest catches it, and the
    # damage is not confined to one answer, because the next call reads the rewritten table.
    pool, _, rows = online_pool
    columns, _ = table_columns(pool, symbol=SYMBOL)
    source = columns['close']
    assert source.flags['WRITEABLE']
    before = digest_columns(columns)
    pristine = row_column(rows, VALUES.index('close') + 1)
    kernel_in_place_of_the_source(source, 10)
    assert digest_columns(table_columns(pool, symbol=SYMBOL)[0]) != before, \
        'the digest control cannot see an in-place core'
    damaged = pool.MOM(SYMBOL, '1m', START, START, period=10, value='close').mom
    assert not vector_problems(damaged, mom_oracle(source, 10)), \
        'a later call ignored the rewritten table, so this guard would be moot'
    assert vector_problems(damaged, mom_oracle(pristine, 10)), \
        'the rewritten table did not reach the next indicator result'


def test_comparison_catches_a_zero_volume_treated_as_a_missing_bar():
    for label, values, period in comparison_defect_sources():
        if not np.any(np.asarray(values, dtype=np.float64) == 0.0):
            continue
        defective = kernel_masking_zero_volumes(values, period)
        defects = vector_problems(defective, mom_oracle(values, period))
        assert defects, f'{label} period={period}: a masked zero volume went unnoticed'
        expected_nan = np.isnan(mom_oracle(values, period))
        assert np.isnan(defective).sum() > expected_nan.sum(), \
            f'{label}: the defect added no NaN, so the control is vacuous'


def test_the_read_only_offline_table_stops_an_in_place_kernel():
    # Why the two tables cannot be measured with one description: the shared offline table is
    # protected, so an in-place core fails loudly there and silently corrupts the quotation
    # table. `test_mom_does_not_write_into_the_writeable_online_table` covers the second half.
    pool = offline_pool(distinct_frame(200))
    close = table_columns(pool)[0]['close']
    assert not close.flags['WRITEABLE']
    assert not close[10:].flags['WRITEABLE'], 'a slice of the table became writeable'
    fresh = np.full(close.size, np.nan, dtype=np.float64)
    with pytest.raises(ValueError):
        np.subtract(close[10:], close[:-10], out=close[10:])
    np.subtract(close[10:], close[:-10], out=fresh[10:])
    assert not np.isnan(fresh[10:]).any(), 'a read-only input cannot be subtracted into a buffer'
    assert np.isnan(fresh[:10]).all(), 'out= wrote outside the slice it was given'
