import numpy as np
import pytest
import ccxt
import live_trading_indicators as lti

pytestmark = pytest.mark.usefixtures('history')


def fetch_monthly_ohlcv_direct(ccxt_source, symbol, time_begin, time_end):
    exchange = getattr(ccxt, ccxt_source)()
    since = int(np.datetime64(time_begin).astype('datetime64[ms]').astype(np.int64))
    limit = 12

    raw = exchange.fetch_ohlcv(symbol, '1M', since=since, limit=limit)

    time_end_month = np.datetime64(time_end).astype('datetime64[M]')
    filtered = [
        row for row in raw
        if np.datetime64(int(row[0]), 'ms').astype('datetime64[M]') <= time_end_month
    ]

    return (
        np.array([item[0] for item in filtered], dtype='datetime64[ms]'),
        np.array([item[1] for item in filtered], dtype=float),
        np.array([item[2] for item in filtered], dtype=float),
        np.array([item[3] for item in filtered], dtype=float),
        np.array([item[4] for item in filtered], dtype=float),
        np.array([item[5] for item in filtered], dtype=float),
    )


@pytest.mark.parametrize('ccxt_source, symbol', [
    ('binance', 'BTC/USDT'),
    ('bybit', 'BTC/USDT'),
])
def test_calendar_1m_matches_ccxt_exchange(clear_data, ccxt_source, symbol):

    time_begin = '2024-01-01'
    time_end = '2024-06-30'

    indicators = lti.Indicators(
        f'ccxt.{ccxt_source}',
        time_begin,
        time_end,
        max_empty_bars_consecutive=5,
        max_empty_bars_fraction=0.5,
        **clear_data,
    )
    ohlcv_lti = indicators.OHLCV(symbol, '1M')

    time_ccxt, open_ccxt, high_ccxt, low_ccxt, close_ccxt, volume_ccxt = fetch_monthly_ohlcv_direct(
        ccxt_source,
        symbol,
        time_begin,
        time_end,
    )

    assert len(ohlcv_lti.time) > 0
    assert len(ohlcv_lti.time) == len(time_ccxt)
    assert np.array_equal(ohlcv_lti.time.astype('datetime64[ms]'), time_ccxt)
    assert np.array_equal(ohlcv_lti.open, open_ccxt)
    assert np.array_equal(ohlcv_lti.high, high_ccxt)
    assert np.array_equal(ohlcv_lti.low, low_ccxt)
    assert np.array_equal(ohlcv_lti.close, close_ccxt)
    assert np.allclose(ohlcv_lti.volume, volume_ccxt)

    np.testing.assert_array_equal(ohlcv_lti.volume, [217, 203, 217, 210, 217, 210])
    np.testing.assert_array_equal(ohlcv_lti.close, [102] * 6)
