"""OHLCV()
Quotes: open, high, low, close, volume."""
import numpy as np

from ..constants import PRICE_TYPE, VOLUME_TYPE, TIME_UNITS_IN_ONE_DAY
from ..indicator_data import OHLCV_data
from ..timeframe import Timeframe
from ..exceptions import LTIExceptionTooLittleData, _ohlcv_request
from . import IndicatorsMode


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, **kwargs):

    if not timeframe.is_calendar and timeframe.value <= TIME_UNITS_IN_ONE_DAY:
        return indicators.get_bar_data(symbol, timeframe, out_for_grow)

    if indicators.indicators_mode == IndicatorsMode.live:
        days = indicators.get_bar_data_live(symbol, Timeframe.t1d, timeframe)
        out = build_live_timeframe_from_days(days, timeframe)
        observe_aggregates(indicators, symbol, out, indicators.live_time_end(timeframe))
        return out

    ohlcv_days = indicators.OHLCV.full_data(symbol, Timeframe.t1d)
    if timeframe.is_calendar:
        out = build_calendar_timeframe_from_days(ohlcv_days, timeframe)
    else:
        out = build_large_timeframe_from_days(indicators, ohlcv_days, timeframe)
    observe_aggregates(indicators, symbol, out)
    return out


def observe_aggregates(indicators, symbol, out, cutoff=None):
    request = _ohlcv_request(indicators, symbol)
    if request is None or out.timeframe != request.timeframe or not request.aggregate_days:
        return

    # Only aggregates whose constituents were verified in this read can supply observed labels.
    days = np.unique(np.concatenate(request.aggregate_days).astype('datetime64[D]'))
    timeframe = out.timeframe
    starts = out.time[(out.time >= request.start) & (out.time <= request.end)]
    stops = np.array([timeframe.next_bar_time(start) for start in starts], dtype=out.time.dtype)
    starts_in_days = starts.astype('datetime64[D]')
    stops_in_days = stops.astype('datetime64[D]')
    if cutoff is not None:
        stops_in_days = np.minimum(stops_in_days, cutoff.astype('datetime64[D]') + np.timedelta64(1, 'D'))
    left = np.searchsorted(days, starts_in_days)
    right = np.searchsorted(days, stops_in_days)
    complete = (right > left) & (right - left == (stops_in_days - starts_in_days).astype(np.int64))
    request.observe(timeframe, starts[complete])


def calendar_time_starts(time_days, timeframe):

    if timeframe == Timeframe.t1M:
        return time_days.astype('datetime64[M]').astype(time_days.dtype)

    if timeframe == Timeframe.t3M:
        month_int = time_days.astype('datetime64[M]').astype(np.int64)
        quarter_month_int = month_int - month_int % 3
        return quarter_month_int.astype('datetime64[M]').astype(time_days.dtype)

    if timeframe == Timeframe.t1Y:
        return time_days.astype('datetime64[Y]').astype(time_days.dtype)

    raise NotImplementedError(timeframe)


def build_live_timeframe_from_days(days, timeframe):
    # A restored daily gap cannot supply evidence or prices for a live aggregate.
    present = ~np.isnan(days.close)
    time_days = days.time[present]
    if not len(time_days):
        return OHLCV_data({**days[:0].data, 'timeframe': timeframe})

    if timeframe.is_calendar:
        starts = calendar_time_starts(time_days, timeframe)
    else:
        origin = timeframe.begin_of_tf(time_days[0])
        offsets = (time_days - origin).astype(np.int64)
        starts = origin + offsets // timeframe.value * timeframe.value

    first = np.r_[0, np.flatnonzero(starts[1:] != starts[:-1]) + 1]
    last = np.r_[first[1:], len(time_days)] - 1

    return OHLCV_data({
        'symbol': days.symbol,
        'timeframe': timeframe,
        'source': days.source,
        'is_live': True,
        'time': starts[first],
        'open': days.open[present][first],
        'high': np.maximum.reduceat(days.high[present], first),
        'low': np.minimum.reduceat(days.low[present], first),
        'close': days.close[present][last],
        'volume': np.add.reduceat(days.volume[present], first)
    })


