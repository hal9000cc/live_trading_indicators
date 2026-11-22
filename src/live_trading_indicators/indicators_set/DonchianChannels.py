"""DonchianChannels(period=20, offset=1)
Donchian channel: rolling maximum of high and rolling minimum of low over `period`
bars including the current bar, plus their half-sum. The three float64 rows stay on
the original OHLCV time axis, and the axis itself is never shifted. Signed `offset`
moves rows across bars of the full history: out[i] = base[i - offset], so offset=1
shows the previous bar's channel, offset=0 the current bar's, and a negative offset
brings later bars into earlier rows; |offset| no smaller than the whole history
yields only NaN. The unshifted channel starts NaN for the first period-1 bars. On a
NaN input bar each border follows Pine ta.highest/ta.lowest and holds its previous
value; mid_line is defined only where both borders are."""
from types import SimpleNamespace

import numpy as np
from numba import njit

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, PRICE_OUTPUT
from ..exceptions import *

# Validate every public request before the shared cache can build a key from it:
# bool, float, unhashable and unsupported types must never reach the key, and equal
# values of different integer types must hit one entry. Normalized Python ints keep
# huge signed offsets exact in the key and in the result metadata.
no_cached = True

DRAWING = DrawingDeclaration({
    'up_line': PRICE_OUTPUT,
    'down_line': PRICE_OUTPUT,
    'mid_line': PRICE_OUTPUT,
}, (
    {'kind': 'line', 'field': 'up_line', 'panel': 'price'},
    {'kind': 'line', 'field': 'down_line', 'panel': 'price'},
    {'kind': 'line', 'field': 'mid_line', 'panel': 'price'},
    {'kind': 'cloud', 'a': 'up_line', 'b': 'down_line', 'panel': 'price'},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def _pine_extreme(values, length, find_max):
    # Pine ta.highest/ta.lowest over the last `length` finite observations: the
    # first length-1 bars are NaN, a NaN bar holds the previous result, and a
    # finite bar sees the extreme of the window even when other rows are NaN.
    n = len(values)
    out = np.empty(n, dtype=np.float64)
    deque_val = np.empty(n, dtype=np.float64)
    deque_pos = np.empty(n, dtype=np.int64)

    head = 0
    tail = 0
    seen = 0
    last = np.nan
    for t in range(n):
        value = values[t]
        if value == value:
            oldest = seen - length + 1
            while tail > head and deque_pos[head] < oldest:
                head += 1
            while tail > head and (deque_val[tail - 1] <= value if find_max else deque_val[tail - 1] >= value):
                tail -= 1
            deque_val[tail] = value
            deque_pos[tail] = seen
            tail += 1
            seen += 1
            last = deque_val[head]
        out[t] = np.nan if t < length - 1 else last

    return out


def pine_highest(values, length):
    """Pine ta.highest of finite observations; see DonchianChannels for the rule."""
    length = _check_int(length, 'length', True)
    return _pine_extreme(np.asarray(values, dtype=np.float64), length, True)


def pine_lowest(values, length):
    """Pine ta.lowest of finite observations; see DonchianChannels for the rule."""
    length = _check_int(length, 'length', True)
    return _pine_extreme(np.asarray(values, dtype=np.float64), length, False)


def _shifted(base, offset):
    # out[i] = base[i - offset] on the full axis without wrapping values across the
    # ends. Plain Python comparisons keep a huge integer offset out of NumPy slicing,
    # where only |offset| < len(base) can reach a slice bound; otherwise all NaN.
    n = len(base)
    result = np.full(n, np.nan, dtype=np.float64)
    if 0 <= offset < n:
        result[offset:] = base[:n - offset]
    elif offset < 0:
        back = -offset
        if back < n:
            result[:n - back] = base[back:]
    return result


def _check_int(value, name, positive):
    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or positive and value < 1:
        raise LTIExceptionBadParameterValue(f'{name} must be {"a positive " if positive else "an "}integer')
    return value


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=20, offset=1):

    period = _check_int(period, 'period', True)
    offset = _check_int(offset, 'offset', False)

    return indicators.get_indicator_out_cached(
        'DonchianChannels', _cached_calculation, symbol, timeframe,
        {'period': period, 'offset': offset}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=20, offset=1):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    n_bars = len(ohlcv)

    # A period longer than the whole history leaves every bar inside the warmup, and
    # a huge Python integer period must never reach Numba's int64 argument. The two
    # borders run independently so a NaN in one input cannot move the other line.
    if period <= n_bars:
        up_base = pine_highest(ohlcv.high, period)
        down_base = pine_lowest(ohlcv.low, period)
    else:
        up_base = np.full(n_bars, np.nan, dtype=np.float64)
        down_base = np.full(n_bars, np.nan, dtype=np.float64)

    mid_base = (up_base + down_base) / 2

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'offset': offset},
        'name': 'DonchianChannels',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'up_line': _shifted(up_base, offset),
        'down_line': _shifted(down_base, offset),
        'mid_line': _shifted(mid_base, offset),
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
