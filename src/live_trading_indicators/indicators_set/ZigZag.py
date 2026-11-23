"""ZigZag(delta=0.02, depth=1, type='high_low', end_points=False, pivot_legs=None)
Zig-zag indicator (pivots).
Return pivots prices and pivots types.
Parameters:
    delta - fraction of the price change at which the corner is formed (float)
    depth - minimum distance pivots H-H and L-L
    type - price values used for corners (can be 'high_low', 'close', 'open', 'high', 'low')
    end_points - if True, incomplete pivots will be formed at the end
    pivot_legs - if set, return only confirmed pivots: a corner needs max(2, pivot_legs // 2) bars
        on each side and is accepted in the TradingView/ZigZag order (first pivot is kept, an
        opposite corner on a move of at least delta from the last price, a stronger corner of
        the same kind moves the last pivot). depth and end_points do not take part in this
        calculation. Besides pivots and pivot_types, the result carries the price rows
        pivot_highs and pivot_lows aligned with the OHLCV axis, NaN where a point is absent"""

import datetime as dt

import numpy as np
from numba import njit
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output, PRICE_OUTPUT
from ..exceptions import *
from ..constants import PRICE_TYPE

no_cached = True

DRAWING = DrawingDeclaration({
    'pivots': PRICE_OUTPUT,
    'pivot_types': Output(bounds=(-1, 1)),
}, (
    {'kind': 'line', 'field': 'pivots', 'connect_gaps': True},
))
OUTPUT_SERIES = DRAWING.output_series()

DRAWING_PIVOT_LEGS = DrawingDeclaration({
    'pivots': PRICE_OUTPUT,
    'pivot_types': Output(bounds=(-1, 1)),
    'pivot_highs': PRICE_OUTPUT,
    'pivot_lows': PRICE_OUTPUT,
}, (
    {'kind': 'line', 'id': 'zigzag', 'high': 'pivot_highs', 'low': 'pivot_lows'},
))
OUTPUT_SERIES_PIVOT_LEGS = DRAWING_PIVOT_LEGS.output_series()


@njit(cache=True)
def find_up_corner(i_point, high, low, delta, depth):

    n_bars = len(high)
    i_up_corner = i_point
    up_corner = high[i_point]
    i = i_point + 1
    while i < n_bars:
        if high[i] > up_corner:
            while True:
                i_up_corner = i + high[i: min(i + depth, n_bars)].argmax()
                up_corner = high[i_up_corner]
                if i_up_corner == i: break
                i = i_up_corner
        elif (up_corner - low[i]) / up_corner >= delta:
            return i_up_corner, i
        i += 1

    return i_up_corner, len(high)


@njit(cache=True)
def find_down_corner(i_point, high, low, delta, depth):

    n_bars = len(high)
    i_down_corner = i_point
    down_corner = low[i_point]
    i = i_point + 1
    while i < n_bars:
        if low[i] < down_corner:
            while True:
                i_down_corner = i + low[i: min(i + depth, n_bars)].argmin()
                down_corner = low[i_down_corner]
                if i_down_corner == i: break
                i = i_down_corner
        elif (high[i] - down_corner) / down_corner >= delta:
            return i_down_corner, i
        i += 1

    return i_down_corner, len(high)


@njit(cache=True)
def calc_pivots(direction, high, low, delta, pivots, pivot_types, depth, checking):

    n_bars = len(high)

    i_point = 0
    while i_point < n_bars:

        if direction > 0:

            i_up_corner, i_point = find_up_corner(i_point, high, low, delta, depth)
            if i_point >= n_bars: break

            if checking and pivot_types[i_up_corner] == 1:
                return i_up_corner

            pivot_types[i_up_corner] = 1
            up_corner = high[i_up_corner]
            pivots[i_up_corner] = up_corner
            direction = -1

        else:

            i_down_corner, i_point = find_down_corner(i_point, high, low, delta, depth)
            if i_point >= n_bars: break

            if checking and pivot_types[i_down_corner] == -1:
                return i_down_corner

            pivot_types[i_down_corner] = -1
            down_corner = low[i_down_corner]
            pivots[i_down_corner] = down_corner
            direction = 1


