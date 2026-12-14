"""MA(period, value='close', ma_type='sma')
Moving average of different types: 'sma', 'ema', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw'
Parameters:
    value - quote value used (can be 'open', 'high', 'low', 'close', 'volume')
    period - moving average period, int
    ma_type - moving average type (can be 'sma', 'ema', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw')"""

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

# The window counts bars for every ma_type.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'move_average': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'move_average', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period, value='close', ma_type='sma'):

    ma_type_enum = MA_Type.cast(ma_type)

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    out = ma_calculate(source_values, period, ma_type_enum)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value, 'ma_type': ma_type},
        'name': 'SMA',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'move_average': out,
        'allowed_nan': True
    }, drawing=DRAWING)


