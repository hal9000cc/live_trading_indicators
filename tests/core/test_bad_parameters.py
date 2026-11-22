import numpy as np
import pytest
import live_trading_indicators as lti
from live_trading_indicators.exceptions import (
    LTIExceptionBadDatasource, LTIExceptionSymbolNotFound,
    LTIExceptionTimeBeginLaterTimeEnd, LTIExceptionBadTimeParameter,
    LTIExceptionQuotationDataNotFound, LTIExceptionBadTimeframeValue,
    LTIExceptionBadOfflineDataSource,
)


def test_bad_source():
    with pytest.raises(LTIExceptionBadDatasource):
        lti.Indicators('blablabla')


def test_symbol_not_found(binance_http):
    indicators = lti.Indicators('binance', 20220702, 20220705)
    with pytest.raises(LTIExceptionSymbolNotFound) as error:
        indicators.OHLCV('eth1usd', '1h')
    assert error.value.symbol == 'eth1usd'
    assert any('/exchangeInfo' in url for url in binance_http.calls)
    # Positive control exercises the same transport and real source.
    out = indicators.OHLCV('ethusdt', '1h')
    assert len(out) == 96
    assert np.isfinite(out.close).all()


def test_symbol_not_found_part(binance_http):
    indicators = lti.Indicators('binance', 20220702, 20220705)
    with pytest.raises(LTIExceptionSymbolNotFound) as error:
        indicators.OHLCV('ut/ethusd', '1h')
    assert error.value.symbol == 'ut/ethusd'
    assert not binance_http.calls


@pytest.mark.parametrize('at_constructor', [True, False])
def test_date_begin_later_date_end(binance_http, at_constructor):
    with pytest.raises(LTIExceptionTimeBeginLaterTimeEnd):
        if at_constructor:
            lti.Indicators('binance', 20220702, 20220701)
        else:
            lti.Indicators('binance').OHLCV('ethusdt', '1h', 20220702, 20220701)
    assert not binance_http.calls


def test_early_date(binance_http):
    indicators = lti.Indicators('binance', 20160702, 20170701)
    with pytest.raises(LTIExceptionBadTimeParameter, match='very early date'):
        indicators.OHLCV('ethusdt', '1h')
    assert not binance_http.calls


@pytest.mark.parametrize('endpoints_required', [False, True])
@pytest.mark.parametrize('at_constructor', [False, True])
@pytest.mark.parametrize('date,symbol', [(20180701, 'um/ethusdt'), (20200115, 'um/etcusdt')])
def test_bad_data(binance_http, endpoints_required, at_constructor, date, symbol):
    # Restore must reject a wholly missing local response for both endpoint policies.
    binance_http.empty = True
    config = {'endpoints_required': endpoints_required}
    indicators = lti.Indicators('binance', date, date, **config) if at_constructor else lti.Indicators('binance', **config)
    with pytest.raises(LTIExceptionQuotationDataNotFound) as error:
        if at_constructor:
            indicators.OHLCV(symbol, '5m')
        else:
            indicators.OHLCV(symbol, '5m', date, date)
    assert error.value.symbol == symbol
    assert binance_http.calls
    assert all('/klines?' in url for url in binance_http.calls)


@pytest.mark.parametrize('timeframe', [None, 'nonsense'])
def test_bad_timeframe(binance_http, timeframe):
    with pytest.raises(LTIExceptionBadTimeframeValue):
        lti.Indicators('binance', 20220701, 20220701).OHLCV('ethusdt', timeframe)
    assert not binance_http.calls


@pytest.mark.parametrize('column', ['time', 'open', 'high', 'low', 'close', 'volume'])
def test_missing_pandas_column(local_frame, column):
    with pytest.raises(LTIExceptionBadOfflineDataSource, match=column):
        lti.Indicators(local_frame.drop(columns=column))
