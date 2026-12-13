"""Moving-average dispatcher checks for the 'emaw' and 'mmaw' warm-up modes.

The semantics are the sequential warm-up of pyita 9ab9f15 `src/pyita/move_average.py`:
starting at the first known value, the initial mean is updated over the window with the
new-value weight 1 / (i + 1) for i = 1 .. period - 1; the first result sits at the end of
that window and the recurrence continues with alpha = 2 / (period + 1) for 'emaw' or
alpha = 1 / period for 'mmaw'. pyita is a read-only specification here and is never
imported: every expectation is recomputed by the independent pure-Python loops below and
compared bit for bit, so a batch `sum / period` seed (the 'ema'/'mma' rule), a first-value
seed (the 'ema0'/'mma0' rule) or a reordered warm-up cannot pass as the sequential rule
on order-sensitive inputs.

Masks follow pyita as well: leading NaN bars keep the result NaN until the window ends;
an all-NaN series answers as all NaN without an exception; a known-value history shorter
than `period` raises `LTIExceptionTooLittleData`; a NaN inside the warm-up window poisons
the seed, and a poisoned seed restarts the recurrence at the first known bar exactly like
the reference `ema_calculate` fallback. The six pre-existing MA types, the type codes and
the unknown-type errors must keep their earlier answers.
"""
import math

import matplotlib
matplotlib.use('Agg', force=True)
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooLittleData
from live_trading_indicators.move_average import MA_Type, ma_calculate

NAN = math.nan
MINUTE = np.timedelta64(1, 'm')

TYPE_CODES = (('ema', 1), ('sma', 2), ('mma', 3), ('ema0', 4), ('mma0', 5),
              ('wma', 6), ('emaw', 7), ('mmaw', 8))
ALL_TYPES = tuple(name for name, _ in TYPE_CODES)
NEW_TYPES = ('emaw', 'mmaw')


def alpha_for(ma_name, period):
    if ma_name == 'emaw':
        return 2.0 / (period + 1)
    if ma_name == 'mmaw':
        return 1.0 / period
    raise AssertionError(f'not a warm-up type: {ma_name}')


class OracleTooShort(Exception):
    """The reference raises TooLittleData; the oracle signals it to the caller instead."""


# ------------------------------------------------------------------------------- oracles

def first_known(source):
    for index, value in enumerate(source):
        if not math.isnan(value):
            return index
    return len(source)


def sequential_seed(source, period, start):
    """The pyita warm-up: weight 1 / (i + 1) for the new value at step i = 1 .. period - 1."""
    seed = source[start]
    for i in range(1, period):
        k = 1.0 / (i + 1)
        seed = source[start + i] * k + seed * (1.0 - k)
    return seed


def run_recurrence(source, alpha, seed, seed_index):
    result = [NAN] * len(source)
    result[seed_index] = seed
    for index in range(seed_index + 1, len(source)):
        result[index] = source[index] * alpha + result[index - 1] * (1.0 - alpha)
    return np.array(result, dtype=np.float64)


def warmup_oracle(values, period, alpha, *, allow_all_nan=False, allow_short=False):
    """Independent scalar reference for 'emaw'/'mmaw', including the pyita masks."""
    source = [float(value) for value in values]
    start = first_known(source)
    if start >= len(source):
        if allow_all_nan:
            return np.full(len(source), NAN, dtype=np.float64)
        raise AssertionError('all-NaN series must be requested explicitly')
    if len(source) < start + period:
        if not allow_short:
            raise OracleTooShort(f'data length {len(source)} < {start + period}')
        return None
    seed = sequential_seed(source, period, start)
    if math.isnan(seed):
        # A poisoned seed behaves exactly like 'no seed known': the reference
        # ema_calculate restarts from the first known bar, not from the window end.
        return run_recurrence(source, alpha, source[start], start)
    return run_recurrence(source, alpha, seed, start + period - 1)


def sma_seed_oracle(values, period, alpha):
    """Mutant: the batch-mean seed of 'ema'/'mma', summed left to right. Must differ
    from the sequential rule on order-sensitive inputs, never match it everywhere."""
    source = [float(value) for value in values]
    start = first_known(source)
    if start >= len(source) or len(source) < start + period:
        return None
    total = 0.0
    for value in source[start:start + period]:
        total += value
    return run_recurrence(source, alpha, total / period, start + period - 1)


def first_value_oracle(values, period, alpha):
    """Mutant: the 'ema0'/'mma0' first-value seed. Must differ from the warm-up modes."""
    source = [float(value) for value in values]
    start = first_known(source)
    if start >= len(source):
        return None
    return run_recurrence(source, alpha, source[start], start)


