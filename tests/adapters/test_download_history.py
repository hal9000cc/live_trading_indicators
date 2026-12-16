import pytest
import datetime as dt
import numpy as np
import live_trading_indicators as lti

from live_trading_indicators.constants import TIME_TYPE_UNIT, ONE_DAY
from live_trading_indicators.timeframe import Timeframe
from live_trading_indicators.exceptions import LTIExceptionOutOfThePeriod

pytestmark = pytest.mark.usefixtures("history")


@pytest.mark.parametrize('time_begin, time_end', [
    ('2022-01-01', '2022-01-10')
])
def test_1d_load(clear_data, test_source, test_symbol, time_begin, time_end):
    timeframe = '1d'

    indicators = lti.Indicators('binance', time_begin, time_end, **clear_data)

    ohlcv = indicators.OHLCV(test_symbol, timeframe)

    days = (np.datetime64(time_end, 'D') - np.datetime64(time_begin, 'D')) // ONE_DAY
    assert len(ohlcv) == days + 1


def test_hole_load(clear_data, test_source, test_symbol, a_timeframe):

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv0102 = indicators.OHLCV(test_symbol, a_timeframe, '2022-07-01', '2022-07-02')
    ohlcv06 = indicators.OHLCV(test_symbol, a_timeframe, '2022-07-06', '2022-07-06')

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv = indicators.OHLCV(test_symbol, a_timeframe, '2022-07-01', '2022-07-06')

    assert ohlcv[: np.datetime64('2022-07-03', TIME_TYPE_UNIT)] == ohlcv0102
    assert ohlcv[np.datetime64('2022-07-06', TIME_TYPE_UNIT): ] == ohlcv06


@pytest.mark.parametrize('timeframe, symbol', [
    (Timeframe.t15m, 'um/ethusdt')
])
def test_download_over_end(clear_data, test_source, symbol, timeframe, monkeypatch):

    class FrozenDatetime(dt.datetime):
        @classmethod
        def utcnow(cls):
            return cls(2024, 7, 15, 12)

        @classmethod
        def now(cls, tz=None):
            return cls(2024, 7, 15, 12, tzinfo=tz)

    monkeypatch.setattr(dt, "datetime", FrozenDatetime)

    indicators = lti.Indicators('binance', **clear_data)

    now = np.datetime64(dt.datetime.utcnow(), 'D')

    with pytest.raises(LTIExceptionOutOfThePeriod):
        ohlcv = indicators.OHLCV(symbol, timeframe, now - 2 * ONE_DAY, now + 10 * ONE_DAY)

    ohlcv = indicators.OHLCV(symbol, timeframe, now - 3 * ONE_DAY, now - ONE_DAY)
    assert len(ohlcv) == 3 * 24 * 4
    assert ohlcv.time[0] == np.datetime64('2024-07-12', 'ms')
    assert ohlcv.time[-1] == np.datetime64('2024-07-14T23:45', 'ms')


def test_store(clear_data, history, test_source, test_symbol, a_timeframe):

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv = indicators.OHLCV(test_symbol, a_timeframe, '2022-07-01', '2022-07-02').copy()
    cold_calls = len(history.http_calls)
    assert cold_calls > 0

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv1 = indicators.OHLCV(test_symbol, a_timeframe, '2022-07-01', '2022-07-02').copy()

    assert ohlcv == ohlcv1
    assert len(history.http_calls) == cold_calls
    assert indicators.source_data.count_datasource_get == 0
    assert indicators.source_data.count_file_load == 2


@pytest.mark.parametrize('symbol, timeframe', [
    ('ethusdt', '1d')
])
def test_2020_year(clear_data, test_source, symbol, timeframe):

    indicators = lti.Indicators(test_source, **clear_data)
    ohlcv = indicators.OHLCV(symbol, timeframe, 20200101, 20201231)
    assert len(ohlcv) == 366

    indicators = lti.Indicators(test_source, **clear_data)
    ohlcv = indicators.OHLCV(symbol, timeframe, 20200101, 20201231)
    assert len(ohlcv) == 366


