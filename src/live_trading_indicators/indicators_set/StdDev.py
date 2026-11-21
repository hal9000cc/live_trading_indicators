"""StdDev(period=20, value='close', ddof=0)
Standard deviation of a selected field over its last observations, NaN values skipped."""
from types import SimpleNamespace

import numpy as np

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from ..rolling_statistics import calc_std_deviations_skip_nan

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'stddev': Output(source_parameter='value'),
}, (
    {'kind': 'line', 'field': 'stddev', 'panel': 'StdDev'},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


def _normalize_int(value, name):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise LTIExceptionBadParameterValue(f'{name} must be an integer')
    return int(value)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=20, value='close', ddof=0):

    period = _normalize_int(period, 'period')
    if period < 1:
        raise LTIExceptionBadParameterValue('period must be a positive integer')

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    ddof = _normalize_int(ddof, 'ddof')
    if ddof not in (0, 1):
        raise LTIExceptionBadParameterValue('ddof must be 0 or 1')

    return indicators.get_indicator_out_cached(
        'StdDev', _cached_calculation, symbol, timeframe,
        {'period': period, 'value': value, 'ddof': ddof}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=20, value='close', ddof=0):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    # A period longer than the whole history can never collect N observations, and
    # a huge Python integer must not reach Numba's argument marshalling at all.
    if period > len(source_values):
        stddev = np.full(len(source_values), np.nan, dtype=np.float64)
    else:
        stddev = calc_std_deviations_skip_nan(source_values, period, ddof)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'value': value, 'ddof': ddof},
        'name': 'StdDev',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'stddev': stddev,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
