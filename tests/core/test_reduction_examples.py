"""Literal three-bar examples complement the unchanged long archive oracles."""
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooLittleData


def bars(close):
    return pd.DataFrame({
        'time': pd.date_range('2022-07-01', periods=len(close), freq='1h'),
        'open': close, 'high': [8.] * len(close), 'low': [0.] * len(close),
        'close': close, 'volume': [0., 2., 1., 3.][:len(close)],
    })


def assert_column(actual, field, expected, frame):
    values = getattr(actual, field)
    assert values.dtype == np.dtype('float64')
    assert actual.time.dtype == np.dtype('datetime64[ms]')
    np.testing.assert_array_equal(actual.time, frame.time.to_numpy(dtype='datetime64[ms]'))
    np.testing.assert_array_equal(np.isnan(values), np.isnan(expected))
    np.testing.assert_allclose(values, expected, rtol=0, atol=1e-12)


@pytest.mark.parametrize('close,sma,roc,williams,vwma', [
    ([2., 4., 6.], [np.nan, 3., 5.], [np.nan, 1., 0.5], [np.nan, -50., -25.], [np.nan, 4., 14/3]),
    ([6., 4., 2.], [np.nan, 5., 3.], [np.nan, -1/3, -0.5], [np.nan, -50., -75.], [np.nan, 4., 10/3]),
    ([4., 4., 4.], [np.nan, 4., 4.], [np.nan, 0., 0.], [np.nan, -50., -50.], [np.nan, 4., 4.]),
], ids=['rising', 'falling', 'constant'])
def test_three_bars_with_tied_extremes_and_zero_volume(close, sma, roc, williams, vwma):
    # Equal high/low across all bars exercise tied extrema; zero volume is
    # permitted, while every two-bar VWMA denominator stays strictly positive.
    frame = bars(close)
    pool = lti.Indicators(frame)
    assert_column(pool.MA(period=1), 'move_average', close, frame)
    assert_column(pool.MA(period=2), 'move_average', sma, frame)
    rate = pool.ROC(period=1, ma_period=1)
    assert_column(rate, 'roc', roc, frame)
    assert_column(rate, 'smooth_roc', roc, frame)
    assert_column(pool.WilliamsR(period=2), 'williams_r', williams, frame)
    assert_column(pool.VWMA(period=2), 'vwma', vwma, frame)


@pytest.mark.parametrize('ma_type,expected', [
    ('ema0', [2., 10/3, 46/9]), ('mma0', [2., 3., 4.5]),
])
def test_literal_first_seed_recurrence(ma_type, expected):
    # alpha=2/3 or 1/2; seed=2. These are two explicit substitutions,
    # independent of the LTI recurrence and the retained long-series oracle.
    frame = bars([2., 4., 6.])
    assert_column(lti.Indicators(frame).MA(period=2, ma_type=ma_type), 'move_average', expected, frame)


@pytest.mark.parametrize('length', [2, 3, 4], ids=['before-first', 'first', 'after-first'])
def test_sma_first_result_boundary(length):
    frame = bars([2., 4., 6., 8.][:length])
    pool = lti.Indicators(frame)
    assert_column(pool.MA(period=1), 'move_average', [2., 4., 6., 8.][:length], frame)
    if length == 2:
        with pytest.raises(LTIExceptionTooLittleData):
            pool.SMA(period=3)
    else:
        assert_column(pool.SMA(period=3), 'sma', [np.nan, np.nan, 4., 6.][:length], frame)
