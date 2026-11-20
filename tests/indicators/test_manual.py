"""Hand-specified OHLCV with oracles independent of LTI's MA functions."""
import math

import numpy as np
import pandas as pd
import pytest
import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooLittleData


TF_HOURS = {'1h': 1, '2h': 2, '4h': 4, '6h': 6, '8h': 8, '12h': 12, '1d': 24}
SMA_SCENARIOS = [(22, 1), (10, 3), (10, 5), (31, 22), (22, 22)]


def known_frame(rows=128, step='1h', time_kind='datetime'):
    # Deliberately nonconstant prices and volumes; each OHLC bar is valid.
    close = np.resize(np.array([12., 15., 13., 18., 11., 16., 14.]), rows)
    frame = pd.DataFrame({'time': pd.date_range('2022-07-01', periods=rows, freq=step),
                          'open': close - 1, 'high': close + 2, 'low': close - 3,
                          'close': close, 'volume': np.resize([20., 40., 10., 80., 30.], rows)})
    if time_kind == 'milliseconds':
        frame['time'] = frame.time.to_numpy().astype('datetime64[ms]').astype(np.int64)
    return frame


def sma_oracle(values, period):
    return np.array([np.nan if i < period - 1 else
                     math.fsum(values[i-period+1:i+1]) / period for i in range(len(values))])


def recurrence_oracle(values, period, alpha, seeded_first=False):
    result = np.full(len(values), np.nan)
    start = 0 if seeded_first else period - 1
    result[start] = values[0] if seeded_first else math.fsum(values[:period]) / period
    for i in range(start + 1, len(values)):
        result[i] = values[i] * alpha + result[i-1] * (1-alpha)
    return result


def assert_output(actual, field, expected, frame, atol=1e-12):
    values = getattr(actual, field)
    assert values.dtype == np.dtype('float64')
    assert actual.time.dtype == np.dtype('datetime64[ms]')
    time = frame.time.to_numpy()
    if time.dtype.kind != 'M':
        time = time.astype('datetime64[ms]')
    np.testing.assert_array_equal(actual.time, time)
    np.testing.assert_array_equal(np.isnan(values), np.isnan(expected))
    np.testing.assert_allclose(values, expected, atol=atol, rtol=0, equal_nan=True)
    out = actual.pandas()
    np.testing.assert_array_equal(out[field].to_numpy(), values)


@pytest.mark.parametrize('days,period', SMA_SCENARIOS)
@pytest.mark.parametrize('tf', list(TF_HOURS))
@pytest.mark.parametrize('date_api', ['pool', 'indicator'])
@pytest.mark.parametrize('time_kind', ['datetime', 'milliseconds'])
def test_sma(days, period, tf, date_api, time_kind):
    frame = known_frame(days * 24 // TF_HOURS[tf], tf, time_kind)
    dates = ('2022-07-01', f'2022-07-{days:02d}')
    if date_api == 'pool':
        pool = lti.Indicators(frame, *dates)
        out = pool.SMA(period=period)
    else:
        pool = lti.Indicators(frame)
        out = pool.SMA(*dates, period=period)
    assert out.timeframe == lti.Timeframe.cast(tf)
    assert_output(out, 'sma', sma_oracle(frame.close.to_numpy(), period), frame,
                  atol=1e-11 if date_api == 'pool' else 1e-12)


@pytest.mark.parametrize('rows,period', [(10, 22), (21, 22), (10, 241)])
def test_sma_value_error(rows, period):
    pool = lti.Indicators(known_frame(rows, '1d'))
    with pytest.raises(LTIExceptionTooLittleData):
        pool.SMA(period=period)


@pytest.mark.parametrize('ma_type,period', [(m, p) for m in ['ema0', 'mma0', 'ema', 'sma']
                                          for p in [1, 2, 3, 5, 8, 10, 22]])
@pytest.mark.parametrize('time_kind', ['datetime', 'milliseconds'])
def test_ma(ma_type, period, time_kind):
    frame = known_frame(time_kind=time_kind)
    pool = lti.Indicators(frame)
    out = pool.MA(period=period, ma_type=ma_type)
    values = frame.close.to_numpy()
    if ma_type == 'sma':
        expected = sma_oracle(values, period)
    else:
        alpha = 1/period if ma_type == 'mma0' else 2/(period+1)
        expected = recurrence_oracle(values, period, alpha, ma_type.endswith('0'))
    assert_output(out, 'move_average', expected, frame)


@pytest.mark.parametrize('ma_type,step,bars_per_day', [('ema0', '1h', 24), ('mma0', '5min', 288)])
@pytest.mark.parametrize('days,period', [(10, 3), (10, 5), (31, 22), (22, 22)])
@pytest.mark.parametrize('time_kind', ['datetime', 'milliseconds'])
def test_original_long_ma(ma_type, step, bars_per_day, days, period, time_kind):
    # Retain the original accumulation horizons, including both period22 lengths.
    frame = known_frame(days * bars_per_day, step, time_kind)
    pool = lti.Indicators(frame)
    out = pool.MA(period=period, ma_type=ma_type)
    alpha = 1 / period if ma_type == 'mma0' else 2 / (period + 1)
    expected = recurrence_oracle(frame.close.to_numpy(), period, alpha, seeded_first=True)
    assert_output(out, 'move_average', expected, frame)
    if ma_type == 'mma0':
        # Original test_mma used Python round(value, 8), not np.round.
        assert [round(float(v), 8) for v in out.move_average] == [round(float(v), 8) for v in expected]
    else:
        assert np.all(out.move_average - expected < 1e-12)


@pytest.mark.parametrize('days,period_short', SMA_SCENARIOS)
def test_volume_osc(days, period_short):
    frame = known_frame(days * 24 * 12, '5min')
    out = lti.Indicators(frame).VolumeOsc(period_short=period_short, period_long=100)
    volume = frame.volume.to_numpy()
    short = recurrence_oracle(volume, period_short, 2/(period_short+1))
    long = recurrence_oracle(volume, 100, 2/101)
    expected = (short-long)/long*100
    assert_output(out, 'osc', expected, frame, atol=1e-8)


@pytest.mark.parametrize('period', [2, 14])
def test_atr_adx_warmup(period):
    # Monotone unit steps: TR=4, +DM=1, -DM=0; Wilder seed of
    # +DM occurs at index period because the first directional change is NaN.
    n = 64
    close = np.arange(n, dtype=float) + 100
    frame = pd.DataFrame({'time': pd.date_range('2022-07-01', periods=n, freq='1h'),
                          'open': close, 'high': close+2, 'low': close-2,
                          'close': close, 'volume': np.ones(n)})
    pool = lti.Indicators(frame)
    atr = pool.ATR(smooth=period)
    adx = pool.ADX(period=period, smooth=period)
    assert_output(atr, 'tr', np.full(n, 4.), frame)
    atr_expected = np.full(n, 4.)
    atr_expected[:period-1] = np.nan
    assert_output(atr, 'atr', atr_expected, frame)
    pdi = np.full(n, 25.)
    pdi[:period] = np.nan
    mdi = np.zeros(n)
    mdi[:period] = np.nan
    adx_expected = np.full(n, 100.)
    adx_expected[:2*period-1] = np.nan
    assert_output(adx, 'p_di', pdi, frame)
    assert_output(adx, 'm_di', mdi, frame)
    assert_output(adx, 'adx', adx_expected, frame)