def build_calendar_timeframe_from_days(ohlcv_days, timeframe):

    time_days = ohlcv_days.time
    time_starts = calendar_time_starts(time_days, timeframe)
    time_unique, ix_start = np.unique(time_starts, return_index=True)

    time = []
    ix_first = []
    ix_last = []

    for i_group, time_start in enumerate(time_unique):
        i_first = ix_start[i_group]
        i_last = ix_start[i_group + 1] - 1 if i_group + 1 < len(ix_start) else len(time_days) - 1

        if time_days[i_first] != time_start:
            continue

        if timeframe.next_bar_time(time_start) > time_days[i_last] + TIME_UNITS_IN_ONE_DAY:
            continue

        time.append(time_start)
        ix_first.append(i_first)
        ix_last.append(i_last)

    if len(time) == 0:
        raise LTIExceptionTooLittleData(f' timeframe {timeframe}, date start {time_days[0]}, date end {ohlcv_days.time[-1]}')

    open = ohlcv_days.open[ix_first]
    close = ohlcv_days.close[ix_last]

    high = np.zeros(len(time), dtype=PRICE_TYPE)
    low = np.zeros(len(time), dtype=PRICE_TYPE)
    volume = np.zeros(len(time), dtype=VOLUME_TYPE)

    for i_bar, (i_first, i_last) in enumerate(zip(ix_first, ix_last)):
        data_slice = slice(i_first, i_last + 1)
        high[i_bar] = ohlcv_days.high[data_slice].max()
        low[i_bar] = ohlcv_days.low[data_slice].min()
        volume[i_bar] = ohlcv_days.volume[data_slice].sum()

    return OHLCV_data({
        'symbol': ohlcv_days.symbol,
        'timeframe': timeframe,
        'source': ohlcv_days.source,
        'time': np.array(time, dtype=time_days.dtype),
        'open': open,
        'high': high,
        'low': low,
        'close': close,
        'volume': volume
    })


def build_large_timeframe_from_days(indicators, ohlcv_days, timeframe):

    time_days = ohlcv_days.time
    time_begin = timeframe.begin_of_tf(time_days[0])
    if time_begin < time_days[0]: time_begin += timeframe.value

    for i_start, time in enumerate(time_days):
        if time >= time_begin:
            break
    else:
        raise LTIExceptionTooLittleData(f' timeframe {timeframe}, date start {time_days[0]}, date end {ohlcv_days.time[-1]}')

    time_end = timeframe.begin_of_tf(time_days[-1] + TIME_UNITS_IN_ONE_DAY) - TIME_UNITS_IN_ONE_DAY
    #if time_end > time_days[-1]: time_end -= timeframe.value

    for i_end in range(len(time_days) - 1, -1, -1):
        if time_days[i_end] <= time_end:
            break
    else:
        i_end = i_start

    if i_start >= i_end:
        raise LTIExceptionTooLittleData(f' timeframe {timeframe}, date start {time_days[0]}, date end {ohlcv_days.time[-1]}')

    i_end += 1
    time_delta = (time_days[i_start: i_end] - time_begin).astype(np.int64)
    ix_bars = time_delta // timeframe.value
    n_bars = ix_bars[-1] + 1

    time = time_begin + np.arange(n_bars) * timeframe.value
    ix_start_bars = np.where(np.isin(time_days, time))[0]

    open = ohlcv_days.open[ix_start_bars]

    close = ohlcv_days.close[np.hstack([ix_start_bars[1:] - 1, i_end - 1])]

    high = np.zeros(len(close), dtype=PRICE_TYPE)
    np.maximum.at(high, ix_bars, ohlcv_days.high[i_start: i_end])

    low = np.full(len(close), ohlcv_days.low.max())
    np.minimum.at(low, ix_bars, ohlcv_days.low[i_start: i_end])

    volume = np.zeros(len(close), dtype=VOLUME_TYPE)
    np.add.at(volume, ix_bars, ohlcv_days.volume[i_start: i_end])

    return OHLCV_data({
        'symbol': ohlcv_days.symbol,
        'timeframe': timeframe,
        'source': ohlcv_days.source,
        'time': time,
        'open': open,
        'high': high,
        'low': low,
        'close': close,
        'volume': volume
    })
