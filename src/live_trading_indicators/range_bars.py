"""Derived Range Bars source over the closed candles of one selected timeframe.

`Indicators.range_bars(symbol, range_size, timeframe_low='1m', start=None)` binds the
instrument, the positive finite bar width and the one-time construction start, and returns a
series that provides the usual indicator methods on the produced Range Bars rows.

Each produced row carries two aligned datetime64[ms] series: `time` is the opening time of
the original candle where the row started, `available_at` is the closing boundary of the
original candle whose processing completed the row (or the boundary of the last counted
closed candle for the still forming trailing row in live mode). Completed rows are selected
by `available_at`; the indicator windows count rows, never grid time steps.
"""

from contextvars import ContextVar

import numpy as np
from numba import njit

from .cast_input_params import cast_time
from .constants import TIME_TYPE, TIME_TYPE_UNIT, ONE_MILLISECOND
from .exceptions import (LTIExceptionBadParameterValue, LTIExceptionBadTimeframeValue,
                         LTIExceptionBadTimeParameter, LTIExceptionIndicatorNotSupported,
                         LTIExceptionTimeBeginLaterTimeEnd)
from .indicator_data import IndicatorData, OHLCV_data, extra_module
from .indicators_set import IndicatorsMode, IndicatorProxy, PivotPoints, _history_bounds_now
from .period_validation import check_declared_windows
from .timeframe import Timeframe


RANGE_BARS_UNSUPPORTED = ('VolumeClusters', 'OHLCVM')
SOURCE_FIELDS = ('open', 'high', 'low', 'close', 'volume', 'time')


class _UnrestoredSourceOHLCV:
    @staticmethod
    def get_indicator_out(indicators, symbol, timeframe, out_for_grow, *, restore_empty_bars):
        return indicators.get_bar_data_online(
            symbol, timeframe, out_for_grow, restore_empty_bars=restore_empty_bars)


@njit(cache=True)
def _range_bars_engine(src_open, src_high, src_low, src_close, src_volume, src_time,
                       tf_value, range_size):
    # One price is always handled in a single step: it closes at most one bar [L, L+R] or
    # [H-R, H] and opens exactly one new bar at itself; the gap between the closed boundary
    # and the price stays empty. Inside a candle the path is open -> the nearer extremum
    # -> the other extremum -> close; equal distances take low first. Each of the four
    # points carries a quarter of the candle volume, credited to the current bar only
    # after the price is processed, so a jump gives its share to the freshly opened bar.
    n = src_open.shape[0]
    max_bars = 4 * n + 1
    out_time = np.empty(max_bars, dtype=np.int64)
    out_available_at = np.empty(max_bars, dtype=np.int64)
    out_open = np.empty(max_bars, dtype=np.float64)
    out_high = np.empty(max_bars, dtype=np.float64)
    out_low = np.empty(max_bars, dtype=np.float64)
    out_close = np.empty(max_bars, dtype=np.float64)
    out_volume = np.empty(max_bars, dtype=np.float64)

    n_closed = 0
    has_current = False
    cur_time = np.int64(0)
    cur_available_at = np.int64(0)
    cur_open = 0.0
    cur_high = 0.0
    cur_low = 0.0
    cur_close = 0.0
    cur_volume = 0.0

    for i in range(n):
        candle_open = src_open[i]
        candle_high = src_high[i]
        candle_low = src_low[i]
        candle_close = src_close[i]
        share = src_volume[i] * 0.25
        boundary = src_time[i] + tf_value

        if abs(candle_open - candle_high) < abs(candle_open - candle_low):
            points = (candle_open, candle_high, candle_low, candle_close)
        else:
            points = (candle_open, candle_low, candle_high, candle_close)

        for price in points:
            if not has_current:
                has_current = True
                cur_time = src_time[i]
                cur_open = price
                cur_high = price
                cur_low = price
                cur_close = price
                cur_volume = 0.0

            elif price > cur_low + range_size:
                out_time[n_closed] = cur_time
                out_available_at[n_closed] = boundary
                out_open[n_closed] = cur_open
                out_low[n_closed] = cur_low
                out_high[n_closed] = cur_low + range_size
                out_close[n_closed] = cur_low + range_size
                out_volume[n_closed] = cur_volume
                n_closed += 1
                cur_time = src_time[i]
                cur_open = price
                cur_high = price
                cur_low = price
                cur_close = price
                cur_volume = 0.0

            elif price < cur_high - range_size:
                out_time[n_closed] = cur_time
                out_available_at[n_closed] = boundary
                out_open[n_closed] = cur_open
                out_high[n_closed] = cur_high
                out_low[n_closed] = cur_high - range_size
                out_close[n_closed] = cur_high - range_size
                out_volume[n_closed] = cur_volume
                n_closed += 1
                cur_time = src_time[i]
                cur_open = price
                cur_high = price
                cur_low = price
                cur_close = price
                cur_volume = 0.0

            else:
                if price > cur_high:
                    cur_high = price
                if price < cur_low:
                    cur_low = price
                cur_close = price

            cur_available_at = boundary
            cur_volume += share

    if has_current:
        out_time[n_closed] = cur_time
        out_available_at[n_closed] = cur_available_at
        out_open[n_closed] = cur_open
        out_high[n_closed] = cur_high
        out_low[n_closed] = cur_low
        out_close[n_closed] = cur_close
        out_volume[n_closed] = cur_volume

    return (out_time, out_available_at, out_open, out_high, out_low, out_close, out_volume,
            n_closed, int(has_current))


