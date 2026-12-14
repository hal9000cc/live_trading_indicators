"""Keltner(period=10, multiplier=1, period_atr=10, ma_type='ema', ma_type_atr='mma')
Keltner channel."""
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output, PRICE_OUTPUT
from ..move_average import ma_calculate, MA_Type

# Both windows count bars, so the nested ATR is reported under its own period_atr.
POSITIVE_WINDOW_SETTINGS = ('period', 'period_atr')

DRAWING = DrawingDeclaration({
    'mid_line': PRICE_OUTPUT,
    'up_line': PRICE_OUTPUT,
    'down_line': PRICE_OUTPUT,
    'width': Output(scale='width'),
}, (
    {'kind': 'line', 'field': 'mid_line'},
    {'kind': 'line', 'field': 'up_line'},
    {'kind': 'line', 'field': 'down_line'},
    {'kind': 'line', 'field': 'width'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow,
                      period=10, multiplier=1, period_atr=10, ma_type='ema', ma_type_atr='mma'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    atr = indicators.ATR.full_data(symbol, timeframe, smooth=period_atr, ma_type=ma_type_atr)

    bars_count = min(len(ohlcv), len(atr))
    ohlcv = ohlcv[:bars_count]
    atr = atr[:bars_count]

    mid_line = ma_calculate(ohlcv.close, period, MA_Type.cast(ma_type))
    up_line = mid_line + atr.atr * multiplier
    down_line = mid_line - atr.atr * multiplier

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'multiplier': multiplier, 'period_atr': period_atr, 'ma_type': ma_type, 'ma_type_atr': ma_type_atr},
        'name': 'Keltner',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'mid_line': mid_line,
        'up_line': up_line,
        'down_line': down_line,
        'width': (up_line - down_line) / mid_line,
        'allowed_nan': True
    }, drawing=DRAWING)

