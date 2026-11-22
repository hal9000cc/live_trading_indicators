"""CMF(period=20)
Chaikin Money Flow: volume weighted position of the close within the bar range."""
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
    'cmf': Output(unit='fraction', scale='cmf', bounds=(-1, 1)),
}, (
    {'kind': 'line', 'field': 'cmf'},
    {'kind': 'level', 'scale': 'cmf', 'value': 0},
    {'kind': 'axis_limits', 'scale': 'cmf', 'min': -1, 'max': 1},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def cmf_calculate(flows, volumes, period):

    n = len(flows)
    result = np.full(n, np.nan)
    if period > n:
        return result

    # A running window over consecutive bars: plain O(N) work without O(N * period)
    # temporaries, and no NaN-poisoned cumsum. Skipped entries are counted, not
    # summed, so one unknown volume poisons only the windows that contain it and
    # the first later full window with known volumes resumes.
    flow_sum = 0.0
    volume_sum = 0.0
    flow_unknown = 0
    volume_unknown = 0

    for t in range(n):
        incoming_flow = flows[t]
        if np.isnan(incoming_flow):
            flow_unknown += 1
        else:
            flow_sum += incoming_flow

        incoming_volume = volumes[t]
        if np.isnan(incoming_volume):
            volume_unknown += 1
        else:
            volume_sum += incoming_volume

        if t >= period:
            outgoing_flow = flows[t - period]
            if np.isnan(outgoing_flow):
                flow_unknown -= 1
            else:
                flow_sum -= outgoing_flow

            outgoing_volume = volumes[t - period]
            if np.isnan(outgoing_volume):
                volume_unknown -= 1
            else:
                volume_sum -= outgoing_volume

        # A full window of known bars with a zero volume base has no flow share
        # to report; a positive base and a zero flow sum is the exact value 0.
        if t >= period - 1 and flow_unknown == 0 and volume_unknown == 0 and volume_sum > 0.0:
            result[t] = flow_sum / volume_sum

    return result


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=20):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(period)
    except TypeError:
        raise LTIExceptionBadParameterValue('period must be hashable') from None
    if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
        period = int(period)
    if isinstance(period, bool) or not isinstance(period, int) or period < 1:
        raise LTIExceptionBadParameterValue('period must be a positive integer')

    return indicators.get_indicator_out_cached(
        'CMF', _cached_calculation, symbol, timeframe, {'period': period}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=20):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    high = ohlcv.high
    low = ohlcv.low
    close = ohlcv.close
    volume = np.asarray(ohlcv.volume, dtype=np.float64)

    bar_range = high - low
    closing_balance = (close - low) - (high - close)
    with np.errstate(divide='ignore', invalid='ignore'):
        k = np.where(bar_range == 0, 0.0, closing_balance / bar_range)
    flow = k * volume

    # A period longer than the history has no full window: the kernel returns all
    # NaN without letting the Python integer overflow its int64 argument.
    n_bars = len(ohlcv.time)
    cmf = cmf_calculate(np.ascontiguousarray(flow), np.ascontiguousarray(volume), min(period, n_bars + 1))

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period},
        'name': 'CMF',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'cmf': cmf,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