class RangeBarsData(OHLCV_data):
    """OHLCV of Range Bars rows with the second, aligned time series `available_at`.

    All datetime slicing of this irregular axis goes by `available_at` and is inclusive on
    both ends; duplicated moments stay in the formation order and are never deduplicated.
    """

    _allow_empty = True

    def __init__(self, data_dict):
        super().__init__(data_dict)
        assert 'available_at' in data_dict
        assert len(data_dict['available_at']) == len(data_dict['time'])

    @staticmethod
    def get_copied_keys():
        return OHLCV_data.get_copied_keys() | {'range_size'}

    def __add__(self, other):
        if self.data.get('range_size') != other.data.get('range_size'):
            raise ValueError('Cannot combine Range Bars with different range_size')
        result = super().__add__(other)
        if 'range_size' in self.data:
            result.data['range_size'] = self.data['range_size']
        return result

    def plot(self):
        return extra_module('.plotting').range_bars_plot(self)

    def index_from_time64(self, time):
        if time is None:
            return None
        assert type(time) == np.datetime64 and time.dtype.name == TIME_TYPE
        return int(np.searchsorted(self.data['available_at'], time, side='left'))

    def slice_by_datetime64(self, time_start, time_stop):
        available_at = self.data['available_at']
        i_start = 0 if time_start is None else int(np.searchsorted(available_at, time_start, side='left'))
        i_stop = len(self) if time_stop is None else int(np.searchsorted(available_at, time_stop, side='right'))

        if i_start == 0 and i_stop == len(self):
            return self

        if i_start > i_stop:
            raise ValueError
        if i_start < 0 or i_stop < 0:
            raise ValueError

        return self.slice_by_int(i_start, i_stop)

    def slice_by_datetime(self, time_start, time_stop):
        start = None if time_start is None else np.datetime64(time_start, TIME_TYPE_UNIT).astype(TIME_TYPE)
        stop = None if time_stop is None else np.datetime64(time_stop, TIME_TYPE_UNIT).astype(TIME_TYPE)
        return self.slice_by_datetime64(start, stop)


