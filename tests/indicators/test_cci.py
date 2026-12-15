"""CCI default-period regressions written against the public API only.

The locked fact: calling CCI without a period answers exactly like CCI(period=20),
the shared default with pyita. Explicit periods, the formula, the NaN behaviour and
the `cci` output series stay as they are, so every check compares a public call with
either another public call or a scalar oracle that shares nothing with production
code. All data is generated locally in memory; no source, network or database.
"""
import hashlib

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue, LTIExceptionTooLittleData

START = np.datetime64('2022-07-01T00:00', 'ms')
DEFAULT_PERIOD = 20


def varying_frame(count=48):
    """Deterministic dyadic bars where every bar moves: no zero MAD after the warm-up."""
    k = np.arange(count)
    close = 100.25 + ((k.astype(np.float64) * 7919) % 61)
    return pd.DataFrame({
        'time': START + k * np.timedelta64(1, 'h'),
        'open': close + (k % 3) - 1, 'high': close + 2.0, 'low': close - 2.0,
        'close': close, 'volume': 10.0 + k % 7,
    })


def constant_frame(count=40, value=100.0):
    """Constant prices: every full window has a zero mean absolute deviation."""
    k = np.arange(count)
    return pd.DataFrame({
        'time': START + k * np.timedelta64(1, 'h'),
        'open': value, 'high': value, 'low': value, 'close': value, 'volume': 5.0,
    })


def offline_pool(frame):
    return lti.Indicators(frame, print_log=False)


def cci_oracle(high, low, close, period):
    """Scalar commodity channel index: typical price, mean, mean absolute deviation.

    Positions before the first full window and positions whose window has a zero
    mean absolute deviation answer 0.0, the accepted mask of the production body.
    """
    typical = [(float(h) + float(l) + float(c)) / 3.0 for h, l, c in zip(high, low, close)]
    out = []
    for index in range(len(typical)):
        if index < period - 1:
            out.append(0.0)
            continue
        window = typical[index - period + 1:index + 1]
        sma = sum(window) / period
        mad = sum(abs(value - sma) for value in window) / period
        out.append(0.0 if mad == 0.0 else (typical[index] - sma) / mad / 0.015)
    return np.asarray(out, dtype=np.float64)


def fingerprint(values):
    """Exact identity of one series: dtype, shape, NaN mask and value bytes."""
    values = np.asarray(values, dtype=np.float64)
    return {
        'dtype': str(values.dtype),
        'shape': tuple(values.shape),
        'nan_mask': hashlib.sha256(np.isnan(values).tobytes()).hexdigest(),
        'values': hashlib.sha256(values.tobytes()).hexdigest(),
    }


def assert_same_series(left, right, label):
    left = np.asarray(left, dtype=np.float64)
    right = np.asarray(right, dtype=np.float64)
    assert left.dtype == right.dtype == np.dtype('float64'), label
    assert left.shape == right.shape, f'{label}: {left.shape} != {right.shape}'
    assert np.array_equal(np.isnan(left), np.isnan(right)), f'{label}: NaN mask moved'
    assert np.array_equal(left, right, equal_nan=True), f'{label}: values moved'


def assert_result_contract(result, frame, period, label):
    """Values, shape, time axis, parameters and the single `cci` output of one call."""
    assert len(result) == len(frame), f'{label}: length {len(result)}'
    assert result.cci.shape == (len(frame),), f'{label}: shape {result.cci.shape}'
    assert result.cci.dtype == np.dtype('float64'), f'{label}: dtype {result.cci.dtype}'
    assert np.array_equal(np.asarray(result.time), np.asarray(frame['time'].to_numpy())), label
    parameters = dict(result.parameters or {})
    assert parameters.get('period') == period, f'{label}: parameters={parameters}'
    assert type(parameters.get('period')) is int, f'{label}: period type moved'
    assert list(result.drawing_metadata()['series']) == ['cci'], label


@pytest.mark.parametrize('period', [5, 14, 20])
def test_explicit_periods_match_the_scalar_oracle(period):
    frame = varying_frame(48)
    result = offline_pool(frame).CCI(period=period)
    assert_result_contract(result, frame, period, f'period={period}')
    expected = cci_oracle(frame['high'], frame['low'], frame['close'], period)
    np.testing.assert_allclose(result.cci, expected, rtol=1e-10, atol=1e-8,
                               err_msg=f'period={period} left the formula')
    assert np.all(result.cci[:period - 1] == 0.0), f'period={period}: warm-up moved'


def test_no_argument_call_equals_explicit_twenty_on_one_pool():
    frame = varying_frame(48)
    pool = offline_pool(frame)
    default = pool.CCI()
    explicit = pool.CCI(period=DEFAULT_PERIOD)
    assert_same_series(default.cci, explicit.cci, 'default versus explicit 20')
    assert fingerprint(default.cci) == fingerprint(explicit.cci)
    assert np.array_equal(np.asarray(default.time), np.asarray(explicit.time))
    assert dict(default.parameters) == dict(explicit.parameters) == {'period': DEFAULT_PERIOD}
    assert_result_contract(default, frame, DEFAULT_PERIOD, 'default')
    assert list(default.data) == list(explicit.data), 'the output fields diverged'