#@njit(cache=True)
def add_last_point(pivot_types, pivots, high, low, close, delta, depth):

    n_bars = len(high)

    i_last_point = 0
    for i in range(1, n_bars + 1):
        if pivot_types[n_bars - i] != 0:
            i_last_point = n_bars - i
            break

    last_pivot_type = pivot_types[i_last_point]
    if last_pivot_type == 0:
        return

    if i_last_point + depth >= n_bars:
        return

    if last_pivot_type > 0:

        v_max = high[i_last_point]
        i_min = i_last_point + depth + np.argmin(low[i_last_point + depth:])
        v_min = low[i_min]

        pivot_types[i_min] = -1
        pivots[i_min] = v_min

        if (v_max - v_min) / v_max < delta:
            return

        if i_min + depth >= n_bars:
            return

        i_current_max = i_min + depth + np.argmax(high[i_min + depth:])
        pivot_types[i_current_max] = 1
        pivots[i_current_max] = high[i_current_max]

    else:

        v_min = low[i_last_point]
        i_max = i_last_point + depth + np.argmax(high[i_last_point + depth:])
        v_max = high[i_max]

        pivot_types[i_max] = 1
        pivots[i_max] = v_max

        if (v_max - v_min) / v_min < delta:
            return

        if i_max + depth >= n_bars:
            return

        i_current_min = i_max + depth + np.argmin(low[i_max + depth:])
        pivot_types[i_current_min] = -1
        pivots[i_current_min] = low[i_current_min]


