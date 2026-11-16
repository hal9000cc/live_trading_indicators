import datetime as dt
import numpy as np
import pytest
import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadTimeframeValue


def test_timeframe_cast():
    assert lti.Timeframe.cast('1h') == lti.Timeframe.cast(3600000)
    with pytest.raises(LTIExceptionBadTimeframeValue):
        lti.Timeframe.cast(None)


def test_help():
    text = str(lti.help(2))
    for name in lti.indicators_list():
        assert f'{name}(' in text
    assert 'Moving average' in text


def test_list():
    names = lti.indicators_list()
    assert {'ADL', 'RSI', 'VWMA'} <= set(names)
    assert names == sorted(set(names))


def test_timeframe_timedelta():
    assert lti.Timeframe.cast('1h').timedelta() == dt.timedelta(hours=1)
    assert lti.Timeframe.cast('5m').timedelta() == dt.timedelta(minutes=5)


def test_custom_indicator(local_frame):
    indicators = lti.Indicators(local_frame, custom_indicators='core.')
    out = indicators.custom_double()
    np.testing.assert_array_equal(out.test, local_frame.close.to_numpy() * 2)
    np.testing.assert_array_equal(out.time, local_frame.time.to_numpy(dtype='datetime64[ms]'))
    assert out.test.dtype == np.dtype('float64')