class RangeIndicatorProxy(IndicatorProxy):
    """Indicator lookup on one Range Bars series: the instrument, timeframe and width are
    already bound, so public calls only take the optional window and the indicator keywords."""

    def __call__(self, time_begin=None, time_end=None, **kwargs):
        use_time_begin, use_time_end = cast_time(time_begin), cast_time(time_end, True)
        if use_time_begin is not None and use_time_end is not None and use_time_begin > use_time_end:
            raise LTIExceptionTimeBeginLaterTimeEnd(use_time_begin, use_time_end)

        return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module,
                                                 self.indicators.symbol, self.indicators.timeframe,
                                                 kwargs, use_time_begin, use_time_end)

    def full_data(self, symbols, timeframe, **kwargs):
        # Dependencies get the history from the construction start through the active horizon.
        return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module,
                                                 symbols, timeframe, kwargs, None, None)


class RangeBarsSeries:
    """The public derived source created by `Indicators.range_bars()`.

    The construction start is fixed once: the constructor `time_begin` (including live),
    the first row of an offline table, or the explicit `start` in flex mode. Requested
    windows never reinitialize the row set: closed rows are always accumulated from that
    start and selected from the complete set by `available_at`.
    """

    _allow_empty_indicator_data = True

    def __init__(self, indicators, symbol, range_size, timeframe_low='1m', start=None):

        if not isinstance(symbol, str) or not symbol.strip():
            raise LTIExceptionBadParameterValue('Expected a nonempty symbol string')

        self.range_size = _cast_range_size(range_size)

        if not isinstance(timeframe_low, Timeframe):
            if type(timeframe_low) is not str:
                raise LTIExceptionBadTimeframeValue(timeframe_low)
            timeframe_low = Timeframe.cast(timeframe_low)
        if timeframe_low.is_calendar:
            raise LTIExceptionBadParameterValue(
                f'Range Bars are built from regular candles, {timeframe_low!s} is a calendar timeframe')

        mode = indicators.indicators_mode

        if mode == IndicatorsMode.offline:
            if indicators.offline_symbol is not None and symbol != indicators.offline_symbol:
                from .exceptions import LTIExceptionSymbolNotFound
                raise LTIExceptionSymbolNotFound(symbol)
            if timeframe_low != indicators.offline_timeframe:
                raise LTIExceptionBadParameterValue(
                    f'timeframe_low {timeframe_low!s} does not match the timeframe of the table '
                    f'({indicators.offline_timeframe!s})')

        if mode == IndicatorsMode.flex:
            if start is None:
                raise LTIExceptionBadParameterValue(
                    'Range Bars in flex mode require the construction start passed once at creation')
            time_begin = cast_time(start)
        else:
            if start is not None:
                raise LTIExceptionBadParameterValue(
                    'start is accepted only in flex mode: this source fixes its beginning elsewhere')
            time_begin = indicators.time_begin

        self.indicators = indicators
        self.symbol = symbol
        self.timeframe = timeframe_low
        self.datasource_id = indicators.datasource_id
        self.custom_indicators = indicators.custom_indicators
        self.indicators_mode = mode

        self._time_begin = time_begin
        self._calculation_horizon = ContextVar('range_calculation_horizon', default=None)
        self._proxies = {}
        self._build_cache = {}
        self._build_order = []
        self._out_cache = {}

    @property
    def time_begin(self):
        return self._time_begin

    @property
    def time_end(self):
        return self.indicators.time_end

    @property
    def with_incomplete_bar(self):
        return self.indicators.with_incomplete_bar

    def __str__(self):
        return (f'<Range Bars> source: {self.indicators.datasource_name}, symbol: {self.symbol}, '
                f'range_size: {self.range_size}, timeframe: {self.timeframe!s}, '
                f'start: {self._time_begin}')

    def __repr__(self):
        return self.__str__()

    def __getattr__(self, item):
        # Mirror the pool protocol: dunder names are method probes, never indicator requests.
        if item.startswith('__') and item.endswith('__') and len(item) > 4:
            raise AttributeError(f'{type(self).__name__} object has no attribute {item!r}')
        return self.get_indicator(item)

    def get_indicator(self, indicator_name):
        proxy = self._proxies.get(indicator_name)
        if proxy is None:
            proxy = RangeIndicatorProxy(indicator_name, self)
            self._proxies[indicator_name] = proxy
        return proxy

    # ------------------------------------------------------------------ public protocol

    def get_indicator_out(self, indicator_name, indicator_module, symbols, timeframe,
                          indicator_kwargs, time_begin, time_end):
        self._reject_unsupported(indicator_name)
        use_time_begin, use_time_end = self._check_call_time_intervals(time_begin, time_end)
        return self.get_indicator_out_raw(indicator_name, indicator_module, symbols, timeframe,
                                          indicator_kwargs, use_time_begin, use_time_end)

    def get_indicator_out_raw(self, indicator_name, indicator_module, symbols, timeframe,
                              indicator_kwargs, time_begin, time_end):
        self._reject_unsupported(indicator_name)

        # A declared bar-count window below 1 is refused before the rows of this
        # series are prepared and before any candle of the source timeframe is read.
        check_declared_windows(indicator_module, indicator_kwargs)

        delegates = indicator_name == 'OHLCV' and timeframe not in (None, self.timeframe)

        def read(symbol):
            return self._read_indicator(indicator_name, indicator_module, symbol if delegates else symbols, timeframe,
                                        indicator_kwargs, time_begin, time_end)

        if self.indicators_mode == IndicatorsMode.offline:
            return read(symbols)
        return self.indicators._with_instrument(symbols if delegates else self.symbol, read)

    def _read_indicator(self, indicator_name, indicator_module, symbols, timeframe,
                        indicator_kwargs, time_begin, time_end):
        if indicator_name == 'OHLCV':
            horizon = self._horizon(time_end)
            if timeframe is not None and timeframe != self.timeframe:
                return self._delegate_regular_timeframe(indicator_module, symbols, timeframe, horizon)
            rows = self._rows(horizon)
            if time_begin is None and time_end is None:
                return rows
            return rows.slice_by_datetime64(time_begin, time_end)

        no_cached = hasattr(indicator_module, 'no_cached') and indicator_module.no_cached
        if no_cached:
            return self._calculate(self._horizon(time_end), indicator_module, symbols, timeframe,
                                   time_begin, time_end, **indicator_kwargs)

        return self.get_indicator_out_cached(indicator_name, indicator_module, symbols, timeframe,
                                             indicator_kwargs, time_begin, time_end)

    def get_indicator_out_cached(self, indicator_name, indicator_module, symbols, timeframe,
                                 indicator_kwargs, time_begin, time_end):
        self._reject_unsupported(indicator_name)

        horizon = self._horizon(time_end)
        live = self.indicators_mode == IndicatorsMode.live
        identity = self.indicators._indicator_identity(self.symbol, self.timeframe)
        requested = identity if symbols is None else self.indicators._indicator_identity(symbols, self.timeframe)
        cacheable = not live and identity is not None and requested is not None
        key = (indicator_name,
               identity,
               requested,
               timeframe,
               tuple(indicator_kwargs.items()),
               horizon)

        is_builtin_pivot = indicator_module is PivotPoints._cached_calculation
        out_full = self._out_cache.get(key) if cacheable else None
        candles = self._fetch_candles(horizon) if is_builtin_pivot and out_full is None else None
        rows = self._rows(horizon, candles)
        if out_full is None:
            if is_builtin_pivot:
                out_full = self._pivot_points(rows, candles, **indicator_kwargs)
            else:
                out_full = self._calculate(horizon, indicator_module, symbols, timeframe, None,
                                           **indicator_kwargs)
            if cacheable and self._cacheable_read():
                self._out_cache[key] = out_full

        if time_begin is None and time_end is None:
            return out_full

        # A module may drop trailing rows (for example when a nested indicator ran over a
        # shorter snapshot); the window is then applied to the rows the output really has.
        available_at = rows.data['available_at'][:len(out_full)]
        i_start = 0 if time_begin is None else int(np.searchsorted(available_at, time_begin, side='left'))
        i_stop = len(out_full) if time_end is None else int(np.searchsorted(available_at, time_end, side='right'))
        i_stop = min(i_stop, len(out_full))

        return out_full[i_start:i_stop]

    def _calculate(self, horizon, indicator_module, *args, **kwargs):
        token = self._calculation_horizon.set(horizon)
        try:
            return indicator_module.get_indicator_out(self, *args, **kwargs)
        finally:
            self._calculation_horizon.reset(token)

    # ------------------------------------------------------------------ series mechanics

    def _reject_unsupported(self, indicator_name):
        # Raised before any candle request, as the contract requires for both names.
        if indicator_name in RANGE_BARS_UNSUPPORTED:
            raise LTIExceptionIndicatorNotSupported(indicator_name)

    def _check_call_time_intervals(self, time_begin, time_end):
        if self.indicators_mode == IndicatorsMode.live:
            if time_end is not None:
                raise LTIExceptionBadTimeParameter('Time end cannot be set in live mode')
            return time_begin, None

        if self.indicators_mode == IndicatorsMode.flex:
            if time_end is None:
                time_end = self._horizon(None)
            if time_end is None:
                raise LTIExceptionBadTimeParameter('No time end: flex Range Bars requests require a window end')
            return time_begin, time_end

        return time_begin, time_end

    def _horizon(self, time_end):
        limit = self._calculation_horizon.get()
        if limit is not None:
            return limit if time_end is None else min(time_end, limit)

        mode = self.indicators_mode
        if mode == IndicatorsMode.live:
            self.indicators.time_end = _history_bounds_now()
            return self.timeframe.begin_of_tf(self.indicators.time_end)
        if mode == IndicatorsMode.flex:
            return self.indicators.time_end if time_end is None else time_end

        if mode == IndicatorsMode.offline:
            limit = self.indicators.source_data.end_bar_time + self.timeframe.timedelta64()
        else:
            limit = self.indicators.time_end
        return limit if time_end is None else min(time_end, limit)

    def _rows(self, horizon, candles=None):
        live = self.indicators_mode == IndicatorsMode.live
        identity = self.indicators._indicator_identity(self.symbol, self.timeframe)
        key = identity, horizon
        build = None if live or identity is None else self._build_cache.get(key)
        if build is not None:
            return build

        if candles is None:
            candles = self._fetch_candles(horizon)
        (out_time, out_available_at, out_open, out_high, out_low, out_close, out_volume,
         n_closed, has_current) = _range_bars_engine(
            *(np.ascontiguousarray(candles[field], dtype=np.float64) for field in SOURCE_FIELDS[:-1]),
            np.ascontiguousarray(candles['time'], dtype=np.int64),
            np.int64(self.timeframe.value),
            np.float64(self.range_size))

        n_rows = n_closed + (has_current if live and self.with_incomplete_bar else 0)

        rows = RangeBarsData({
            'symbol': self.symbol,
            'timeframe': self.timeframe,
            'range_size': self.range_size,
            'source': self.datasource_id,
            'is_live': live,
            'time': out_time[:n_rows].astype(TIME_TYPE),
            'available_at': out_available_at[:n_rows].astype(TIME_TYPE),
            'open': out_open[:n_rows],
            'high': out_high[:n_rows],
            'low': out_low[:n_rows],
            'close': out_close[:n_rows],
            'volume': out_volume[:n_rows]
        })

        if not live and identity is not None and self._cacheable_read():
            self._build_cache[key] = rows
            self._build_order.append(key)
            while len(self._build_order) > 8:
                self._build_cache.pop(self._build_order.pop(0), None)

        return rows

    def _cacheable_read(self):
        if self.indicators_mode == IndicatorsMode.offline:
            return True
        read = self.indicators.source_data._active_market(self.symbol)
        return read is None or read.cacheable

    def _fetch_candles(self, horizon):
        pool = self.indicators

        if self.indicators_mode != IndicatorsMode.live and horizon < self._time_begin:
            return {field: np.empty(0, dtype=TIME_TYPE if field == 'time' else np.float64)
                    for field in SOURCE_FIELDS}

        if self.indicators_mode == IndicatorsMode.offline:
            candles = pool.OHLCV(self._time_begin, horizon)
        else:
            end = None if self.indicators_mode == IndicatorsMode.live else horizon
            if self.timeframe <= Timeframe.t1d:
                # Filled gaps are useful on a regular grid but are not closed source candles.
                candles = pool.get_indicator_out('OHLCV', _UnrestoredSourceOHLCV, self.symbol, self.timeframe,
                                                 {'restore_empty_bars': False}, self._time_begin, end)
            else:
                candles = pool.OHLCV(self.symbol, self.timeframe, self._time_begin, end)

        time = candles.time
        valid = (time >= self._time_begin) & np.isfinite(candles.open) & np.isfinite(candles.high) \
            & np.isfinite(candles.low) & np.isfinite(candles.close) & np.isfinite(candles.volume) \
            & (candles.high >= candles.low)

        # The pool's time window selects by opening time. Range rows use source closes.
        valid &= time <= horizon - self.timeframe.timedelta64()

        selection = slice(None) if valid.all() else valid
        return {field: candles.data[field][selection] for field in SOURCE_FIELDS}

    def _pivot_points(self, rows, candles, pivot_timeframe):
        # Form regular pivot periods from the same source quotes as the Range rows.
        # Pivots use the last close of each period, not a synthetic Range close.
        time = candles['time']
        if len(time):
            starts = PivotPoints._period_starts(pivot_timeframe, time)
            first = np.r_[0, np.flatnonzero(starts[1:] != starts[:-1]) + 1]
            last = np.r_[first[1:], len(time)] - 1
            start = int(time[0] != starts[0])
            keys = starts[first][start:]
            high = np.maximum.reduceat(candles['high'], first)[start:]
            low = np.minimum.reduceat(candles['low'], first)[start:]
            close = candles['close'][last][start:]
        else:
            keys = time
            high, low, close = (candles[field] for field in ('high', 'low', 'close'))

        levels = PivotPoints._row_levels(rows.time, keys, high, low, close, pivot_timeframe)
        return IndicatorData({
            'indicators': self,
            'parameters': {'pivot_timeframe': pivot_timeframe},
            'name': 'PivotPoints',
            'output_series': PivotPoints.OUTPUT_SERIES,
            'symbol': self.symbol,
            'timeframe': self.timeframe,
            'time': rows.time,
            'allowed_nan': True,
            **dict(zip(PivotPoints.LEVEL_FIELDS, levels))
        }, drawing=PivotPoints.DRAWING)

    def _delegate_regular_timeframe(self, indicator_module, symbols, timeframe, horizon):
        pool = self.indicators
        delegate_begin = np.datetime64(np.datetime64(pool.time_begin, 'D'), TIME_TYPE_UNIT)
        delegate_end = timeframe.begin_of_tf(horizon) - ONE_MILLISECOND
        return pool.get_indicator_out_raw('OHLCV', indicator_module, symbols, timeframe, {},
                                          delegate_begin, delegate_end)


def _cast_range_size(range_size):
    if isinstance(range_size, bool) or not isinstance(range_size, (int, float, np.integer, np.floating)):
        raise LTIExceptionBadParameterValue(
            f'range_size must be a positive finite number of price units, got {range_size!r}')
    try:
        size = float(range_size)
    except (TypeError, ValueError, OverflowError):
        raise LTIExceptionBadParameterValue(
            f'range_size must be a positive finite number of price units, got {range_size!r}') from None
    if not np.isfinite(size) or size <= 0.0:
        raise LTIExceptionBadParameterValue(
            f'range_size must be a positive finite number of price units, got {range_size!r}')

    return size
