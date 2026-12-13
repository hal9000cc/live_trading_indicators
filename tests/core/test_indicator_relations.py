"""Parameter relations through the public offline Indicators API."""
import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue


@pytest.mark.parametrize('warm', [False, True], ids=['cold', 'warm'])
@pytest.mark.parametrize('name,left,right,relation,kwargs,warm_kwargs', [
    ('Awesome', 'period_fast', 'period_slow', '<', dict(period_fast=5, period_slow=5), {}),
    ('Awesome', 'period_fast', 'period_slow', '<', dict(period_fast=6, period_slow=5), {}),
    ('MACD', 'period_short', 'period_long', '<', dict(period_short=12, period_long=12, period_signal=9),
     dict(period_short=12, period_long=26, period_signal=9)),
    ('MACD', 'period_short', 'period_long', '<', dict(period_short=12, period_long=10, period_signal=9),
     dict(period_short=12, period_long=26, period_signal=9)),
    ('VolumeOsc', 'period_short', 'period_long', '<', dict(period_short=5, period_long=5), {}),
    ('VolumeOsc', 'period_short', 'period_long', '<', dict(period_short=6, period_long=5), {}),
    ('ParabolicSAR', 'start', 'maximum', '<=', dict(start=0.3, maximum=0.2), {}),
], ids=['awesome-equal', 'awesome-reversed', 'macd-equal', 'macd-reversed',
        'volume-osc-equal', 'volume-osc-reversed', 'sar-reversed'])
def test_invalid_relation_fails_before_quotes(local_frame, monkeypatch, warm,
                                               name, left, right, relation, kwargs, warm_kwargs):
    pool = lti.Indicators(local_frame)
    calculate = getattr(pool, name)
    if warm:
        assert len(calculate(**warm_kwargs)) == len(local_frame)

    def unexpected_quote_access(*args, **kwargs):
        pytest.fail(f'{name} accessed quotes before checking the parameter relation')

    monkeypatch.setattr(pool.OHLCV, 'full_data', unexpected_quote_access)
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        calculate(**kwargs)

    message = str(error.value)
    for fragment in (name, f'{left} {relation} {right}', f'{left}={kwargs[left]}', f'{right}={kwargs[right]}'):
        assert fragment in message


def bars(close):
    return pd.DataFrame({
        'time': pd.date_range('2022-07-01', periods=len(close), freq='1h'),
        'open': close,
        'high': np.asarray(close) + 1,
        'low': np.asarray(close) - 1,
        'close': close,
        'volume': np.arange(len(close), dtype=float) + 10,
    })


@pytest.fixture
def linear_bars():
    return bars(np.arange(48, dtype=float) + 100)


def assert_result(result, frame, **series):
    assert set(result.data_keys()) == {'time', *series}
    np.testing.assert_array_equal(result.time, frame.time.to_numpy(dtype='datetime64[ms]'))
    for name, expected in series.items():
        np.testing.assert_allclose(result.data[name], expected, rtol=0, atol=1e-12)


@pytest.mark.parametrize('kwargs,fast,slow', [({}, 5, 34), (dict(period_fast=2, period_slow=4), 2, 4)])
def test_awesome_calculates_with_ordered_periods(linear_bars, kwargs, fast, slow):
    result = lti.Indicators(linear_bars).Awesome(**kwargs)
    # On a unit ramp, the mean of the last p bars lags by (p - 1) / 2.
    expected = np.full(len(linear_bars), (slow - fast) / 2)
    expected[:slow - 1] = np.nan
    assert_result(result, linear_bars, awesome=expected)


@pytest.mark.parametrize('short,long,signal_period', [(12, 26, 9), (2, 4, 3)])
def test_macd_calculates_with_ordered_periods(linear_bars, short, long, signal_period):
    result = lti.Indicators(linear_bars).MACD(period_short=short, period_long=long, period_signal=signal_period)
    # A mean-seeded EMA on a unit ramp has the same constant lag as an SMA.
    macd = np.full(len(linear_bars), (long - short) / 2)
    macd[:long - 1] = np.nan
    signal = macd.copy()
    signal[:long + signal_period - 2] = np.nan
    assert_result(result, linear_bars, macd=macd, signal=signal, hist=macd - signal)


@pytest.mark.parametrize('kwargs,short,long', [({}, 5, 10), (dict(period_short=2, period_long=4), 2, 4)])
def test_volume_osc_calculates_with_ordered_periods(linear_bars, kwargs, short, long):
    result = lti.Indicators(linear_bars).VolumeOsc(**kwargs)
    slow_average = linear_bars.volume.to_numpy() - (long - 1) / 2
    expected = 100 * (long - short) / 2 / slow_average
    expected[:long - 1] = np.nan
    assert_result(result, linear_bars, osc=expected)


@pytest.mark.parametrize('kwargs,fifth_sar', [
    ({}, 12.72),
    (dict(start=0.1, maximum=0.12, increment=0.05), 12.16),
    (dict(start=0.02, maximum=0.02), 12.86),
], ids=['defaults', 'below-maximum', 'equal-to-maximum'])
def test_parabolic_sar_calculates_at_or_below_maximum(kwargs, fifth_sar):
    frame = bars([10., 12., 8., 7., 6., 14.])
    result = lti.Indicators(frame).ParabolicSAR(**kwargs)
    # The first reversal ends warmup. The next bearish value stays clamped at
    # 13, then moves toward 6 by the capped acceleration before reversing at 5.
    assert_result(result, frame, sar=[np.nan, np.nan, np.nan, 13., fifth_sar, 5.], signal=[0, 0, 0, 0, 0, 1])
