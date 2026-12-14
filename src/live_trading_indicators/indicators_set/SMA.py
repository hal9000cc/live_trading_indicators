"""SMA(period, value='close')
Simple moving average."""
from ..move_average import ma_calculate, MA_Type
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import LTIExceptionBadParameterValue

DRAWING = DrawingDeclaration({
    'sma': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'sma', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period, value='close'):

    if isinstance(period, int) and period < 1:
        raise LTIExceptionBadParameterValue('period must be an integer of at least 1')

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    out = ma_calculate(source_values, period, MA_Type.sma)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value},
        'name': 'SMA',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'sma': out,
        'allowed_nan': True
    }, drawing=DRAWING)

