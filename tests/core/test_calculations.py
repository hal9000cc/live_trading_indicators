"""Functional assertions always run, even when performance is deselected."""
import numpy as np
import pytest
import live_trading_indicators as lti
from .inputs import INDICATOR_PARAMS, assert_quotes

CALC_INDICATORS = [name for name in lti.indicators_list() if name not in ('VolumeClusters', 'OHLCVM')]


@pytest.mark.parametrize('name', CALC_INDICATORS)
def test_indicator_functional(local_frame, name):
    indicators = lti.Indicators(local_frame)
    out = indicators.get_indicator(name)(**INDICATOR_PARAMS.get(name, {}))
    assert len(out) == len(local_frame)
    np.testing.assert_array_equal(out.time, local_frame.time.to_numpy(dtype='datetime64[ms]'))
    assert out.time.dtype == np.dtype('datetime64[ms]')
    fields = set(out.data_keys()) - {'time'}
    assert fields
    for field in fields:
        values = out.data[field]
        assert values.shape == (len(local_frame),)
        category_fields = {('ParabolicSAR', 'signal'), ('ZigZag', 'pivot_types')}
        if (name, field) in category_fields:
            assert values.dtype == np.dtype('int8')
            assert set(values) <= {-1, 0, 1}
            assert np.any(values != 0)
        else:
            assert values.dtype == np.dtype('float64')
            assert not np.isinf(values).any()
            assert np.isfinite(values).any(), field
    if name == 'OHLCV':
        assert_quotes(out, local_frame)
    elif name == 'MA':
        # First full window has 21 known closes; arithmetic is independent.
        expected = sum(local_frame.close.iloc[:21]) / 21
        assert np.isnan(out.move_average[:20]).all()
        assert out.move_average[20] == pytest.approx(expected, abs=1e-12, rel=0)


def test_short_manual_ma():
    import pandas as pd
    data = pd.DataFrame({
        'time': np.array(['2022-07-01T00', '2022-07-01T01', '2022-07-01T02', '2022-07-01T03'], dtype='datetime64[ms]'),
        'open': [2., 4., 6., 8.], 'high': [3., 5., 7., 9.],
        'low': [1., 3., 5., 7.], 'close': [2., 4., 6., 8.], 'volume': [0., 1., 2., 3.],
    })
    indicators = lti.Indicators(data)
    out = indicators.MA(period=2)
    np.testing.assert_array_equal(out.move_average, [np.nan, 3., 5., 7.])
    assert_quotes(indicators.OHLCV(), data)
