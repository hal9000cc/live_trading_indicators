"""MOM(period=10, value='close')
Momentum: the absolute change of a selected field over a fixed number of bars."""
from types import SimpleNamespace

import numpy as np
from numba import njit

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'mom': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'mom', 'panel': 'Momentum'},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


@njit(cache=True)
def mom_calculate(values, period):

    n = len(values)
    result = np.empty(n, dtype=np.float64)

    # The first min(period, n) bars have no bar period bars earlier; when the
    # whole history is no longer than the period every value stays NaN.
    warmup = period if period < n else n
    result[:warmup] = np.nan

    # A plain two-point difference: NaN on either endpoint yields NaN and NaN
    # between the endpoints has no effect. No window sum, division or smoothing.
    for t in range(period, n):
        result[t] = values[t] - values[t - period]

    return result


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=10, value='close'):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(period)
    except TypeError:
        raise LTIExceptionBadParameterValue('period must be hashable') from None
    if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
        period = int(period)
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise LTIExceptionBadParameterValue('period must be a positive integer')
    period = int(period)

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    return indicators.get_indicator_out_cached(
        'MOM', _cached_calculation, symbol, timeframe,
        {'period': period, 'value': value}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=10, value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    # Larger periods all produce the same empty warmup, and need not fit in
    # Numba's integer argument. Keep the original period in cache and metadata.
    mom = mom_calculate(source_values, min(period, len(source_values)))

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value},
        'name': 'MOM',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'mom': mom,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