@pytest.mark.parametrize('symbol, timeframe', [
    ('btcusdt', '1h')
])
def test_2020_year_h(clear_data, test_source, symbol, timeframe):

    indicators = lti.Indicators(test_source, **clear_data)
    ohlcv = indicators.OHLCV(symbol, timeframe, 20220101, 20221231)
    assert len(ohlcv) == 365 * 24
    assert ohlcv.time[0] == np.datetime64("2022-01-01", "ms")
    assert ohlcv.time[-1] == np.datetime64("2022-12-31T23:00", "ms")


@pytest.mark.parametrize('symbol, date', [
    ('um/btcusdt', '2017-01-01'),
    ('um/etcusdt', '2020-01-01'),
])
def test_empty_day(clear_data, history, symbol, date):
    history.empty = True

    indicators = lti.Indicators('binance', restore_empty_bars=False, **clear_data)
    ohlcv1 = indicators.OHLCV(symbol, '1h', date, date)
    assert indicators.source_data.count_file_load == 0
    assert indicators.source_data.count_datasource_get == 1
    assert indicators.source_data.count_datasource_bars_get == 0

    indicators = lti.Indicators('binance', restore_empty_bars=False, **clear_data)
    ohlcv2 = indicators.OHLCV(symbol, '1h', date, date)
    assert indicators.source_data.count_file_load == 1
    assert indicators.source_data.count_datasource_get == 0
    assert indicators.source_data.count_datasource_bars_get == 0

    assert ohlcv1 == ohlcv2
    assert ohlcv1.empty_bars_count == 24
    assert ohlcv1.empty_bars_fraction == 1


@pytest.mark.parametrize('symbol, date', [
    ('um/btcusdt', '2017-01-01'),
    ('um/etcusdt', '2020-01-01'),
    ('um/etcusdt', '2020-01-16'),
    ('um/etcusdt', '2017-01-16'),
    ('um/etcusdt', '2022-01-16')
])
def test_empty_identical_empty(clear_data, history, symbol, date):
    history.empty = date in ('2017-01-01', '2020-01-01', '2017-01-16')

    indicators = lti.Indicators('binance', restore_empty_bars=False, **clear_data)
    ohlcv1 = indicators.OHLCV(symbol, '1h', date, date)

    indicators = lti.Indicators('binance', restore_empty_bars=False, **clear_data)
    ohlcv2 = indicators.OHLCV(symbol, '1h', date, date)

    assert ohlcv1 == ohlcv2
    assert ohlcv1.empty_bars_count == ohlcv2.empty_bars_count
    assert ohlcv1.empty_bars_fraction == ohlcv2.empty_bars_fraction


def test_data_skips(clear_data, history):
    history.missing = {int(np.datetime64('2018-07-04T12:00', 'ms').astype('int64'))}

    timeframe = '5m'

    clear_data['restore_empty_bars'] = False
    indicators = lti.Indicators('binance', '2018-07-04', '2018-07-04', **clear_data)

    ohlcv1 = indicators.OHLCV('btcusdt', timeframe)
    assert np.isnan(ohlcv1.close).any()

    clear_data['restore_empty_bars'] = True
    indicators = lti.Indicators('binance', '2018-07-04', '2018-07-04', **clear_data)

    ohlcv2 = indicators.OHLCV('btcusdt', timeframe)
    assert not np.isnan(ohlcv2.close).any()

    clear_data['restore_empty_bars'] = False
    indicators = lti.Indicators('binance', '2018-07-04', '2018-07-04', **clear_data)

    ohlcv3 = indicators.OHLCV('btcusdt', timeframe)
    assert np.isnan(ohlcv3.close).any()

    clear_data['restore_empty_bars'] = True
    indicators = lti.Indicators('binance', '2018-07-04', '2018-07-04', **clear_data)

    ohlcv4 = indicators.OHLCV('btcusdt', timeframe)
    assert not np.isnan(ohlcv4.close).any()

    assert ohlcv1 == ohlcv3
    assert ohlcv2 == ohlcv4


def test_data_skips1(clear_data):

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv1 = indicators.OHLCV('um/ethusdt', '1d', '2019-01-01', '2022-12-31')

    indicators = lti.Indicators('binance', **clear_data)
    ohlcv2 = indicators.OHLCV('um/ethusdt', '1d', '2019-01-01', '2022-12-31')

    assert ohlcv1 == ohlcv2
