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
def _add_partial(partials, value):
    # Keep the rounding error of each addition as a separate, non-overlapping
    # component. Adding -outgoing then removes the original float exactly,
    # including bits too small to survive addition to the largest component.
    # The number of components is bounded by the float64 exponent range,
    # rather than by the number of bars or the requested window length.
    used = 0
    for index in range(len(partials)):
        other = partials[index]
        if abs(value) < abs(other):
            value, other = other, value
        total = value + other
        # Publication can exceed float64 even though the live, scaled bins
        # remain finite. Do not put an infinity (and its NaN error) in a list.
        if not np.isfinite(total):
            return False
        error = other - (total - value)
        if error != 0.0:
            partials[used] = error
            used += 1
        value = total
    if used == len(partials):
        partials.append(value)
    else:
        partials[used] = value
    while len(partials) > used + 1:
        partials.pop()
    return True


@njit(cache=True)
def _sum_partials(partials, sticky=0.0):
    # Round only for publication; keep the expansion intact for the next bar.
    total = 0.0
    index = len(partials)
    error = 0.0
    while index:
        index -= 1
        value = total
        other = partials[index]
        total = value + other
        error = other - (total - value)
        if error != 0.0:
            break
    # If the remaining tail continues in the rounding direction, resolve the
    # halfway case before the final float64 rounding.
    tail = partials[index - 1] if index else sticky
    if ((error < 0.0 and tail < 0.0) or
            (error > 0.0 and tail > 0.0)):
        twice_error = error * 2.0
        rounded = total + twice_error
        if rounded - total == twice_error:
            total = rounded
    return total


@njit(cache=True)
def _sum_near_overflow(partials, large_partials):
    # A leading component can represent 2**1024 while its negative tail makes
    # the rounded window sum finite. Combine ALL corrections in half units,
    # round there, then undo the single power-of-two scale. The live bins stay
    # untouched. Any overflow in half units is outside float64 after rescaling.
    combined = [0.0]
    underflow = [0.0]
    for value in partials:
        half = value * 0.5
        _add_partial(combined, half)
        # Halving a subnormal can lose half an ulp. Preserve its sign for the
        # final halfway decision; every other remaining tail dominates it.
        _add_partial(underflow, value - half * 2.0)
    for value in large_partials:
        half = np.ldexp(value, 511)
        if not np.isfinite(half) or not _add_partial(combined, half):
            return np.nan
    total = np.ldexp(_sum_partials(combined, _sum_partials(underflow)), 1)
    return total if np.isfinite(total) else np.nan


@njit(cache=True)
def _add_window_value(partials, large_partials, value):
    # Keep large inputs in a second expansion, scaled by an exact power of two.
    # In either bin, even int64-max bars cannot overflow its intermediate sum:
    # ordinary inputs are < 2**512 and scaled inputs are < 2**512.
    # Small/subnormal inputs retain their original precision in the first bin.
    if abs(value) >= 2.0 ** 512:
        _add_partial(large_partials, np.ldexp(value, -512))
    else:
        _add_partial(partials, value)


@njit(cache=True)
def _window_sum(partials, large_partials):
    if len(large_partials) == 1 and large_partials[0] == 0.0:
        return _sum_partials(partials)
    # Only this disposable publication buffer can exceed float64. The exact
    # live expansions survive, so removing an outlier restores the next window.
    combined = partials.copy()
    for value in large_partials:
        unscaled = np.ldexp(value, 512)
        if not np.isfinite(unscaled) or not _add_partial(combined, unscaled):
            return _sum_near_overflow(partials, large_partials)
    return _sum_partials(combined)


@njit(cache=True)
def cmf_calculate(flows, volumes, period):

    n = len(flows)
    result = np.full(n, np.nan)
    if period > n:
        return result

    # Each expansion represents only the current consecutive-bar window.
    # Missing values are counted separately and cannot poison later windows.
    flow_partials = [0.0]
    volume_partials = [0.0]
    large_flow_partials = [0.0]
    large_volume_partials = [0.0]
    flow_unknown = 0
    volume_unknown = 0

    for t in range(n):
        # Remove first: for period=1 even very differently scaled successive
        # bars never need to share an intermediate sum.
        if t >= period:
            outgoing_flow = flows[t - period]
            if not np.isfinite(outgoing_flow):
                flow_unknown -= 1
            else:
                _add_window_value(flow_partials, large_flow_partials, -outgoing_flow)

            outgoing_volume = volumes[t - period]
            if not np.isfinite(outgoing_volume):
                volume_unknown -= 1
            else:
                _add_window_value(volume_partials, large_volume_partials, -outgoing_volume)

        incoming_flow = flows[t]
        if not np.isfinite(incoming_flow):
            flow_unknown += 1
        else:
            _add_window_value(flow_partials, large_flow_partials, incoming_flow)

        incoming_volume = volumes[t]
        if not np.isfinite(incoming_volume):
            volume_unknown += 1
        else:
            _add_window_value(volume_partials, large_volume_partials, incoming_volume)

        if t >= period - 1 and flow_unknown == 0 and volume_unknown == 0:
            volume_sum = _window_sum(volume_partials, large_volume_partials)
            if volume_sum > 0.0:
                result[t] = _window_sum(flow_partials, large_flow_partials) / volume_sum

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
