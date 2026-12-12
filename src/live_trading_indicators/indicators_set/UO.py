"""UO(period_fast=7, period_mid=14, period_slow=28)
Ultimate Oscillator: the fixed weights 4, 2 and 1 of the argument names combine the buyer pressure over true range ratios of three independent windows into one row on a separate 0-100 scale.
The weights belong to the argument names, so the periods may coincide and come in any
order. Each sum holds the last N known observations of its own source on the full
history, following Pine math.sum. Missing observations retain that sum after warmup;
an unfinished window or zero sum of true ranges gives NaN. The first bar of the
whole history has no previous close, so its buyer
pressure and true range are NaN."""
from types import SimpleNamespace

import numpy as np
from numba import njit

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from .CMF import _add_window_value, _window_sum

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'uo': Output(unit='index', scale='uo', bounds=(0, 100)),
}, (
    {'kind': 'line', 'field': 'uo'},
    {'kind': 'axis_limits', 'scale': 'uo', 'min': 0, 'max': 100},
))
OUTPUT_SERIES = DRAWING.output_series()


def _period(name, value):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LTIExceptionBadParameterValue(f'{name} must be a positive integer')

    # A plain Python int keeps signed and unsigned NumPy inputs exact and keeps a
    # huge value out of the cache key as an exotic hashable subclass.
    return int(value)


@njit(inline='always')
def _add_compensated(total, correction, value):
    adjusted = value - correction
    updated = total + adjusted
    return updated, (updated - total) - adjusted


@njit(cache=True)
def _ring_uo(high, low, close, periods):
    n_bars = len(close)
    result = np.full(n_bars, np.nan, dtype=np.float64)
    offsets = (0, periods[0], periods[0] + periods[1])
    rings = np.empty((2, sum(periods)), dtype=np.float64)
    filled = np.zeros((2, 3), dtype=np.bool_)
    slots = np.zeros((2, 3), dtype=np.int64)
    totals = np.zeros((2, 3), dtype=np.float64)
    corrections = np.zeros((2, 3), dtype=np.float64)
    window_sums = np.zeros((2, 3), dtype=np.float64)
    smallest = np.full(2, np.inf, dtype=np.float64)
    largest = np.zeros(2, dtype=np.float64)

    # Bar zero has no previous close. BP and TR may have different gaps on later bars.
    for index in range(1, n_bars):
        previous = close[index - 1]
        lower = np.minimum(low[index], previous)
        values = (close[index] - lower, np.maximum(high[index], previous) - lower)
        for series in range(2):
            value = values[series]
            if np.isnan(value):
                continue
            if value != 0.0:
                # Keep the guarded input scale and dynamic range of each series.
                if value < 2.0 ** -400 or value > 2.0 ** 400:
                    return None
                smallest[series] = min(smallest[series], value)
                largest[series] = max(largest[series], value)
                if largest[series] > smallest[series] * 2.0 ** 24:
                    return None

            for window in range(3):
                period = periods[window]
                slot = slots[series, window]
                start = offsets[window]
                position = start + slot
                total, correction = _add_compensated(totals[series, window], corrections[series, window], value)
                rings[series, position] = value

                wrapped = slot + 1 == period
                window_sums[series, window] = total
                if wrapped:
                    # The next turn combines its growing prefix with a suffix of
                    # this block. Store the suffixes in place before the slots
                    # are reused, so an eviction never subtracts large values.
                    suffix, suffix_correction = 0.0, 0.0
                    for position in range(start + period - 1, start, -1):
                        suffix, suffix_correction = _add_compensated(
                            suffix, suffix_correction, rings[series, position])
                        rings[series, position] = suffix
                    filled[series, window] = True
                    total, correction = 0.0, 0.0
                elif filled[series, window]:
                    window_sums[series, window] += rings[series, position + 1]
                totals[series, window] = total
                corrections[series, window] = correction
                slots[series, window] = 0 if wrapped else slot + 1

        weighted = 0.0
        for window in range(3):
            denominator = window_sums[1, window]
            if not filled[0, window] or not filled[1, window] or denominator <= 0.0:
                break
            numerator = window_sums[0, window]
            weighted += (4 >> window) * (numerator / denominator)
        else:
            result[index] = weighted * 100.0 / 7.0
    return result


@njit(cache=True)
def _pine_sum(source, period):

    result = np.full(len(source), np.nan)
    if period > len(source):
        return result
    window = np.empty(period, dtype=np.float64)
    partials = [0.0]
    large_partials = [0.0]
    count = 0
    nonfinite = 0
    for index in range(len(source)):
        value = source[index]
        if not np.isnan(value):
            slot = count % period
            if count >= period:
                outgoing = window[slot]
                if np.isfinite(outgoing):
                    _add_window_value(partials, large_partials, -outgoing)
                else:
                    nonfinite -= 1
            window[slot] = value
            # An overflowing difference is known, unlike a missing observation.
            # Keep its window position, but never feed infinity into finite bins.
            if np.isfinite(value):
                _add_window_value(partials, large_partials, value)
            else:
                nonfinite += 1
            count += 1
        if count >= period and nonfinite == 0:
            result[index] = _window_sum(partials, large_partials)
    return result


