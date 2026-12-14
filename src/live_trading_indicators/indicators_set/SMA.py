"""SMA(period, value='close')
Simple moving average."""
from types import SimpleNamespace

import numpy as np

from ..move_average import ma_calculate, MA_Type
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import LTIExceptionBadParameterValue

no_cached = True

DRAWING = DrawingDeclaration({
    'sma': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'sma', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period, value='close'):

    is_integer = (isinstance(period, int)
                  or isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'))
    if is_integer and period < 1:
        raise LTIExceptionBadParameterValue('period must be an integer of at least 1')

    return indicators.get_indicator_out_cached(
        'SMA', _cached_calculation, symbol, timeframe,
        {'period': period, 'value': value}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period, value='close'):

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


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
# Preserve the calculation signature inspected by the catalog and public help.
get_indicator_out.__wrapped__ = _calculate