def test_default_series_also_matches_the_oracle_on_the_same_pool():
    frame = varying_frame(48)
    result = offline_pool(frame).CCI()
    expected = cci_oracle(frame['high'], frame['low'], frame['close'], DEFAULT_PERIOD)
    np.testing.assert_allclose(result.cci, expected, rtol=1e-10, atol=1e-8,
                               err_msg='the default period is not 20 bars')
    assert np.all(result.cci[:DEFAULT_PERIOD - 1] == 0.0), 'the default warm-up moved'
    assert np.isfinite(result.cci[DEFAULT_PERIOD - 1:]).all(), 'a full window must be finite'


def test_explicit_other_periods_keep_their_results_around_a_default_call():
    frame = varying_frame(48)
    pool = offline_pool(frame)
    five_before = pool.CCI(period=5).cci.copy()
    default = pool.CCI()
    five_after = pool.CCI(period=5)
    assert_same_series(five_before, five_after.cci, 'period=5 across a default call')
    assert dict(five_after.parameters) == {'period': 5}
    with pytest.raises(AssertionError):
        assert_same_series(default.cci, five_before, 'period=5 must differ from period=20')


def test_constant_prices_stay_finite_zero_without_nan():
    frame = constant_frame(40)
    pool = offline_pool(frame)
    default = pool.CCI()
    explicit = pool.CCI(period=DEFAULT_PERIOD)
    assert_same_series(default.cci, explicit.cci, 'constant prices')
    values = np.asarray(default.cci, dtype=np.float64)
    assert not np.isnan(values).any(), 'a constant window never produces NaN'
    assert np.all(values == 0.0), 'a zero mean absolute deviation stays 0.0'
    assert_result_contract(default, frame, DEFAULT_PERIOD, 'constant prices')


def test_history_shorter_than_the_period_raises_the_same_for_default_and_explicit():
    frame = varying_frame(DEFAULT_PERIOD - 1)
    pool = offline_pool(frame)
    with pytest.raises(LTIExceptionTooLittleData):
        pool.CCI(period=DEFAULT_PERIOD)
    with pytest.raises(LTIExceptionTooLittleData):
        pool.CCI()
    with pytest.raises(LTIExceptionTooLittleData):
        pool.CCI(period=DEFAULT_PERIOD + 1)


def test_history_exactly_the_default_period_has_one_value_after_the_warm_up():
    frame = varying_frame(DEFAULT_PERIOD)
    pool = offline_pool(frame)
    default = pool.CCI()
    explicit = pool.CCI(period=DEFAULT_PERIOD)
    assert_same_series(default.cci, explicit.cci, 'exact-period history')
    assert_result_contract(default, frame, DEFAULT_PERIOD, 'exact-period history')
    values = np.asarray(default.cci, dtype=np.float64)
    assert np.all(values[:DEFAULT_PERIOD - 1] == 0.0), 'the warm-up must stay zero'
    assert np.isfinite(values[DEFAULT_PERIOD - 1]), 'the first full window must be finite'
    expected = cci_oracle(frame['high'], frame['low'], frame['close'], DEFAULT_PERIOD)
    np.testing.assert_allclose(values, expected, rtol=1e-10, atol=1e-8,
                               err_msg='the first full window left the formula')


@pytest.mark.parametrize('period, error', [
    pytest.param(0, LTIExceptionBadParameterValue, id='zero'),
    pytest.param(-3, LTIExceptionBadParameterValue, id='negative'),
    pytest.param(None, TypeError, id='none'),
    pytest.param('5', TypeError, id='string'),
    pytest.param(2.5, TypeError, id='non-integer-float'),
])
def test_invalid_explicit_periods_still_raise(period, error, monkeypatch):
    pool = offline_pool(varying_frame(48))
    match = None

    if error is LTIExceptionBadParameterValue:
        def reject_dependent_work(*args, **kwargs):
            pytest.fail('CCI reached its cache or quotes before checking period')

        monkeypatch.setattr(pool, 'get_indicator_out_cached', reject_dependent_work)
        monkeypatch.setattr(pool.OHLCV, 'full_data', reject_dependent_work)
        monkeypatch.setattr(pool.OHLCV, 'data', reject_dependent_work)
        match = r'\bperiod must be an integer of at least 1\b'

    with pytest.raises(error, match=match):
        pool.CCI(period=period)


def test_unknown_keyword_is_a_type_error():
    with pytest.raises(TypeError):
        offline_pool(varying_frame(30)).CCI(deviation=2.0)


def test_help_catalogs_document_the_default_period():
    assert 'CCI(period=20)' in str(lti.help(2)), 'the one-line catalog lost the default'
    assert 'CCI(period=20)' in str(lti.help(1)), 'the compact catalog lost the default'
