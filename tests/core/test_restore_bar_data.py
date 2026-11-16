import numpy as np
import pytest
import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionQuotationDataNotFound
from .inputs import frame, bar_dict, assert_quotes


def test_bar_data_fix_1():
    data = frame(1)
    out = lti.OHLCV_data(bar_dict(data, lti.Timeframe.t1h))
    out.volume[0] = 0
    out.restore_bar_data()
    expected = data.copy()
    expected['volume'] = 0.
    assert out.is_entire()
    assert_quotes(out, expected)
    out.close[0] = np.nan
    with pytest.raises(LTIExceptionQuotationDataNotFound):
        out.restore_bar_data()


@pytest.mark.parametrize('rows,missing', [(2, [1]), (3, [1]), (4, [1, 2])], ids=['two', 'three', 'four'])
def test_bar_data_fix_2_3_4(rows, missing):
    data = frame(rows)
    out = lti.OHLCV_data(bar_dict(data, lti.Timeframe.t1h))
    out.close[missing] = np.nan
    out.restore_bar_data()
    expected = data.copy()
    for price in ('open', 'high', 'low', 'close'):
        expected.loc[missing, price] = data.close.iloc[0]
    assert out.is_entire()
    assert_quotes(out, expected)


def test_leading_nan_is_not_backfilled():
    data = frame(3)
    out = lti.OHLCV_data(bar_dict(data, lti.Timeframe.t1h))
    out.close[0] = np.nan
    out.restore_bar_data()
    expected = data.copy()
    expected.loc[0, ['open', 'high', 'low', 'close']] = np.nan
    assert_quotes(out, expected)


def test_restore_zero(binance_http):
    # Keep the real online fix_errors -> check -> restore path for legacy zeros.
    binance_http.zero_at = 2
    indicators = lti.Indicators('binance', 20220701, 20220701)
    out = indicators.OHLCV('ethusdt', '1h')
    expected = frame()
    for price in ('open', 'high', 'low', 'close'):
        expected.loc[2, price] = expected.close.iloc[1]
    expected.loc[2, 'volume'] = 0.
    assert (out.close != 0).all()
    assert_quotes(out, expected)
    # Reopen the local SQLite cache with a fresh pool.
    again = lti.Indicators('binance', 20220701, 20220701).OHLCV('ethusdt', '1h')
    assert_quotes(again, expected)
