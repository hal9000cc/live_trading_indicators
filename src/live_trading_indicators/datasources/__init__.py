import logging
from typing import NamedTuple, Optional
from ..exceptions import *
from ..exceptions import _ohlcv_request
from .online_source import _SourceRead, _valid_times
from .sqlite_cache import Sqlite3Cache
from .history_bounds import UNKNOWN, HistoryBounds
from ..indicator_data import *
from ..constants import PRICE_TYPE, VOLUME_TYPE, ONE_DAY, ONE_MILLISECOND


DAYS_WAIT_FOR_ENTIRE = 7
MAX_CLIENT_TIME_ERROR = TIME_UNITS_IN_ONE_SECOND * 60 * 15
_MAX_CLIENT_TIME_ERROR_DELTA = MAX_CLIENT_TIME_ERROR * ONE_MILLISECOND

BARS_FOR_INTERMEDIATE_SAVE = 10000


class _LiveRetry(NamedTuple):
    day: OHLCV_day
    start: Optional[np.datetime64]


_UTC = dt.timezone.utc


def _utc_now():
    return np.datetime64(dt.datetime.now(_UTC).replace(tzinfo=None), TIME_TYPE_UNIT)


class SourceData:

    def __init__(self, online_source, datasource_id, config):

        self.config = config
        #self.request_trys = int(self.config['request_trys'])

        self.online_source = online_source
        self.datasource_id = datasource_id

        self.count_datasource_get = 0
        self.count_datasource_bars_get = 0
        self.count_file_load = 0

        self.sql_bars_cache = Sqlite3Cache(self.config)

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        operation = getattr(self.online_source, 'history_bounds', None)
        if operation is None:
            return UNKNOWN
        result = operation(symbol, timeframe, time_begin, time_end, observed_at=observed_at, series=series)
        try:
            result = HistoryBounds(result.status, result.first_available_time, result.last_available_time)
        except (AttributeError, TypeError, ValueError):
            return UNKNOWN
        if result.status != 'known':
            return result
        first, last = result.first_available_time, result.last_available_time
        if (timeframe.begin_of_tf(first) != first or timeframe.begin_of_tf(last) != last
                or (time_begin is not None and first < time_begin) or last > time_end):
            return UNKNOWN
        return result

    def save_to_cache_verified(self, symbol, timeframe, bar_data, day_date, now=None):

        if bar_data.is_incomplete_day:
            return False

        if now is None:
            now = _utc_now()

        # if bar_data.is_empty():
        #     return

        if not bar_data.is_entire():
            if (np.datetime64(now, 'D') - day_date).astype(np.int64) < DAYS_WAIT_FOR_ENTIRE:
                return False

        self.sql_bars_cache.save_day(self.datasource_id, symbol, timeframe, day_date, bar_data)
        return True

    def save_live_day(self, date, day, now, live_days, retry_days):
        if self.save_to_cache_verified(day.symbol, day.timeframe, day, date, now):
            live_days[date] = day
            retry_days.pop(date)

    def bars_of_day_from_cache(self, symbol, timeframe, day_date):

        bar_data = self.sql_bars_cache.load_day(self.datasource_id, symbol, timeframe, day_date)

        if bar_data is not None:
            self.count_file_load += 1

        return bar_data

    def bars_online_request_with_grow(self, symbol, timeframe, query_time_start, query_time_end, day_for_grow,
                                      source_read=None):

        logging.debug(f'bars_online_request_with_grow {symbol} {timeframe!s} {query_time_start} {query_time_end}')
        grow = day_for_grow is not None and day_for_grow.time[0] == query_time_start
        if grow:
            query_time_start = day_for_grow.time[-1]

        if source_read is None:
            bars_data = self.online_source.bars_online_request(symbol, timeframe, query_time_start, query_time_end)
        else:
            bars_data = source_read.run(query_time_start, query_time_end)

        if bars_data is not None:
            self.count_datasource_bars_get += len(bars_data[0])
        if grow:
            old = (day_for_grow.time, day_for_grow.open, day_for_grow.high,
                   day_for_grow.low, day_for_grow.close, day_for_grow.volume)
            if bars_data is None:
                return old
            assert day_for_grow.time[-1] == bars_data[0][0]
            return tuple(np.hstack((previous[:-1], bars_data[i])) for i, previous in enumerate(old))
        return bars_data

    def download_days(self, symbol, timeframe, date_start, date_end, day_for_grow, live_now=None, time_end=None,
                      *, live_days=None, retry_days=None, day_updates=None):
        assert date_start.dtype.name == 'datetime64[D]'
        assert date_end.dtype.name == 'datetime64[D]'

        query_time_start = date_start.astype(TIME_TYPE)
        query_time_end = (date_end + ONE_DAY).astype(TIME_TYPE) - ONE_MILLISECOND
        request = _ohlcv_request(self, symbol)
        grid_start = None
        if live_now is None:
            now = _utc_now()
            last_bar_time_of_timeframe = timeframe.begin_of_tf(now - _MAX_CLIENT_TIME_ERROR_DELTA)
            query_time_end = min(query_time_end, now + _MAX_CLIENT_TIME_ERROR_DELTA)
            if request is not None:
                request.clock_time = now
        else:
            live_day = live_now.astype('datetime64[D]')
            query_time_start = max(query_time_start, self.online_source.history_start)
            query_time_end = min(query_time_end, time_end)
            prefix = live_days.get(date_start) if live_days is not None else None
            retry = retry_days.get(date_start) if retry_days is not None else None
            if retry is not None:
                grid_start = retry.start
            elif prefix is not None and prefix.is_incomplete_day:
                grid_start = prefix.end_bar_time
            if grid_start is not None and query_time_start <= grid_start <= query_time_end:
                query_time_start = grid_start
            else:
                grid_start = None

        if query_time_start > query_time_end:
            return []

        request_end = query_time_end
        if live_now is not None and query_time_end == time_end:
            # Strict start < end adapters need an extra tick at an aligned cutoff.
            # Avoid including the next opening during an intra-bar refresh.
            next_tick = query_time_end + ONE_MILLISECOND
            if time_end < live_now or timeframe.begin_of_tf(next_tick) != next_tick:
                request_end = next_tick
        source_read = None if request is None else _SourceRead(self.online_source, request, symbol, timeframe)
        bars_data = self.bars_online_request_with_grow(symbol, timeframe, query_time_start, request_end,
                                                      day_for_grow, source_read)

        downloaded_days = []
        ready_to_save = []
        day_date = date_start
        while day_date <= date_end:

            time_end_day = (day_date + ONE_DAY).astype(TIME_TYPE)
            time_start_day = day_date.astype(TIME_TYPE)
            day_grid_start = grid_start if day_date == date_start else None
            if day_grid_start is not None:
                time_start_day = day_grid_start

            if live_now is not None:
                time_end_day = min(time_end_day, query_time_end + ONE_MILLISECOND)
            i_day_start = i_day_end = 0
            if bars_data is not None:
                i_day_start = np.searchsorted(bars_data[0], time_start_day)
                i_day_end = np.searchsorted(bars_data[0], time_end_day)

            if live_now is not None:
                is_incomplete_day = day_date == live_day
            elif bars_data is None:
                is_incomplete_day = day_date >= last_bar_time_of_timeframe
            else:
                is_incomplete_day = (i_day_end == len(bars_data[0]) and i_day_end > 0
                                     and bars_data[0][-1] >= last_bar_time_of_timeframe)

            grid_end = query_time_end if live_now is not None and is_incomplete_day else None
            if i_day_start == i_day_end:
                day_data = OHLCV_day.empty_day(symbol, timeframe, self.datasource_id, day_date,
                                              is_incomplete_day, grid_end, grid_start=day_grid_start)
            else:
                day_data = OHLCV_day({
                    'symbol': symbol,
                    'timeframe': timeframe,
                    'source': self.datasource_id,
                    'is_incomplete_day': is_incomplete_day,
                    'time': bars_data[0][i_day_start: i_day_end],
                    'open': bars_data[1][i_day_start: i_day_end],
                    'high': bars_data[2][i_day_start: i_day_end],
                    'low': bars_data[3][i_day_start: i_day_end],
                    'close': bars_data[4][i_day_start: i_day_end],
                    'volume': bars_data[5][i_day_start: i_day_end]
                })
                day_data.fix_errors(day_date, grid_end, grid_start=day_grid_start)
                if live_now is not None:
                    self.discard_invalid_live_rows(day_data)
                day_data.check_day_data(symbol, timeframe, day_date, grid_start=day_grid_start)
                if source_read is not None:
                    source_read.accept_day(day_data, query_time_end)

            accepted = live_days.get(day_date) if live_days is not None else None
            retry = retry_days.get(day_date) if retry_days is not None else None
            previous = accepted if retry is None else retry.day
            if previous is not None:
                day_data = day_data.merge_live_day(previous)
                if request is not None:
                    self.observe_live_day(request, day_data)

            if retry_days is None:
                self.save_to_cache_verified(symbol, timeframe, day_data, day_date, live_now)
            else:
                self.stage_live_day(day_date, day_data, accepted, live_now, retry_days, day_updates)
                if not is_incomplete_day and day_data.is_entire():
                    ready_to_save.append((day_date, day_data))
            downloaded_days.append(day_data)

            if is_incomplete_day:
                break

            day_date += ONE_DAY

        # A write can fail on any day. Keep the acquired closed rows of the whole
        # portion available for retry before attempting the first write.
        for date, day in ready_to_save:
            self.save_live_day(date, day, live_now, live_days, retry_days)

        self.count_datasource_get += 1
        return downloaded_days

    @staticmethod
    def discard_invalid_live_rows(day):
        valid = _valid_times(day.time, day.open, day.high, day.low, day.close, day.volume)
        if len(valid) == len(day):
            return
        invalid = np.ones(len(day), dtype=bool)
        invalid[np.searchsorted(day.time, valid)] = False
        for field in ('open', 'high', 'low', 'close', 'volume'):
            day.data[field] = np.where(invalid, 0 if field == 'volume' else UNKNOWN_PRICE, day.data[field])

    @staticmethod
    def observe_live_day(request, day):
        request.observe(day.timeframe, _valid_times(day.time, day.open, day.high, day.low, day.close, day.volume))

    def stage_live_day(self, date, day, accepted, now, retry_days, day_updates):
        # Accepted gaps before the overlap stay fixed. Gaps introduced by this
        # read remain eligible for retry even when valid quotes follow them.
        first = self.online_source.history_start if accepted is None else accepted.end_bar_time
        start = np.searchsorted(day.time, first)
        missing = day.time[start:][np.isnan(day.close[start:])]
        retry_start = missing[0] if len(missing) else None
        closed = day.closed_prefix(now) if day.is_incomplete_day else day
        if retry_start is None and day.is_incomplete_day and closed is not None:
            retry_start = closed.end_bar_time

        at_overlap = (date == now.astype('datetime64[D]') - ONE_DAY
                      and day.end_bar_time == day.timeframe.prev_bar_time(now))
        missing_overlap = at_overlap and np.isnan(day.close[-1])
        if missing_overlap and retry_start is None:
            retry_start = day.end_bar_time
        if closed is not None:
            retry_days[date] = _LiveRetry(closed, retry_start)
        day_updates[date] = day.closed_prefix(now) if missing_overlap and not day.is_incomplete_day else closed

    @staticmethod
    def append_series_from_day_data(day_data, series):
        td_time, td_open, td_high, td_low, td_close, td_volume = series
        td_time.append(day_data.time)
        td_open.append(day_data.open)
        td_high.append(day_data.high)
        td_low.append(day_data.low)
        td_close.append(day_data.close)
        td_volume.append(day_data.volume)

    def download_days_to_series(self, symbol, timeframe, date_start, date_end, day_for_grow, series,
                                live_now=None, time_end=None, *, live_days=None, retry_days=None, day_updates=None):
        assert date_start.dtype == 'datetime64[D]'
        assert date_end.dtype == 'datetime64[D]'

        intermediate_save_days = max(int(BARS_FOR_INTERMEDIATE_SAVE / TIME_UNITS_IN_ONE_DAY * timeframe.value), 1)
        date_from = date_start
        request = _ohlcv_request(self, symbol)
        while date_from <= date_end:
            date_to = min(date_from + (intermediate_save_days - 1) * ONE_DAY, date_end)
            try:
                downloaded_days = self.download_days(symbol, timeframe, date_from, date_to, day_for_grow,
                                                     live_now, time_end, live_days=live_days, retry_days=retry_days,
                                                     day_updates=day_updates)
            except (LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound):
                raise
            except Exception as error:
                if request is not None and getattr(error, 'details', None) is None:
                    request.annotate(error, 'read_failed')
                raise
            date_from = date_to + ONE_DAY
            for downloaded_day_data in downloaded_days:
                self.append_series_from_day_data(downloaded_day_data, series)
                if downloaded_day_data.is_incomplete_day:
                    return True

        return False

    def get_bar_data(self, symbol, timeframe, time_begin, time_end, day_for_grow=None, live_now=None,
                     *, live_days=None, retry_days=None, day_updates=None):
        assert time_begin is not None
        assert time_end is not None
        assert live_now is not None or time_begin <= time_end

        request = _ohlcv_request(self, symbol)
        if time_begin < self.online_source.history_start:
            error = LTIExceptionBadTimeParameter(f'A very early date for {self.datasource_id}: {time_begin}')
            if request is not None:
                request.annotate(error, 'before_source_limit', 'left', 'source_limit',
                                 known_start=self.online_source.history_start)
            raise error

        series = [], [], [], [], [], []
        date_end = time_end.astype('datetime64[D]')
        day_date = time_begin.astype('datetime64[D]')

        is_live = live_now is not None
        live_day = live_now.astype('datetime64[D]') if is_live else None
        start_day_for_download = None
        while day_date <= date_end:

            try:
                day_data = None
                if day_date != live_day:
                    retry = retry_days.get(day_date) if retry_days is not None else None
                    if retry is not None:
                        if retry.start is None:
                            day_data = retry.day
                            if day_data.is_entire():
                                self.save_live_day(day_date, day_data, live_now, live_days, retry_days)
                            day_updates[day_date] = day_data
                            if request is not None:
                                self.observe_live_day(request, day_data)
                    elif live_days is not None and day_date in live_days:
                        day_data = live_days[day_date]
                        if day_data is not None and day_data.is_incomplete_day:
                            day_data = None
                    else:
                        day_data = self.bars_of_day_from_cache(symbol, timeframe, day_date)
                        if day_data is not None and day_updates is not None:
                            day_updates[day_date] = day_data
            except Exception as error:
                if request is not None:
                    request.annotate(error, 'read_failed')
                raise
            if day_data is None:
                if start_day_for_download is None:
                    start_day_for_download = day_date
                day_date += ONE_DAY
                continue

            if start_day_for_download is not None:
                last_day_is_incomplete = self.download_days_to_series(symbol, timeframe, start_day_for_download,
                                                                      day_date - ONE_DAY, day_for_grow, series,
                                                                      live_now, time_end, live_days=live_days,
                                                                      retry_days=retry_days, day_updates=day_updates)
                assert not last_day_is_incomplete
                start_day_for_download = None

            self.append_series_from_day_data(day_data, series)
            day_date += ONE_DAY

        if start_day_for_download is not None:
            tail_is_incomplete = self.download_days_to_series(symbol, timeframe, start_day_for_download,
                                                              day_date - ONE_DAY, day_for_grow, series,
                                                              live_now, time_end, live_days=live_days,
                                                              retry_days=retry_days, day_updates=day_updates)
            is_live = is_live or tail_is_incomplete

        if not series[0] and not is_live:
            error = LTIExceptionEmptyBarData()
            if (request is not None and request.clock_time is not None
                    and time_begin > request.clock_time + _MAX_CLIENT_TIME_ERROR_DELTA):
                request.annotate(error, 'after_current_time', 'left', 'current_time',
                                 known_end=request.clock_time)
            raise error

        fields = ('time', 'open', 'high', 'low', 'close', 'volume')
        types = (TIME_TYPE, PRICE_TYPE, PRICE_TYPE, PRICE_TYPE, PRICE_TYPE, VOLUME_TYPE)
        columns = {
            name: np.hstack(chunks) if chunks else np.empty(0, dtype=dtype)
            for name, dtype, chunks in zip(fields, types, series)
        }
        return OHLCV_data({'symbol': symbol,
                           'timeframe': timeframe,
                           'source': self.datasource_id,
                           'is_live': is_live,
                           **columns})
