"""WMA(period=9, value='close')
Weighted moving average (Linear Weighted Moving Average, LWMA): last N observations weighted 1..N, oldest to newest."""
from types import SimpleNamespace

import numpy as np

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import wma_calculate
from ..exceptions import *

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'wma': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'wma', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=9, value='close'):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(period)
    except TypeError:
        raise LTIExceptionBadParameterValue('period must be hashable') from None
    if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
        period = int(period)
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise LTIExceptionBadParameterValue('period must be a positive integer')

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    return indicators.get_indicator_out_cached(
        'WMA', _cached_calculation, symbol, timeframe,
        {'period': period, 'value': value}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=9, value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    # The kernel sees the full available history and a validated period; a period
    # longer than the axis returns all NaN without touching period-sized memory.
    wma = wma_calculate(source_values, period)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value},
        'name': 'WMA',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'wma': wma,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
