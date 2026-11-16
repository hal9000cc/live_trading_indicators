import pytest
import numpy as np
import live_trading_indicators as lti

pytestmark = pytest.mark.usefixtures('history')


@pytest.mark.parametrize('ccxt_source, symbol, timeframe', [
    ('bybit', 'ETHUSDT', '1h'),
    ('binancecoinm', 'ETH/USD:ETH', '1h'),
    ('binanceusdm', 'ETH/USDT:USDT', '1h'),
    ('binance', 'ETH/USDT', '1h'),
    ('bitget', 'ETH/USDT', '1h'),
])
def test_ccxt_sources(clear_data, ccxt_source, symbol, timeframe):

    date_begin, date_end = np.datetime64('2022-07-01'), np.datetime64('2022-07-02')

    indicators = lti.Indicators(f'ccxt.{ccxt_source}', date_begin, date_end,
                                max_empty_bars_consecutive=5, max_empty_bars_fraction=0.5, **clear_data)

    ohlcv = indicators.OHLCV(symbol, timeframe)

    assert ohlcv.time[0] == date_begin
    assert len(ohlcv) == 48
    np.testing.assert_array_equal(ohlcv.close, np.full(48, 102.0))


@pytest.mark.parametrize('ccxt_source, symbol, timeframe', [
    ('binancecoinm', 'ETH/USD:ETH', '1h'),
    ('binanceusdm', 'ETH/USDT:USDT', '1h'),
    ('binance', 'ETH/USDT', '1h'),
    ('bitget', 'ETH/USDT', '1h'),
])
def test_ccxt_extra_params(clear_data, history, ccxt_source, symbol, timeframe):

    date_begin, date_end = np.datetime64('2022-07-01'), np.datetime64('2022-07-02')

    indicators = lti.Indicators(f'ccxt.{ccxt_source}', date_begin, date_end,
                                max_empty_bars_consecutive=5, max_empty_bars_fraction=0.5,
                                exchange_params={'limit': 100},
                                **clear_data)

    ohlcv = indicators.OHLCV(symbol, timeframe)

    assert ohlcv.time[0] == date_begin
    assert len(ohlcv) == 48
    np.testing.assert_array_equal(ohlcv.close, np.full(48, 102.0))
    assert history.ccxt_calls
    assert all(call[4] <= 100 and call[5] == {} for call in history.ccxt_calls)


def test_two_ccxt(clear_data, history):
    history.close_by_exchange["bybit"] = 103.0

    date_begin, date_end = np.datetime64('2022-07-01'), np.datetime64('2022-07-02')

    indicators1 = lti.Indicators('ccxt.binance', date_begin, date_end, **clear_data)
    ohlcv1 = indicators1.OHLCV('BTC/USDT', '1h')

    indicators2 = lti.Indicators('ccxt.bybit', date_begin, date_end, **clear_data)
    ohlcv2 = indicators2.OHLCV('BTC/USDT', '1h')

    np.testing.assert_array_equal(ohlcv1.close, np.full(48, 102.0))
    np.testing.assert_array_equal(ohlcv2.close, np.full(48, 103.0))
    assert (np.abs(ohlcv1.close - ohlcv2.close).max() < 100).all()