def legacy_oracle(values, ma_name, period):
    """Scalar references for the six pre-existing types; compared with a tight tolerance
    because the shipped kernels legitimately use NumPy batch summation inside the seed."""
    source = [float(value) for value in values]
    start = first_known(source)
    if ma_name == 'sma':
        result = [NAN] * len(source)
        for index in range(len(source)):
            if index + 1 < period:
                continue
            window = source[index - period + 1:index + 1]
            if any(math.isnan(value) for value in window):
                continue
            result[index] = sum(window) / period
        return np.array(result, dtype=np.float64)
    if start >= len(source):
        return np.full(len(source), NAN, dtype=np.float64)
    if ma_name in ('ema', 'mma'):
        seed = sum(source[start:start + period]) / period
        alpha = 2.0 / (period + 1) if ma_name == 'ema' else 1.0 / period
        if math.isnan(seed):
            # Same fallback as the shared kernel: a NaN seed restarts at the first known bar.
            return run_recurrence(source, alpha, source[start], start)
        return run_recurrence(source, alpha, seed, start + period - 1)
    alpha = 2.0 / (period + 1) if ma_name == 'ema0' else 1.0 / period
    return run_recurrence(source, alpha, source[start], start)


def wma_scalar_oracle(values, period):
    source = [float(value) for value in values]
    known = [value for value in source if not math.isnan(value)]
    result = [NAN] * len(source)
    if len(known) < period:
        return np.array(result, dtype=np.float64)
    divisor = period * (period + 1) / 2.0
    gathered = 0
    last = NAN
    for index, value in enumerate(source):
        if not math.isnan(value):
            gathered += 1
            if gathered >= period:
                window = [k for k in source[:index + 1] if not math.isnan(k)][-period:]
                last = sum((weight + 1) * observation
                           for weight, observation in enumerate(window)) / divisor
        result[index] = last
    return np.array(result, dtype=np.float64)


# --------------------------------------------------------------------------- comparisons

def assert_exact(actual, expected, label):
    assert isinstance(actual, np.ndarray), f'{label}: expected ndarray, got {type(actual)}'
    assert actual.dtype == np.float64, f'{label}: dtype {actual.dtype} != float64'
    assert actual.shape == expected.shape, f'{label}: shape {actual.shape} != {expected.shape}'
    assert np.array_equal(np.isnan(actual), np.isnan(expected)), \
        f'{label}: nan mask {list(np.isnan(actual))} != {list(np.isnan(expected))}'
    finite = ~np.isnan(expected)
    assert np.array_equal(actual[finite], expected[finite]), \
        f'{label}: finite values differ\n actual={actual}\n oracle={expected}'


def assert_close(actual, expected, label, atol=1e-12, rtol=1e-12):
    assert isinstance(actual, np.ndarray), f'{label}: expected ndarray, got {type(actual)}'
    assert actual.dtype == np.float64, f'{label}: dtype {actual.dtype} != float64'
    assert actual.shape == expected.shape, f'{label}: shape {actual.shape} != {expected.shape}'
    assert np.array_equal(np.isnan(actual), np.isnan(expected)), \
        f'{label}: nan mask {list(np.isnan(actual))} != {list(np.isnan(expected))}'
    finite = ~np.isnan(expected)
    if finite.any():
        assert np.allclose(actual[finite], expected[finite], atol=atol, rtol=rtol), \
            f'{label}: values differ\n actual={actual}\n oracle={expected}'


# ------------------------------------------------------------------------------- fixtures

def frame_of(closes, volumes=None):
    closes = np.asarray(closes, dtype=np.float64)
    length = closes.size
    if volumes is None:
        volumes = np.arange(1.0, length + 1.0)
    opening = closes + 1.0
    return pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=length, freq=pd.to_timedelta(MINUTE)),
        'open': opening,
        'high': np.fmax(opening, closes) + 2.0,
        'low': np.fmin(opening, closes) - 0.5,
        'close': closes,
        'volume': np.asarray(volumes, dtype=np.float64),
    })


def offline_pool(frame):
    return lti.Indicators(frame, print_log=False)


def source_column(frame, field='close'):
    pool = offline_pool(frame)
    ohlcv = pool.OHLCV.full_data(None, pool.offline_timeframe)
    return np.asarray(ohlcv.data[field], dtype=np.float64)


