"""EMA(period, value='close')
Exponential moving average."""
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

# The smoothing window counts bars.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'ema': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'ema', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period, value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    out = ma_calculate(source_values, period, MA_Type.ema)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value},
        'name': 'EMA',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'ema': out,
        'allowed_nan': True
    }, drawing=DRAWING)