def _window_fraction(bp, tr, period, n_bars):

    if period > n_bars:
        return np.full(n_bars, np.nan, dtype=np.longdouble), np.zeros(n_bars, dtype=np.int32)
    # Pine counts known observations separately for BP and TR; their gaps need not
    # align. Reuse the accepted exact-sum primitives with a ring of known values.
    bp_sum = _pine_sum(bp, period)
    tr_sum = _pine_sum(tr, period)
    known = np.isfinite(bp_sum) & np.isfinite(tr_sum) & (tr_sum > 0.0)
    bp_mantissa, bp_exponent = np.frexp(bp_sum)
    tr_mantissa, tr_exponent = np.frexp(tr_sum)
    with np.errstate(divide='ignore', invalid='ignore'):
        mantissa = np.divide(bp_mantissa.astype(np.longdouble), tr_mantissa,
                             out=np.full(n_bars, np.nan, dtype=np.longdouble), where=known)
    return mantissa, bp_exponent - tr_exponent


def _weighted_percentage(fast, mid, slow):

    # Keep each quotient's exponent until the final percentage. A quotient may be
    # below float64's minimum while its percentage is representable. Aligning the
    # mantissas also bounds the weighted arithmetic independently of platform
    # longdouble's exponent range; its extra precision, where available, guards
    # rounding at the largest finite float64 output.
    # A zero numerator has no scale: its denominator must not shift other
    # contributions below the platform's exponent range. NaNs still propagate.
    no_scale = np.iinfo(np.int32).min
    exponent = np.maximum.reduce(tuple(
        np.where(part[0] != 0.0, part[1], no_scale) for part in (fast, mid, slow)))
    exponent = np.where(exponent == no_scale, 0, exponent)
    with np.errstate(over='ignore', under='ignore', invalid='ignore'):
        fast_value = np.ldexp(fast[0], fast[1] - exponent)
        mid_value = np.ldexp(mid[0], mid[1] - exponent)
        slow_value = np.ldexp(slow[0], slow[1] - exponent)
        percentage = (4.0 * fast_value + 2.0 * mid_value + slow_value) * 100.0 / 7.0

        # Windows NumPy ldexp can round incorrectly when the scaling power is
        # subnormal. Split that power so the final multiplication rounds the output.
        float64 = np.finfo(np.float64)
        subnormal_scale = exponent < float64.minexp
        exponent = np.where(subnormal_scale, exponent - float64.minexp, exponent)
        scaled = np.ldexp(percentage, exponent)
        scaled[subnormal_scale] *= float64.tiny
        return scaled.astype(np.float64)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_fast=7, period_mid=14, period_slow=28):

    period_fast = _period('period_fast', period_fast)
    period_mid = _period('period_mid', period_mid)
    period_slow = _period('period_slow', period_slow)

    return indicators.get_indicator_out_cached(
        'UO', _cached_calculation, symbol, timeframe,
        {'period_fast': period_fast, 'period_mid': period_mid, 'period_slow': period_slow},
        time_begin, time_end)


def _stable_uo(high, low, close, periods):
    # The previous close is unknown on the very first bar of the whole history, so its
    # borders, and with them BP and TR, stay NaN there. NumPy minimum and maximum carry
    # a missing bar or a missing close into both borders of that bar.
    prev_close = np.full(close.shape, np.nan, dtype=np.float64)
    prev_close[1:] = close[:-1]
    lower = np.minimum(low, prev_close)
    upper = np.maximum(high, prev_close)
    with np.errstate(over='ignore', invalid='ignore'):
        bp = np.ascontiguousarray(close - lower)
        tr = np.ascontiguousarray(upper - lower)

    return _weighted_percentage(*(_window_fraction(bp, tr, period, len(close)) for period in periods))


def _calculate(indicators, symbol, timeframe, out_for_grow,
               period_fast=7, period_mid=14, period_slow=28):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    periods = (period_fast, period_mid, period_slow)
    n_bars = len(ohlcv.time)
    # Only bars after the first can fill a window. Keep arbitrarily large Python
    # periods out of the JIT and avoid allocating rings for impossible warmup.
    if max(periods) >= n_bars:
        uo = np.full(n_bars, np.nan, dtype=np.float64)
    else:
        uo = _ring_uo(ohlcv.high, ohlcv.low, ohlcv.close, periods)
        if uo is None:
            uo = _stable_uo(ohlcv.high, ohlcv.low, ohlcv.close, periods)
    assert uo.dtype == np.float64

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_fast': period_fast, 'period_mid': period_mid,
                       'period_slow': period_slow},
        'name': 'UO',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'uo': uo,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