SERIES = {
    'clean': [1., 2., 3., 6., 4., 8., 5.5],
    'leading_nan': [NAN, NAN, 1., 2., 3., 6., 4.],
    'gap_inside_window': [1., NAN, 3., 6., 2.],
    'gap_after_warmup': [1., 2., 3., 6., NAN, 4., 5.],
    'zero_and_negative': [-2., 0., 3.5, -1., 7., 0.],
    'order_sensitive': [0.1, 0.2, 0.3, 0.4, 0.5, 0.25],
}


# -------------------------------------------------------------------------- enum and cast

@pytest.mark.parametrize('name,code', TYPE_CODES)
def test_type_names_keep_their_numeric_codes(name, code):
    assert MA_Type[name].value == code
    assert MA_Type.cast(name) is MA_Type[name]


def test_cast_rejects_an_unknown_name():
    with pytest.raises(ValueError, match='Unknown move average type: no-such-ma'):
        MA_Type.cast('no-such-ma')


def test_dispatcher_rejects_a_foreign_ma_type():
    with pytest.raises(ValueError, match='Bad ma_type value'):
        ma_calculate(np.array([1., 2., 3.]), 2, 'not-an-enum-member')


# --------------------------------------------------------------------------- dispatcher

def test_acceptance_vectors_are_exact_on_the_shared_dispatcher():
    """[1, 2, 3, 6] with period 3 -> [NaN, NaN, 2, 4] and [NaN, NaN, 2, 10 / 3]."""
    values = np.array([1., 2., 3., 6.])
    emaw = ma_calculate(values, 3, MA_Type.cast('emaw'))
    mmaw = ma_calculate(values, 3, MA_Type.cast('mmaw'))
    assert_exact(emaw, np.array([NAN, NAN, 2., 4.]), 'emaw acceptance vector')
    assert_exact(mmaw, np.array([NAN, NAN, 2., 10.0 / 3.0]), 'mmaw acceptance vector')


@pytest.mark.parametrize('ma_name', NEW_TYPES)
@pytest.mark.parametrize('series', list(SERIES))
@pytest.mark.parametrize('period', (1, 2, 3, 4))
def test_dispatcher_matches_the_sequential_oracle_bit_for_bit(ma_name, series, period):
    values = np.array(SERIES[series], dtype=np.float64)
    expected = warmup_oracle(SERIES[series], period, alpha_for(ma_name, period))
    assert_exact(ma_calculate(values, period, MA_Type.cast(ma_name)), expected,
                 f'{ma_name} period={period} on {series}')


def test_warmup_is_the_sequential_rule_not_a_batch_sum():
    """On [0.1, 0.2, 0.3, ...] the sequential seed and `sum / period` differ in the last
    bit; the dispatcher must follow pyita, so the batch-seed mutant cannot match."""
    values = np.array(SERIES['order_sensitive'], dtype=np.float64)
    for ma_name in NEW_TYPES:
        alpha = alpha_for(ma_name, 3)
        actual = ma_calculate(values, 3, MA_Type.cast(ma_name))
        sequential = warmup_oracle(SERIES['order_sensitive'], 3, alpha)
        batch_seed = sma_seed_oracle(SERIES['order_sensitive'], 3, alpha)
        assert_exact(actual, sequential, f'{ma_name} sequential seed')
        assert not np.array_equal(actual, batch_seed), \
            f'{ma_name}: the batch-mean seed silently matched the sequential rule'
        finite = ~np.isnan(sequential)
        first_diff = int(np.flatnonzero(finite & (actual != batch_seed))[0])
        assert first_diff == 2, 'the seeds must already diverge at the first result'


def test_warmup_differs_from_the_first_value_seed():
    values = np.array([1., 2., 3., 6., 4., 8.])
    for ma_name in NEW_TYPES:
        alpha = alpha_for(ma_name, 3)
        actual = ma_calculate(values, 3, MA_Type.cast(ma_name))
        mutant = first_value_oracle([1., 2., 3., 6., 4., 8.], 3, alpha)
        assert not np.array_equal(actual, mutant), \
            f'{ma_name}: silently identical to the {ma_name[:2]}0 rule'


def test_period_one_starts_at_the_first_known_bar():
    values = np.array([NAN, 5., 7., NAN, 11.], dtype=np.float64)
    for ma_name in NEW_TYPES:
        expected = warmup_oracle([NAN, 5., 7., NAN, 11.], 1, alpha_for(ma_name, 1))
        assert_exact(ma_calculate(values, 1, MA_Type.cast(ma_name)), expected,
                     f'{ma_name} period=1')
        result = ma_calculate(values, 1, MA_Type.cast(ma_name))
        assert np.isnan(result[0]), 'a leading NaN bar must stay NaN'
        assert result[1] == 5., 'period 1 seeds with the first known value'


