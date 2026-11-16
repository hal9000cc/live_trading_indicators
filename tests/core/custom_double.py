"""User-defined indicator fixture, loaded through custom_indicators."""
from live_trading_indicators import IndicatorData


def get_indicator_out(indicators, symbol, timeframe, out_for_grow):
    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    return IndicatorData({
        'indicators': indicators, 'parameters': {}, 'name': 'double',
        'symbol': symbol, 'timeframe': timeframe, 'time': ohlcv.time,
        'test': ohlcv.close * 2, 'allowed_nan': False,
    })