def check_pivot_legs(pivot_legs):

    try:
        hash(pivot_legs)
    except TypeError:
        raise LTIExceptionBadParameterValue('pivot_legs must be a hashable integer') from None

    # numpy timedelta64 answers isinstance() with np.integer, so it must be refused explicitly.
    forbidden = (bool, np.bool_, np.timedelta64, dt.timedelta, dt.date, dt.time)

    if isinstance(pivot_legs, forbidden) or not isinstance(pivot_legs, (int, np.integer)):
        raise LTIExceptionBadParameterValue('pivot_legs must be an integer')
    value = int(pivot_legs)

    if value < 2:
        raise LTIExceptionBadParameterValue('pivot_legs must be at least 2')

    return value, max(2, value // 2)


@njit(cache=True)
def _pivot_legs_corner(series, j, k, want_high):

    # NaN in the candidate or in either window rejects the corner.
    price = series[j]
    for i in range(j - k, j):
        if want_high:
            if not (price > series[i]):
                return False
        elif not (price < series[i]):
            return False

    for i in range(j + 1, j + k + 1):
        if want_high:
            if not (price >= series[i]):
                return False
        elif not (price <= series[i]):
            return False

    return True


@njit(cache=True)
def _pivot_legs_enough_move(price, base, want_type, delta):

    # Reference move of TradingView/ZigZag for a nonzero base: (price - base) / abs(base).
    if base != 0.0:
        change = (price - base) / abs(base)
    elif price != base:
        change = np.inf if price > base else -np.inf
    else:
        change = 0.0

    return change >= delta if want_type > 0 else change <= -delta


@njit(cache=True)
def _pivot_legs_take(price, has_point, last_type, last_price, want_type, delta):

    if not has_point:
        return True

    if last_type == want_type:
        return price > last_price if want_type > 0 else price < last_price

    return _pivot_legs_enough_move(price, last_price, want_type, delta)


@njit(cache=True)
def calc_pivot_legs(high, low, k, delta, pivot_highs, pivot_lows):

    # A corner at bar j is confirmed only when bar j + k has closed, while the point belongs to
    # bar j. On every bar the high corner is handled before the low one, so one wide candle can
    # keep both prices. A stronger corner of the same kind moves the last pivot out of its row.
    n_bars = len(high)
    has_point = False
    last_i = -1
    last_type = 0
    last_price = 0.0

    for t in range(2 * k, n_bars):
        j = t - k

        if _pivot_legs_corner(high, j, k, True):
            price = high[j]
            if _pivot_legs_take(price, has_point, last_type, last_price, 1, delta):
                if has_point and last_type == 1:
                    pivot_highs[last_i] = np.nan
                pivot_highs[j] = price
                has_point = True
                last_i = j
                last_type = 1
                last_price = price

        if _pivot_legs_corner(low, j, k, False):
            price = low[j]
            if _pivot_legs_take(price, has_point, last_type, last_price, -1, delta):
                if has_point and last_type == -1:
                    pivot_lows[last_i] = np.nan
                pivot_lows[j] = price
                has_point = True
                last_i = j
                last_type = -1
                last_price = price


def get_indicator_out_pivot_legs(indicators, symbol, timeframe, time_begin, time_end, delta, depth, type,
                                 end_points, pivot_legs):

    pivot_legs, k = check_pivot_legs(pivot_legs)

    ohlcv = indicators.OHLCV.data(symbol, timeframe, time_begin, time_end)

    if type == 'high_low':
        high, low = ohlcv.high, ohlcv.low
    elif type in {'open', 'high', 'low', 'close'}:
        high = low = ohlcv.data[type]
    else:
        raise LTIExceptionBadParameterValue(f'type = {type}')

    n_bars = len(ohlcv)
    pivot_highs = np.full(n_bars, np.nan, dtype=PRICE_TYPE)
    pivot_lows = np.full(n_bars, np.nan, dtype=PRICE_TYPE)

    # A confirmed corner needs 2*k+1 bars. Keep unbounded Python periods out of Numba
    # until the loaded history can contain a candidate and k fits its index arithmetic.
    if k <= (n_bars - 1) // 2:
        calc_pivot_legs(high, low, k, delta, pivot_highs, pivot_lows)

    # Compatible rows: both points on a bar mean low/-1, a single point keeps its price and sign.
    has_high = np.isfinite(pivot_highs)
    has_low = np.isfinite(pivot_lows)
    pivots = np.where(has_low, pivot_lows, np.where(has_high, pivot_highs, np.nan))
    pivot_types = np.where(has_low, -1, np.where(has_high, 1, 0)).astype(np.int8)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'delta': delta, 'depth': depth, 'end_points': end_points, 'pivot_legs': pivot_legs},
        'name': 'ZigZag',
        'output_series': OUTPUT_SERIES_PIVOT_LEGS,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'pivots': pivots,
        'pivot_types': pivot_types,
        'pivot_highs': pivot_highs,
        'pivot_lows': pivot_lows,
        'allowed_nan': True
    }, drawing=DRAWING_PIVOT_LEGS)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, delta=0.02, depth=1, type='high_low',
                      end_points=False, pivot_legs=None):

    if pivot_legs is not None:
        return get_indicator_out_pivot_legs(indicators, symbol, timeframe, time_begin, time_end, delta, depth, type,
                                            end_points, pivot_legs)

    ohlcv = indicators.OHLCV.data(symbol, timeframe, time_begin, time_end)
    close = ohlcv.data['close']

    if type == 'high_low':
        high, low = ohlcv.high, ohlcv.low
    elif type in {'open', 'high', 'low', 'close'}:
        high, low = ohlcv.data[type]
    else:
        raise LTIExceptionBadParameterValue(f'type = {type}')

    n_bars = len(ohlcv)
    pivots = np.ndarray(n_bars, dtype=PRICE_TYPE)
    pivot_types = np.zeros(n_bars, dtype=np.int8)
    pivots[:] = np.nan

    calc_pivots(-1, high, low, delta, pivots, pivot_types, depth, False)
    i_valid = calc_pivots(1, high, low, delta, pivots, pivot_types, depth, True)

    if not end_points and i_valid is not None:
        if pivot_types[i_valid] > 0:
            prev_min = low[: i_valid].min()
            if (pivots[i_valid] - prev_min) / prev_min < delta:
                i_valid += 1
        else:
            prev_max = high[: i_valid].max()
            if (prev_max - pivots[i_valid]) / prev_max < delta:
                i_valid += 1

        pivots[: i_valid] = np.nan
        pivot_types[: i_valid] = 0

    if end_points:
        add_last_point(pivot_types, pivots, high, low, close, delta, depth)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'delta': delta, 'depth': depth, 'end_points': end_points},
        'name': 'ZigZag',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'pivots': pivots,
        'pivot_types': pivot_types,
        'allowed_nan': True
    }, drawing=DRAWING)


