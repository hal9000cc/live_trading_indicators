"""CHOP(period=14, offset=0)
Choppiness Index: how far the sum of true ranges of the last `period` bars exceeds the
high-low range of the same window, `100 * log10(S / R) / log10(period)`. The single float64
row stays on the original OHLCV time axis. TR follows the public ATR rule over the full
history: the first bar is high-low, every other bar also accounts for the previous close.
Signed `offset` moves the row across bars of the full history: out[i] = base[i - offset],
outside the history is NaN and |offset| no smaller than the whole history yields only NaN.
The unshifted row is NaN for the first period-1 bars and for every window holding a missing
value, a zero range or a nonpositive TR sum; after such a bar leaves the window the
calculation resumes. Every finite formula value is kept, including values above 100 when a
price gap widens the sum beyond the window range. Reference levels 38.2 and 61.8 draw on the
indicator's own panel, which is never clamped to 100."""
from types import SimpleNamespace

import numpy as np
from numba import njit

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from .CMF import _add_partial, _add_window_value, _window_sum, _sum_partials
from .DonchianChannels import _shifted

# Validate every public request before the shared cache can build a key from it:
# bool, float, unhashable and unsupported types must never reach the key, and equal
# values of different integer types must hit one entry. Normalized Python ints keep
# huge signed offsets exact in the key and in the result metadata.
no_cached = True

