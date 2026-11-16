import datetime as dt
import numpy as np
import pytest
import live_trading_indicators as lti
from .inputs import TIMEFRAMES

SYMBOLS = ('etcusdt', 'um/etcusdt', 'cm/ethusd_perp')


@pytest.mark.parametrize('symbol', SYMBOLS)
@pytest.mark.parametrize('timeframe', TIMEFRAMES)
@pytest.mark.parametrize('at_constructor', [True, False], ids=['pool', 'indicator'])
@pytest.mark.parametrize('date,days', [(20220701, 1), ('2022-07-01', 2)], ids=['int', 'str'])
def test_dates(binance_http, symbol, timeframe, at_constructor, date, days):
    end = date if days == 1 else '2022-07-02'
    public_timeframe = lti.Timeframe.cast(timeframe)
    indicators = lti.Indicators('binance', date, end) if at_constructor else lti.Indicators('binance')
    out = indicators.MA(symbol, public_timeframe, period=1) if at_constructor else indicators.MA(symbol, public_timeframe, date, end, period=1)
    minutes = int(timeframe[:-1]) * {'m': 1, 'h': 60, 'd': 1440}[timeframe[-1]]
    count = days * 1440 // minutes
    expected_time = np.datetime64('2022-07-01', 'ms') + np.arange(count) * np.timedelta64(minutes, 'm')
    assert len(out) == count
    np.testing.assert_array_equal(out.time, expected_time)
    # Period 1 MA is the known input close, independent of indicator code.
    expected_close = 100.0 + np.arange(count) % 16 + np.where(np.arange(count) % 2, 0.5, -0.5)
    np.testing.assert_array_equal(out.move_average, expected_close)
    assert out.time.dtype == np.dtype('datetime64[ms]')
    assert out.move_average.dtype == np.dtype('float64')


@pytest.mark.parametrize('timeframe,minutes', list(zip(TIMEFRAMES, (1, 5, 15, 30, 60, 120, 240, 360, 480, 720, 1440))))
def test_timeframe_str(binance_http, timeframe, minutes):
    indicators = lti.Indicators('binance')
    out = indicators.MA('um/ethusdt', timeframe, '2022-07-01', '2022-07-02', period=1)
    assert len(out) == 2880 // minutes
    assert out.timeframe.value == minutes * 60000
    np.testing.assert_array_equal(np.diff(out.time), np.full(len(out) - 1, np.timedelta64(minutes, 'm')))


@pytest.mark.parametrize('date', [dt.date(2022, 7, 1), dt.datetime(2022, 7, 1), np.datetime64('2022-07-01')])
def test_other_public_date_types(binance_http, date):
    end = dt.datetime(2022, 7, 1, 23) if isinstance(date, dt.datetime) else date
    out = lti.Indicators('binance', date, end).OHLCV('ethusdt', '1h')
    assert len(out) == 24
    assert out.time[0] == np.datetime64('2022-07-01T00:00')
    assert out.time[-1] == np.datetime64('2022-07-01T23:00')
