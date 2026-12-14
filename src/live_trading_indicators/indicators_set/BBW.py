"""BBW(period=20, deviation=2, ma_type='sma', value='close', highest_expansion_length=125, lowest_contraction_length=125)
Bollinger BandWidth: band width as a percent of the middle line and optional rolling extremes."""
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

# The band window counts bars; the two rolling-extreme lengths stay switchable with 0.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'bbw': Output(unit='percent', scale='bbw'),
    'highest_expansion': Output(unit='percent', scale='bbw'),
    'lowest_contraction': Output(unit='percent', scale='bbw'),
}, (
    {'kind': 'line', 'field': 'bbw'},
    {'kind': 'line', 'field': 'highest_expansion'},
    {'kind': 'line', 'field': 'lowest_contraction'},
))
OUTPUT_SERIES = DRAWING.output_series()


def _check_length(name, length):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(length)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(length, np.integer) and length.dtype.kind in ('i', 'u'):
        length = int(length)
    if isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise LTIExceptionBadParameterValue(f'{name} must be a nonnegative integer')
    return length


@njit(cache=True)
def rolling_extreme(values, window, warmup, find_max):

    # Windows are measured in bars. A NaN source bar holds the previous result;
    # the next finite source evaluates only observations still inside its window.
    # The first `warmup` bars stay NaN.
    n = values.shape[0]
    out = np.full(n, np.nan)

    obs_bar = np.empty(n, dtype=np.int64)  # bar of observation number k
    deque = np.empty(n, dtype=np.int64)  # observation numbers with monotone values
    head = 0
    tail = 0
    count = 0
    last = np.nan

    for t in range(n):
        value = values[t]
        if not np.isnan(value):
            while tail > head:
                kept = values[obs_bar[deque[tail - 1]]]
                if find_max and kept <= value or (not find_max) and kept >= value:
                    tail -= 1
                else:
                    break
            obs_bar[count] = t
            deque[tail] = count
            tail += 1
            count += 1

            # Expire observations by their original bar, not their sequence number.
            expired = t - window + 1
            while head < tail and obs_bar[deque[head]] < expired:
                head += 1
            # Only published values may be carried over a later NaN bar.
            if t >= warmup:
                last = values[obs_bar[deque[head]]]

        if t >= warmup:
            out[t] = last

    return out


def _rolling_extreme(values, length, find_max):

    # An incomplete window stays NaN. Guard huge Python integers before Numba
    # conversion, without changing the warmup of an already loaded prefix.
    if length > values.size:
        return np.full(values.size, np.nan, dtype=np.float64)
    return rolling_extreme(values, length, length - 1, find_max)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=20, deviation=2, ma_type='sma',
                      value='close', highest_expansion_length=125, lowest_contraction_length=125):

    highest_expansion_length = _check_length('highest_expansion_length', highest_expansion_length)
    lowest_contraction_length = _check_length('lowest_contraction_length', lowest_contraction_length)

    return indicators.get_indicator_out_cached(
        'BBW', _cached_calculation, symbol, timeframe,
        {'period': period, 'deviation': deviation, 'ma_type': ma_type, 'value': value,
         'highest_expansion_length': highest_expansion_length,
         'lowest_contraction_length': lowest_contraction_length},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=20, deviation=2, ma_type='sma', value='close',
               highest_expansion_length=125, lowest_contraction_length=125):

    # BollingerBands sets np.seterr and does not restore it. np.errstate captures
    # the user's complete np.geterr() on entry and returns it even when the
    # dependency overwrites the global state; it also quiets this width division.
    with np.errstate(divide='ignore', invalid='ignore'):
        bands = indicators.BollingerBands.full_data(symbol, timeframe, period=period, deviation=deviation,
                                                    ma_type=ma_type, value=value)
        mid_line = bands.mid_line
        bbw = 100.0 * (bands.up_line - bands.down_line) / mid_line

    # A zero base or a band pair that is not a finite width has no defined
    # percent; identical bands over a nonzero base are exactly zero.
    bbw[(mid_line == 0) | ~np.isfinite(bbw)] = np.nan
    assert bbw.dtype == np.float64

    data = {
        'indicators': indicators,
        'parameters': {'period': period, 'deviation': deviation, 'ma_type': ma_type, 'value': value,
                       'highest_expansion_length': highest_expansion_length,
                       'lowest_contraction_length': lowest_contraction_length},
        'name': 'BBW',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': bands.time,
        'bbw': bbw,
        'allowed_nan': True
    }

    # A zero length switches off its row: no array, no metadata series, no layer.
    # Both arrays stay present when positive, even when every value is NaN.
    if highest_expansion_length > 0:
        data['highest_expansion'] = _rolling_extreme(bbw, highest_expansion_length, True)
    if lowest_contraction_length > 0:
        data['lowest_contraction'] = _rolling_extreme(bbw, lowest_contraction_length, False)

    return IndicatorData(data, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
