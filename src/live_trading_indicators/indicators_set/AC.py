"""AC(period_fast=5, period_slow=34, period_signal=5)
Accelerator oscillator: the Awesome oscillator minus a simple moving average of itself."""
from types import SimpleNamespace

import numpy as np

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from ..move_average import ma_calculate, MA_Type

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'ac': Output(unit='price', scale='ac'),
}, (
    {'kind': 'bars', 'field': 'ac', 'color_by': 'increment'},
    {'kind': 'level', 'scale': 'ac', 'value': 0},
))
OUTPUT_SERIES = DRAWING.output_series()


def _positive_period(name, value):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LTIExceptionBadParameterValue(f'{name} must be a positive integer')

    return int(value)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_fast=5, period_slow=34, period_signal=5):

    period_fast = _positive_period('period_fast', period_fast)
    period_slow = _positive_period('period_slow', period_slow)
    period_signal = _positive_period('period_signal', period_signal)
    if period_fast >= period_slow:
        raise LTIExceptionBadParameterValue('period_fast must be less than period_slow')

    return indicators.get_indicator_out_cached(
        'AC', _cached_calculation, symbol, timeframe,
        {'period_fast': period_fast, 'period_slow': period_slow, 'period_signal': period_signal},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow,
               period_fast=5, period_slow=34, period_signal=5):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    time = ohlcv.time

    # One warm bar needs a full slow window and a full signal window on top of it.
    # Shorter history stays NaN: the standalone Awesome would refuse its long SMA
    # here, and a period longer than the history never reaches the window convolution.
    if len(ohlcv) < period_slow + period_signal - 1:
        ac = np.full(len(time), np.nan, dtype=np.float64)
    else:
        # The published Awesome is the only source: it owns the (high+low)/2 median
        # price and the two plain SMAs, and AC reads its non-normalized difference.
        awesome = indicators.Awesome.full_data(symbol, timeframe,
                                               period_fast=period_fast, period_slow=period_slow,
                                               ma_type_fast='sma', ma_type_slow='sma',
                                               normalized=False)

        # A live bar can form between the two reads of the pool history.
        bars_count = min(len(time), len(awesome))
        values = awesome.awesome[:bars_count]
        # The signal average of a row that starts with the slow warmup pushes the
        # first AC to the bar period_slow + period_signal - 2, exactly as the NaN
        # prefix of a too short history leaves the whole row without a value.
        ac = values - ma_calculate(values, period_signal, MA_Type.sma)
        time = time[:bars_count]

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_fast': period_fast, 'period_slow': period_slow,
                       'period_signal': period_signal},
        'name': 'AC',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': time,
        'ac': ac,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
