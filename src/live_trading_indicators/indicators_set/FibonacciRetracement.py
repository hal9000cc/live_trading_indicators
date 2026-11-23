"""FibonacciRetracement(deviation=3.0, pivot_legs=10, reverse=False)
Auto Fib Retracement levels drawn from the last two pivots confirmed by the shared TASK-051
ZigZag core. `deviation` is a finite non-negative ATR multiplier (0 allowed); `pivot_legs`
follows the TASK-051 contract and sets the confirmation window k = max(2, pivot_legs // 2);
`reverse` is a logical parameter. The eleven TradingView default levels are separate float64
rows on the OHLCV axis: level_0, level_0_236, level_0_382, level_0_5, level_0_618, level_0_786,
level_1, level_1_618, level_2_618, level_3_618, level_4_236.

Pivots A (earlier) and B (more recent) are the last two accepted points known on the close of
each bar, including a moved B and a double point (high then low) on one candle. Before two
points exist every level is NaN; between events the current levels are kept, and rows already
issued are never recomputed from future data. Fibonacci replaces the constant ZigZag delta with
a per-bar threshold in fractions, deviation * ATR(10)[t] / close[t], where t is the confirmation
bar. ATR(10) follows Pine ta.atr(10): true range uses the previous close (high - low for the
first bar) with Wilder smoothing seeded by the mean. While the threshold is undefined (ATR still
warming up) an opposite pivot does not pass the minimum move. The calculation runs once over the
available history and uses prior history before the requested sub-range is selected.

With reverse=False a level r is B + r * (A - B); with reverse=True it is A + r * (B - A)."""

from types import SimpleNamespace

import numpy as np

from ..constants import PRICE_TYPE
from ..drawing_metadata import DrawingDeclaration, PRICE_OUTPUT
from ..exceptions import *
from ..indicator_data import IndicatorData
from ..move_average import ma_calculate, MA_Type
from ..zigzag import confirm_last_two_pivots
from .ATR import calc_true_range
from .ZigZag import check_pivot_legs

# Validate deviation, pivot_legs and reverse before the shared cache can build a key from them:
# bool, non-finite, negative, unhashable or unsupported types must never reach the key, and equal
# values of different numeric types must hit one entry. Normalized Python scalars keep a huge
# pivot_legs out of the Numba window arithmetic and out of any unsafe repr in diagnostics.
no_cached = True

ATR_LENGTH = 10

# The first delivery uses the TradingView default levels, in this fixed order.
LEVEL_RATIOS = (0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0, 1.618, 2.618, 3.618, 4.236)
LEVEL_FIELDS = ('level_0', 'level_0_236', 'level_0_382', 'level_0_5', 'level_0_618', 'level_0_786',
                'level_1', 'level_1_618', 'level_2_618', 'level_3_618', 'level_4_236')

DRAWING = DrawingDeclaration(
    {field: PRICE_OUTPUT for field in LEVEL_FIELDS},
    tuple({'kind': 'line', 'field': field, 'panel': 'price'} for field in LEVEL_FIELDS)
)
OUTPUT_SERIES = DRAWING.output_series()


def _check_deviation(deviation):

    try:
        hash(deviation)
    except TypeError:
        raise LTIExceptionBadParameterValue('deviation must be hashable') from None

    forbidden = (bool, np.bool_, np.timedelta64)
    if isinstance(deviation, forbidden) or not isinstance(deviation, (int, float, np.integer, np.floating)):
        raise LTIExceptionBadParameterValue('deviation must be a real number')

    value = float(deviation)
    if not np.isfinite(value) or value < 0.0:
        raise LTIExceptionBadParameterValue('deviation must be a finite non-negative number')

    return value


def _check_reverse(reverse):

    if isinstance(reverse, (bool, np.bool_)):
        return bool(reverse)

    raise LTIExceptionBadParameterValue('reverse must be a boolean')


def _threshold(deviation, high, low, close):

    # ATR(10) reuses the accepted Pine true range and Wilder smoothing, verified against the
    # Pine ta.atr(10) warmup. The threshold is a fraction, so the Pine percent is divided by 100.
    atr = ma_calculate(calc_true_range(high, low, close), ATR_LENGTH, MA_Type.mma)
    with np.errstate(invalid='ignore', divide='ignore'):
        threshold = deviation * atr / close
    threshold[~np.isfinite(threshold)] = np.nan
    return threshold


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, deviation=3.0, pivot_legs=10,
                      reverse=False):

    deviation = _check_deviation(deviation)
    reverse = _check_reverse(reverse)
    pivot_legs, _ = check_pivot_legs(pivot_legs)

    return indicators.get_indicator_out_cached(
        'FibonacciRetracement', _cached_calculation, symbol, timeframe,
        {'deviation': deviation, 'pivot_legs': pivot_legs, 'reverse': reverse}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, deviation=3.0, pivot_legs=10, reverse=False):

    pivot_legs, k = check_pivot_legs(pivot_legs)

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    high, low, close = ohlcv.high, ohlcv.low, ohlcv.close

    n_bars = len(ohlcv)
    a_price = np.full(n_bars, np.nan, dtype=PRICE_TYPE)
    b_price = np.full(n_bars, np.nan, dtype=PRICE_TYPE)

    # A confirmed corner needs 2*k + 1 bars and a defined threshold needs ATR_LENGTH bars. Keep
    # unbounded Python windows and short histories out of Numba and out of the ATR warmup: below
    # either bound no opposite pivot can ever pass, so every level stays NaN, exactly as ZigZag
    # leaves candidates inside their warmup instead of raising.
    if k <= (n_bars - 1) // 2 and n_bars >= ATR_LENGTH:
        thresholds = _threshold(deviation, high, low, close)
        confirm_last_two_pivots(high, low, k, thresholds, a_price, b_price)

    if reverse:
        leg = b_price - a_price
        origin = a_price
    else:
        leg = a_price - b_price
        origin = b_price

    levels = {field: origin + ratio * leg for field, ratio in zip(LEVEL_FIELDS, LEVEL_RATIOS)}

    data = {
        'indicators': indicators,
        'parameters': {'deviation': deviation, 'pivot_legs': pivot_legs, 'reverse': reverse},
        'name': 'FibonacciRetracement',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'allowed_nan': True,
    }
    data.update(levels)

    return IndicatorData(data, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
