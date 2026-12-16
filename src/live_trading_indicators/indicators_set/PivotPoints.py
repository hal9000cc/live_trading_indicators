"""PivotPoints(pivot_timeframe='1d')
Traditional pivot points: the classic pivot with five resistance and five support levels.
Every period is calculated once from the high, low and last close of the immediately
previous closed pivot candle, and its eleven float64 values are repeated across the bars of
the original OHLCV time axis; rows of the first loaded period and rows whose previous candle
is missing or unknown stay NaN, and an older candle is never substituted. The pivot
timeframe must nest the result timeframe on the UTC grids themselves, not only on one short
sample: every bar of the result timeframe has to lie whole inside one pivot period, equal
timeframes included, so 5m/15m, 5m/1h, 5m/5m, 1d/1M and 1M/3M are accepted while 10m/15m,
1w/1M and 1h/5m are rejected. Real Timeframe boundaries are used, including the Monday week
anchor and calendar months and years. Offline pools with a single original series build the
pivot candle by aggregating its nested bars (max high, min low, last close) and exclude a
partial period at the left edge of the loaded history; other sources read the regular OHLCV
candles of the pivot period. A new price inside the current period changes no current row
and joins the next period only. p, r1...r5 and s1...s5 draw as price lines on the price
panel."""
from types import SimpleNamespace

import numpy as np

from ..constants import TIME_TYPE, TIME_UNITS_IN_ONE_DAY
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, PRICE_OUTPUT
from ..exceptions import *
from ..timeframe import Timeframe
from . import IndicatorsMode

# Validate the timeframe pair before the shared cache can build a key from it: unhashable,
# bool, float or unknown values must never reach the key, and '1d' must hit the same entry
# as Timeframe.t1d. Only the normalized Timeframe enum is passed to the cached calculation.
no_cached = True

LEVEL_FIELDS = ('p', 'r1', 'r2', 'r3', 'r4', 'r5', 's1', 's2', 's3', 's4', 's5')

DRAWING = DrawingDeclaration(
    {field: PRICE_OUTPUT for field in LEVEL_FIELDS},
    tuple({'kind': 'line', 'field': field, 'panel': 'price'} for field in LEVEL_FIELDS)
)
OUTPUT_SERIES = DRAWING.output_series()

# Calendar timeframes ordered from the shortest period to the longest one.
CALENDAR_NESTING_ORDER = {Timeframe.t1M: 0, Timeframe.t3M: 1, Timeframe.t1Y: 2}


def _require_nested(timeframe, pivot_timeframe):
    # The pair must hold for the UTC grids, never for one lucky short sample. Regular grids
    # share the epoch anchor (weeks the Monday one), so divisibility nests every bar whole.
    # Calendar periods start at a UTC midnight and last whole days: any intraday grid nests
    # in them, while the 7-day week crosses month borders.
    nested = False
    if pivot_timeframe.is_calendar:
        if timeframe.is_calendar:
            nested = CALENDAR_NESTING_ORDER[timeframe] <= CALENDAR_NESTING_ORDER[pivot_timeframe]
        else:
            nested = timeframe.value <= TIME_UNITS_IN_ONE_DAY
    elif not timeframe.is_calendar:
        nested = pivot_timeframe.value % timeframe.value == 0

    if not nested:
        raise LTIExceptionBadParameterValue(
            f'timeframe {timeframe!s} bars are not nested in {pivot_timeframe!s} periods')