def test_leading_nan_shifts_the_whole_window():
    """The window counts observations, not calendar bars: it starts at the first known
    value, so the first result lands two bars later than on a gap-free series."""
    values = np.array([NAN, NAN, 1., 2., 3., 6.], dtype=np.float64)
    expected = np.array([NAN, NAN, NAN, NAN, 2., 4.])
    assert_exact(ma_calculate(values, 3, MA_Type.cast('emaw')), expected, 'leading NaN emaw')


def test_all_nan_series_answers_all_nan_without_an_exception():
    """The pyita rule for 'emaw'/'mmaw': a fully unknown series is an all-NaN answer,
    unlike 'ema'/'mma', which keep raising TooLittleData for the same input."""
    values = np.full(5, NAN, dtype=np.float64)
    for ma_name in NEW_TYPES:
        expected = warmup_oracle([NAN] * 5, 3, alpha_for(ma_name, 3), allow_all_nan=True)
        assert_exact(ma_calculate(values, 3, MA_Type.cast(ma_name)), expected,
                     f'{ma_name} all-NaN series')
    with pytest.raises(LTIExceptionTooLittleData):
        ma_calculate(values, 3, MA_Type.cast('ema'))


def test_short_known_history_raises_too_little_data():
    for values in ([1., 2.], [NAN, 1., 2.], [NAN, NAN, 1.]):
        for ma_name in NEW_TYPES:
            with pytest.raises(LTIExceptionTooLittleData):
                ma_calculate(np.array(values, dtype=np.float64), 3, MA_Type.cast(ma_name))
            expected = warmup_oracle(values, 3, alpha_for(ma_name, 3), allow_short=True)
            assert expected is None, 'the oracle must have wanted the same exception'


def test_nan_inside_the_warmup_window_poisons_then_restarts_at_the_first_known_bar():
    """[1, NaN, 3, 6] with period 3: the seed becomes NaN and the reference kernel falls
    back to restarting at the first known bar, so the answer is [1, NaN, NaN, NaN]."""
    values = np.array([1., NAN, 3., 6.], dtype=np.float64)
    expected = warmup_oracle([1., NAN, 3., 6.], 3, alpha_for('emaw', 3))
    assert expected[0] == 1. and all(math.isnan(v) for v in expected[1:]), \
        'the documented pyita fallback changed inside the oracle'
    assert_exact(ma_calculate(values, 3, MA_Type.cast('emaw')), expected, 'poisoned seed')


# ------------------------------------------------------------------ previous MA unchanged

@pytest.mark.parametrize('ma_name', ('ema', 'sma', 'mma', 'ema0', 'mma0'))
@pytest.mark.parametrize('series', list(SERIES))
@pytest.mark.parametrize('period', (1, 3))
def test_previous_types_keep_their_numbers(ma_name, series, period):
    values = np.array(SERIES[series], dtype=np.float64)
    expected = legacy_oracle(SERIES[series], ma_name, period)
    assert_close(ma_calculate(values, period, MA_Type.cast(ma_name)), expected,
                 f'legacy {ma_name} period={period} on {series}')


@pytest.mark.parametrize('series', ('clean', 'leading_nan', 'gap_after_warmup'))
def test_previous_wma_keeps_its_numbers(series):
    values = np.array(SERIES[series], dtype=np.float64)
    expected = wma_scalar_oracle(SERIES[series], 3)
    assert_close(ma_calculate(values, 3, MA_Type.cast('wma')), expected, 'legacy wma')


# ------------------------------------------------------------------- public indicator API

@pytest.mark.parametrize('ma_name', NEW_TYPES)
@pytest.mark.parametrize('numpy_first', (True, False))
@pytest.mark.parametrize('period,values', (
    (np.int8(127), [1.] * 127 + [65.]),
    (np.uint64(3), [1., 2., 3., 6.]),
    (np.int8(3), [NAN] * 128 + [1., 2., 3., 6.]),
), ids=('narrow-alpha', 'unsigned-index', 'leading-nan-index'))
def test_numpy_integer_period_matches_python_int_in_both_cache_orders(ma_name, numpy_first, period, values):
    frame = frame_of(values)
    pool = lti.Indicators(frame, print_log=False, restore_empty_bars=False)
    python_period = int(period)
    expected = warmup_oracle(values, python_period, alpha_for(ma_name, python_period))
    periods = (period, python_period) if numpy_first else (python_period, period)
    for given_period in periods:
        out = pool.MA(period=given_period, ma_type=ma_name)
        assert_exact(out.move_average, expected, f'{ma_name} with {type(given_period).__name__}')
        np.testing.assert_array_equal(out.time, np.asarray(frame['time'], dtype='datetime64[ms]'))
    if ma_name == 'emaw' and python_period == 127:
        assert out.move_average[-1] == 2.0


