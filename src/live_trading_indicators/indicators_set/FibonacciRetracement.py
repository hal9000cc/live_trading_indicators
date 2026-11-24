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
bar. ATR(10) follows Pine ta.atr(10) over the actual observations: the true range uses the
previous close and high - low whenever that close is missing (so calendar padding in front of a
source that starts inside a day neither poisons the first real range nor shifts the Wilder
seed), the seed is the mean of the first ten real ranges and the recurrence counts real
observations only. Until the seed exists the threshold is NaN and an opposite pivot does not
pass the minimum move; a shorter history is never an error, every level just stays NaN. The
calculation runs once over the available history and uses prior history before the requested
sub-range is selected: the loaded day grid online, the whole table offline.

With reverse=False a level r is B + r * (A - B); with reverse=True it is A + r * (B - A)."""

from types import SimpleNamespace

import numpy as np
from numba import njit

from ..constants import PRICE_TYPE
from ..drawing_metadata import DrawingDeclaration, PRICE_OUTPUT
from ..exceptions import *
from ..indicator_data import IndicatorData
from ..zigzag import confirm_last_two_pivots
from . import IndicatorsMode
from .ZigZag import check_pivot_legs

# Validate deviation, pivot_legs and reverse before the shared cache can build a key from them:
# bool, non-finite, negative, unhashable or unsupported types must never reach the key, and equal
# values of different numeric types must hit one entry. Preserve the accepted deviation in the
# key and metadata; narrow it to float64 only for the formula. A huge pivot_legs stays outside
# the Numba window arithmetic and any unsafe repr in diagnostics.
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

    # The sign must come from the source value: a negative longdouble can round to -0.0 as a
    # Python float, and comparing an unrepresentable huge integer against 0 never converts it.
    try:
        negative = bool(deviation < 0)
    except TypeError:
        raise LTIExceptionBadParameterValue('deviation must be a real number') from None

    if negative:
        raise LTIExceptionBadParameterValue('deviation must be a finite non-negative number')

    # A multiplier beyond the float64 range has no usable fraction; answer with the same
    # parameter error instead of letting the conversion raise OverflowError. Never format the
    # value itself into the message: a giant integer can be undisplayable.
    try:
        value = float(deviation)
    except (OverflowError, ValueError):
        raise LTIExceptionBadParameterValue('deviation must be a finite non-negative number') from None

    if not np.isfinite(value) or value < 0.0:
        raise LTIExceptionBadParameterValue('deviation must be a finite non-negative number')

    return deviation


def _check_reverse(reverse):

    if isinstance(reverse, (bool, np.bool_)):
        return bool(reverse)

    raise LTIExceptionBadParameterValue('reverse must be a boolean')


@njit(cache=True)
def wilder_atr(tr, period, alpha, alpha_n):

    # Pine ta.atr warmup over consecutive true-range observations: seed = mean of the first
    # `period` values, then the rma recursion in the same operation order as the shared ema
    # helper, so a tape without gaps keeps bit-identical values. Below one full seed nothing is
    # defined; this never raises, the caller simply keeps every threshold NaN.
    atr = np.full(len(tr), np.nan, dtype=np.float64)
    if len(tr) >= period:
        value = tr[:period].sum() / period
        atr[period - 1] = value
        for i in range(period, len(tr)):
            value = tr[i] * alpha + value * alpha_n
            atr[i] = value
    return atr


def _threshold(deviation, high, low, close):

    # Per-bar fraction deviation * ATR(10) / close following Pine ta.atr(10): the true range
    # takes the previous close, and high - low whenever that close is missing. The seed and the
    # Wilder recurrence run over the actual observations only, so leading or interior calendar
    # padding (a source starting inside a day) cannot shift the warmup or turn the first real
    # range into NaN. Padding bars keep a NaN threshold, exactly like Pine ta.atr on na input.
    n_bars = len(high)
    threshold = np.full(n_bars, np.nan, dtype=PRICE_TYPE)
    if n_bars == 0:
        return threshold

    known = np.isfinite(high) & np.isfinite(low) & np.isfinite(close)
    if int(known.sum()) < ATR_LENGTH:
        return threshold

    previous_close = np.empty(n_bars, dtype=PRICE_TYPE)
    previous_close[0] = np.nan
    previous_close[1:] = close[:-1]
    range_current = high - low
    range_prev = np.maximum(np.abs(previous_close - high), np.abs(previous_close - low))
    tr = np.where(np.isfinite(previous_close), np.maximum(range_current, range_prev),
                  range_current)[known]

    alpha = 1.0 / ATR_LENGTH
    atr = wilder_atr(tr, ATR_LENGTH, alpha, 1.0 - alpha)
    with np.errstate(invalid='ignore', divide='ignore'):
        threshold[known] = deviation * atr / close[known]
    threshold[~np.isfinite(threshold)] = np.nan
    return threshold


class _DeviationKey:
    """Keep the calculation value outside numeric equality and hashing of the cache key."""

    __slots__ = ('value', 'identity')

    def __init__(self, value, identity):
        self.value = value
        self.identity = identity

    def __hash__(self):
        return hash(self.identity)

    def __eq__(self, other):
        if not isinstance(other, _DeviationKey):
            return NotImplemented
        return self.identity == other.identity


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, deviation=3.0, pivot_legs=10,
                      reverse=False):

    deviation = _check_deviation(deviation)
    reverse = _check_reverse(reverse)
    pivot_legs, _ = check_pivot_legs(pivot_legs)

    # NumPy's mixed scalar equality may round a large Python int. Compare exact numeric
    # identities first, while preserving the accepted object in the public parameters.
    if isinstance(deviation, (int, np.integer)):
        deviation_identity = (int(deviation), 1)
    else:
        deviation_identity = tuple(int(part) for part in deviation.as_integer_ratio())

    return indicators.get_indicator_out_cached(
        'FibonacciRetracement', _cached_calculation, symbol, timeframe,
        {'_deviation_identity': deviation_identity,
         'deviation': _DeviationKey(deviation, deviation_identity),
         'pivot_legs': pivot_legs, 'reverse': reverse}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, deviation=3.0, pivot_legs=10, reverse=False,
               _deviation_identity=None):

    if isinstance(deviation, _DeviationKey):
        deviation = deviation.value

    pivot_legs, k = check_pivot_legs(pivot_legs)

    if indicators.indicators_mode == IndicatorsMode.offline:
        # The accepted core floors a full_data request to whole days, which a table that starts
        # inside a day cannot answer. The table itself is the available history here, and the
        # shared cached getter trims the result back onto the requested sub-range afterwards.
        ohlcv = indicators.OHLCV.data(symbol, timeframe, indicators.time_begin, indicators.time_end)
    else:
        ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    high, low, close = ohlcv.high, ohlcv.low, ohlcv.close

    n_bars = len(ohlcv)
    a_price = np.full(n_bars, np.nan, dtype=PRICE_TYPE)
    b_price = np.full(n_bars, np.nan, dtype=PRICE_TYPE)

    # A confirmed corner needs 2*k + 1 bars; keep histories that cannot hold a candidate and k
    # out of the Numba window arithmetic. The threshold itself needs the real observations and
    # stays NaN below them, so short or padded histories answer with NaN rows instead of an
    # error, exactly as ZigZag leaves candidates inside their warmup.
    if k <= (n_bars - 1) // 2:
        thresholds = _threshold(float(deviation), high, low, close)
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