def _period_starts(pivot_timeframe, time):
    # The same UTC grid as Timeframe.begin_of_tf, mapped over the whole axis at once.
    if pivot_timeframe == Timeframe.t1M:
        return time.astype('datetime64[M]').astype(TIME_TYPE)

    if pivot_timeframe == Timeframe.t3M:
        months = time.astype('datetime64[M]').astype(np.int64)
        return (months - months % 3).astype('datetime64[M]').astype(TIME_TYPE)

    if pivot_timeframe == Timeframe.t1Y:
        return time.astype('datetime64[Y]').astype(TIME_TYPE)

    offset = 3 * TIME_UNITS_IN_ONE_DAY if pivot_timeframe == Timeframe.t1w else 0
    ms = time.astype(np.int64)
    return ((ms + offset) // pivot_timeframe.value * pivot_timeframe.value - offset).astype(TIME_TYPE)


def _previous_starts(pivot_timeframe, starts):
    # The key of the period closed right before each start; months and years move on the
    # calendar itself, so every month length and the leap day stay exact.
    if not pivot_timeframe.is_calendar:
        return starts - pivot_timeframe.timedelta64()

    if pivot_timeframe == Timeframe.t1Y:
        return (starts.astype('datetime64[Y]') - np.timedelta64(1, 'Y')).astype(TIME_TYPE)

    months = starts.astype('datetime64[M]')
    if pivot_timeframe == Timeframe.t1M:
        return (months - np.timedelta64(1, 'M')).astype(TIME_TYPE)
    return (months - np.timedelta64(3, 'M')).astype(TIME_TYPE)


def _pivot_candles(indicators, symbol, ohlcv, pivot_timeframe):
    # An offline pool holds a single original series, so its pivot candles are aggregated
    # from the nested bars; any other source reads the regular OHLCV of the pivot period.
    if indicators.indicators_mode != IndicatorsMode.offline:
        try:
            candles = indicators.OHLCV.full_data(symbol, pivot_timeframe)
        except LTIExceptionTooLittleData:
            # The output axis is already available. Without a completed pivot candle,
            # no row has a known previous period; preserve that axis with NaN levels.
            return (np.empty(0, dtype=TIME_TYPE), *(np.empty(0, dtype=np.float64)
                                                  for _ in range(3)))
        return _period_starts(pivot_timeframe, candles.time), candles.high, candles.low, candles.close

    starts = _period_starts(pivot_timeframe, ohlcv.time)
    group = np.r_[0, np.flatnonzero(starts[1:] != starts[:-1]) + 1]
    keys = starts[group]
    high = np.maximum.reduceat(ohlcv.high, group)
    low = np.minimum.reduceat(ohlcv.low, group)
    close = ohlcv.close[np.r_[group[1:], len(ohlcv.time)] - 1]

    # A period opened before the loaded history cannot be proven complete: its partial
    # candle is excluded, so the rows of the next period honestly stay NaN.
    if len(keys) and ohlcv.time[0] != keys[0]:
        keys, high, low, close = keys[1:], high[1:], low[1:], close[1:]

    return keys, high, low, close


def _traditional_levels(high, low, close):
    # One calculation per pivot period. Each expression keeps the contract's left-to-right
    # order, so a row matches the scalar oracle bit for bit.
    p = (high + low + close) / 3.0
    r = [2.0 * p - low, p + high - low]
    s = [2.0 * p - high, p - high + low]
    for j in (3, 4, 5):
        r.append((j - 1) * p + high - (j - 1) * low)
        s.append((j - 1) * p - (j - 1) * high + low)
    return [p] + r + s


def _row_levels(time, keys, high, low, close, pivot_timeframe):
    # Row i takes only the candle keyed exactly at the period before its own one. A missing
    # key, a gap or a non-finite candle yields NaN; the searchsorted hit test never slides
    # back to an older candle, and the current period can never meet its own key.
    starts = _period_starts(pivot_timeframe, time)
    levels = [np.full(len(starts), np.nan, dtype=np.float64) for _ in LEVEL_FIELDS]
    if len(keys) == 0 or len(starts) == 0:
        return levels

    known = np.isfinite(high) & np.isfinite(low) & np.isfinite(close)
    if not known.any():
        return levels
    keys, high, low, close = keys[known], high[known], low[known], close[known]

    want = _previous_starts(pivot_timeframe, starts)
    pos = np.searchsorted(keys, want)
    inside = pos < len(keys)
    found = np.zeros(len(want), dtype=bool)
    found[inside] = keys[pos[inside]] == want[inside]

    for row, level in zip(levels, _traditional_levels(high, low, close)):
        row[found] = level[pos[found]]

    return levels


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, pivot_timeframe='1d'):
    if not isinstance(pivot_timeframe, (str, Timeframe)):
        raise LTIExceptionBadParameterValue('pivot_timeframe must be a string or Timeframe')
    try:
        hash(pivot_timeframe)
    except TypeError:
        raise LTIExceptionBadParameterValue('pivot_timeframe must be hashable') from None
    timeframe = Timeframe.cast(timeframe)
    pivot_timeframe = Timeframe.cast(pivot_timeframe)
    _require_nested(timeframe, pivot_timeframe)

    return indicators.get_indicator_out_cached(
        'PivotPoints', _cached_calculation, symbol, timeframe,
        {'pivot_timeframe': pivot_timeframe}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, pivot_timeframe=Timeframe.t1d):
    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    keys, high, low, close = _pivot_candles(indicators, symbol, ohlcv, pivot_timeframe)
    levels = _row_levels(ohlcv.time, keys,
                         np.asarray(high, dtype=np.float64), np.asarray(low, dtype=np.float64),
                         np.asarray(close, dtype=np.float64), pivot_timeframe)

    data = {
        'indicators': indicators,
        'parameters': {'pivot_timeframe': pivot_timeframe},
        'name': 'PivotPoints',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'allowed_nan': True
    }
    data.update(zip(LEVEL_FIELDS, levels))

    return IndicatorData(data, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