@pytest.mark.parametrize('ma_name', NEW_TYPES)
def test_numpy_integer_period_keeps_the_short_history_error_after_leading_nan(ma_name):
    pool = lti.Indicators(frame_of([NAN] * 128 + [1., 2.]), print_log=False, restore_empty_bars=False)
    for period in (np.int8(3), 3):
        with pytest.raises(LTIExceptionTooLittleData, match='data length 130 < 131'):
            pool.MA(period=period, ma_type=ma_name)


def test_ma_indicator_matches_the_shared_dispatcher():
    frame = frame_of([1., 2., 3., 6., 4., 8.])
    column = source_column(frame)
    pool = offline_pool(frame)
    for ma_name in ALL_TYPES:
        via_indicator = pool.MA(period=3, value='close', ma_type=ma_name).move_average
        via_dispatcher = ma_calculate(column, 3, MA_Type.cast(ma_name))
        assert_exact(via_indicator, via_dispatcher, f'MA indicator {ma_name}')


def test_ma_indicator_acceptance_vectors():
    frame = frame_of([1., 2., 3., 6.])
    pool = offline_pool(frame)
    assert_exact(pool.MA(period=3, ma_type='emaw').move_average,
                 np.array([NAN, NAN, 2., 4.]), 'MA indicator emaw')
    assert_exact(pool.MA(period=3, ma_type='mmaw').move_average,
                 np.array([NAN, NAN, 2., 10.0 / 3.0]), 'MA indicator mmaw')


def test_adl_composite_uses_the_warmup_dispatcher():
    """Every bar has CLV 1, so adl = cumsum(volume) = [0.1, 0.3, 0.6]: the seed of the
    mmaw window is sequential-rule sensitive and must not equal `(0.1+0.3+0.6)/3`."""
    closes = [1., 1., 1.]
    volumes = [0.1, 0.2, 0.3]
    frame = pd.DataFrame({
        'time': pd.date_range('2024-01-01', periods=3, freq=pd.to_timedelta(MINUTE)),
        'open': [0.5, 0.5, 0.5],
        'high': closes,
        'low': [0., 0., 0.],
        'close': closes,
        'volume': volumes,
    })
    out = offline_pool(frame).ADL(ma_period=3, ma_type='mmaw')
    adl = [0.1, 0.3, 0.6]
    assert_close(out.adl, np.cumsum([0.1, 0.2, 0.3]), 'adl line')
    expected = warmup_oracle(adl, 3, alpha_for('mmaw', 3))
    assert_exact(out.adl_smooth, expected, 'adl_smooth mmaw')
    assert expected[2] != (0.1 + 0.3 + 0.6) / 3.0, 'the crafted series lost its order sensitivity'
    assert out.adl_smooth[2] != (0.1 + 0.3 + 0.6) / 3.0, \
        'adl_smooth silently used the batch-mean seed'


def test_macd_composite_uses_the_warmup_dispatcher_on_both_sides():
    closes = [101., 99., 104., 102., 107., 105., 110., 108., 113., 111.]
    frame = frame_of(closes)
    pool = offline_pool(frame)
    short = warmup_oracle(closes, 3, alpha_for('emaw', 3))
    long = warmup_oracle(closes, 5, alpha_for('emaw', 5))
    macd = short - long
    signal = warmup_oracle(list(macd), 2, alpha_for('mmaw', 2))
    out = pool.MACD(period_short=3, period_long=5, period_signal=2,
                    ma_type='emaw', ma_type_signal='mmaw')
    assert_exact(out.macd, macd, 'MACD macd with emaw legs')
    assert_exact(out.signal, signal, 'MACD signal with mmaw')
    assert_exact(out.hist, macd - signal, 'MACD hist')


def test_unknown_ma_type_is_an_error_through_the_indicator():
    frame = frame_of([1., 2., 3., 4.])
    with pytest.raises(ValueError, match='Unknown move average type: nope'):
        offline_pool(frame).MA(period=2, ma_type='nope')