DRAWING = DrawingDeclaration({
    'chop': Output(unit='index', scale='chop'),
}, (
    {'kind': 'line', 'field': 'chop'},
    {'kind': 'level', 'scale': 'chop', 'value': 38.2},
    {'kind': 'level', 'scale': 'chop', 'value': 61.8},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def chop_windows(tr, tr_exponent, high, low, period):

    # Each window holds exactly `period` consecutive bars ending at the current one. The TR
    # sum reuses the accepted compensated kernel, so a published S is the correctly rounded
    # exact sum of the window, like math.fsum. Both deques carry bar indices only for finite
    # inputs and expire them by the original bar, so extrema cost O(1) amortized per bar
    # without any O(n * period) matrix. A missing bar poisons the windows containing it and
    # nothing else: it is skipped by the deques, counted apart from the sum, and both
    # recover automatically once it leaves the window.
    n = tr.shape[0]
    s = np.full(n, np.nan)
    r = np.full(n, np.nan)
    sum_exponent = np.zeros(n, dtype=np.int64)
    range_exponent = np.zeros(n, dtype=np.int64)
    if n == 0 or period > n:
        return s, r, sum_exponent, range_exponent

    sum_partials = [0.0]
    large_sum_partials = [0.0]

    max_idx = np.empty(n, dtype=np.int64)  # bars with monotone decreasing high
    min_idx = np.empty(n, dtype=np.int64)  # bars with monotone increasing low
    max_head = 0
    max_tail = 0
    min_head = 0
    min_tail = 0
    unknown = 0  # non-finite TR bars still inside the window

    for t in range(n):
        # Remove first, exactly like the accepted window sum: successive bars never
        # need to share an intermediate accumulator. A missing high or low always
        # poisons that bar's TR, because the ATR row derives tr from them, so the one
        # TR counter marks every window that lacks any usable value.
        if t >= period:
            outgoing = t - period

            leaving_tr = tr[outgoing]
            if not np.isfinite(leaving_tr):
                unknown -= 1
            elif tr_exponent[outgoing]:
                _add_partial(large_sum_partials, -np.ldexp(leaving_tr, -511))
            else:
                _add_window_value(sum_partials, large_sum_partials, -leaving_tr)

        incoming_tr = tr[t]
        if not np.isfinite(incoming_tr):
            unknown += 1
        elif tr_exponent[t]:
            _add_partial(large_sum_partials, np.ldexp(incoming_tr, -511))
        else:
            _add_window_value(sum_partials, large_sum_partials, incoming_tr)

        current_high = high[t]
        if np.isfinite(current_high):
            while max_tail > max_head and high[max_idx[max_tail - 1]] <= current_high:
                max_tail -= 1
            max_idx[max_tail] = t
            max_tail += 1

        current_low = low[t]
        if np.isfinite(current_low):
            while min_tail > min_head and low[min_idx[min_tail - 1]] >= current_low:
                min_tail -= 1
            min_idx[min_tail] = t
            min_tail += 1

        oldest = t - period + 1
        while max_head < max_tail and max_idx[max_head] < oldest:
            max_head += 1
        while min_head < min_tail and min_idx[min_head] < oldest:
            min_head += 1

        # With every bar of a full window finite both deques hold at least the
        # current bar. The kernel publishes the raw sums and ranges; the mask
        # and the logarithm below belong to NumPy.
        if t >= period - 1 and unknown == 0:
            s[t] = _window_sum(sum_partials, large_sum_partials)
            if not np.isfinite(s[t]):
                # TR is nonnegative: an overflowing sum still has a finite logarithm.
                # Publish in the accumulator's exact power-of-two units instead of
                # discarding the window. Small-bin rounding cannot affect this scale.
                s[t] = _sum_partials(large_sum_partials) + np.ldexp(_sum_partials(sum_partials), -512)
                sum_exponent[t] = 512
            r[t] = high[max_idx[max_head]] - low[min_idx[min_head]]
            if np.isinf(r[t]):
                r[t] = high[max_idx[max_head]] * 0.5 - low[min_idx[min_head]] * 0.5
                range_exponent[t] = 1

    return s, r, sum_exponent, range_exponent


def _true_range(high, low, close):
    # Same vector rule as ATR.tr, without constructing its unrelated ATR% output.
    # Only overflowing differences use half units; ordinary TR rounding is unchanged.
    if len(high) == 0:
        return np.empty(0, dtype=np.float64), np.empty(0, dtype=np.int64)
    with np.errstate(over='ignore', invalid='ignore', under='ignore'):
        current = high - low
        previous_high = np.hstack((np.zeros(1), np.abs(close[:-1] - high[1:])))
        previous_low = np.hstack((np.zeros(1), np.abs(close[:-1] - low[1:])))
        tr = np.vstack((current, previous_low, previous_high)).max(0)
        exponent = np.zeros(len(tr), dtype=np.int64)
        overflow = np.isinf(tr)
        if overflow.any():
            indices = np.flatnonzero(overflow)
            half_high = high[indices] * 0.5
            half_low = low[indices] * 0.5
            half_tr = half_high - half_low
            later = indices > 0
            prev = close[indices[later] - 1] * 0.5
            half_tr[later] = np.maximum(half_tr[later],
                                        np.maximum(np.abs(prev - half_high[later]),
                                                   np.abs(prev - half_low[later])))
            tr[overflow] = half_tr
            exponent[overflow] = 1
    return tr, exponent


def _chop_base(tr, tr_exponent, high, low, period):

    n_bars = tr.shape[0]
    if period > n_bars:
        # No bar ever completes a window, and a huge Python integer period must never
        # reach Numba's int64 argument. The original period stays in cache and metadata.
        return np.full(n_bars, np.nan, dtype=np.float64)

    s, r, sum_exponent, range_exponent = chop_windows(
        np.ascontiguousarray(tr), tr_exponent, np.ascontiguousarray(high), np.ascontiguousarray(low), period)

    # Where the kernel published a finite sum and a finite positive range, the single
    # rounded division and log10 mirror `100 * log10(S / R) / log10(N)`. The operation
    # order is the scalar one: multiply by 100 after the logarithm, then divide by
    # log10(N), never a folded factor.
    defined = np.isfinite(s) & np.isfinite(r) & (s > 0.0) & (r > 0.0)
    with np.errstate(divide='ignore', invalid='ignore', over='ignore', under='ignore'):
        ordinary = defined & (sum_exponent == 0) & (range_exponent == 0)
        ratio = np.divide(s, r, out=np.full(n_bars, np.nan, dtype=np.float64), where=ordinary)
        log_ratio = np.full(n_bars, np.nan, dtype=np.float64)
        np.log10(ratio, out=log_ratio, where=np.isfinite(ratio) & (ratio > 0.0))
        fallback = defined & ~np.isfinite(log_ratio)
        # Decompose only exceptional ratios; keep ordinary-window rounding unchanged.
        # Bounded mantissas avoid overflow/underflow and preserve exact powers of two.
        sm, se = np.frexp(s[fallback])
        rm, re = np.frexp(r[fallback])
        log_ratio[fallback] = (np.log10(sm / rm)
                               + (se - re + sum_exponent[fallback] - range_exponent[fallback]) * np.log10(2.0))
        chop = (100.0 * log_ratio) / np.log10(period)

    assert chop.dtype == np.float64
    return chop


def _check_int(name, value, least):

    # Check the supplied object before int() can erase an unhashable subclass.
    # np.timedelta64 derives from np.integer, so only signed and unsigned integer
    # dtypes normalize; everything else reaches the plain check below intact.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or (least is not None and value < least):
        raise LTIExceptionBadParameterValue(f'{name} must be an integer' if least is None
                                            else f'{name} must be an integer of at least {least}')
    return int(value)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=14, offset=0):

    period = _check_int('period', period, 2)
    offset = _check_int('offset', offset, None)

    return indicators.get_indicator_out_cached(
        'CHOP', _cached_calculation, symbol, timeframe,
        {'period': period, 'offset': offset}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=14, offset=0):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    tr, tr_exponent = _true_range(ohlcv.high, ohlcv.low, ohlcv.close)
    base = _chop_base(tr, tr_exponent, ohlcv.high, ohlcv.low, period)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'offset': offset},
        'name': 'CHOP',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'chop': _shifted(base, offset),
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
