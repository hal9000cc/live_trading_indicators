import logging
import sqlite3
from dataclasses import replace
from typing import NamedTuple, Optional
from ..exceptions import *
from ..exceptions import _ohlcv_request
from .online_source import _MarketChanged, _SourceRead, _valid_times, strict_times
from .instrument import Instrument, MarketRead, UNVERIFIED_SERIES, active_market_read
from .sqlite_cache import Sqlite3Cache
from .ccxt_capabilities import canonical_market_type, request_matches_series, series_params, stored_market
from .history_bounds import UNKNOWN, HistoryBounds
from .history_start import HistoryStart, alias_market, binance_history_symbol, ccxt_unified_symbol, local_bounds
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
        self.local_source_limit = None
        self.cache_only = config.get('cache_only', False)
        self.ambiguous_parameters = False
        self.quote_identity_known = True
        self.ccxt = False
        self.alias_context = ''
        self.exchange_params = {}
        self.datasource_id = datasource_id

        self.count_datasource_get = 0
        self.count_datasource_bars_get = 0
        self.count_file_load = 0

        self.sql_bars_cache = Sqlite3Cache(self.config)

    def _active_market(self, symbol):
        read = active_market_read.get()
        return read if read is not None and read.matches(self, symbol) else None

    def instrument(self, symbol, timeframe=None):
        read = self._active_market(symbol)
        if read is not None:
            return self.candle_instrument(read, timeframe)
        adapter = self.online_source
        if not self.ccxt or (adapter is not None and not adapter.uses_market_catalogue):
            folded_cache = not self.ccxt and not self.sql_bars_cache.exact_symbols
            identity = symbol.lower() if folded_cache else symbol
            return Instrument(self.datasource_id, identity, series_params=self._series_params)

        if adapter is not None and adapter.exchange.markets:
            market = adapter.resolve_catalogue_market(adapter.exchange, symbol, None, local=True, bounds=True)
            return None if market is None else adapter.market_instrument(market, timeframe)

    def candle_instrument(self, read, timeframe):
        instrument = read.instrument
        if timeframe is None or instrument is None or read.market is None:
            return instrument
        if timeframe not in read.instruments_by_period:
            adapter = self.online_source
            exchange = None if adapter is None else adapter.exchange
            params = self.exchange_params if adapter is None else adapter.exchange_params
            exchange_name = instrument.source.removeprefix('ccxt.')
            if not request_matches_series(exchange_name, read.market, timeframe, params, exchange=exchange):
                instrument = replace(instrument, series_params=UNVERIFIED_SERIES)
            read.instruments_by_period[timeframe] = instrument
        return read.instruments_by_period[timeframe]

    @property
    def _series_params(self):
        return () if self.quote_identity_known and not self.ambiguous_parameters else UNVERIFIED_SERIES

    def _stored_instrument(self, symbol, market_id=None):
        params = self.online_source.exchange_params if self.online_source is not None else self.exchange_params
        market_type = canonical_market_type(symbol)
        exchange = self.datasource_id.removeprefix('ccxt.')
        effective = series_params(exchange, market_type, params, symbol=symbol)
        return Instrument(self.datasource_id, symbol, market_id, effective)

    def market_read(self, symbol, *, local, allow_legacy=False, bounds=False):
        adapter = self.online_source
        if not self.ccxt or (adapter is not None and not adapter.uses_market_catalogue):
            return MarketRead(self, symbol, self.instrument(symbol))

        context = self.alias_context if adapter is None else adapter._alias_context()
        cache = self.sql_bars_cache
        if adapter is not None and adapter.exchange.markets is not None:
            from ccxt import BadSymbol

            try:
                market = adapter.resolve_catalogue_market(adapter.exchange, symbol, cache, local=local, bounds=bounds)
            except BadSymbol as error:
                if local or bounds or _ohlcv_request(self, symbol) is None:
                    raise
                # The candle path validates the source window and timeframe before reporting a missing market.
                return MarketRead(self, symbol, None, catalogue_error=error)
            instrument = None if market is None else adapter.market_instrument(market)
            return MarketRead(self, symbol, instrument, market=market)

        stored = cache.read_symbol_alias(self.datasource_id, context, symbol)
        pair = None if stored and len(stored) > 1 and not local else alias_market(symbol, stored, bounds=bounds)
        if pair is not None:
            return MarketRead(self, symbol, self._stored_instrument(*pair),
                              market=stored_market(*pair), pending=not local)

        # The owner's archive rule applies to old canonical days only. An
        # absent binding in the default context cannot authorize a new write.
        if (allow_legacy and local and stored is None and not context
                and self._legacy_canonical(symbol)):
            return MarketRead(self, symbol, self._stored_instrument(symbol), market=stored_market(symbol, None))
        return MarketRead(self, symbol, None, pending=not local)

    @staticmethod
    def _legacy_canonical(symbol):
        # The old folded cache discarded case and did not store exchange IDs.
        return ccxt_unified_symbol(symbol) and symbol == symbol.upper()

    def history_key(self, symbol, timeframe):
        instrument = self.instrument(symbol, timeframe)
        if not self.can_read_local_quotes(instrument):
            return None
        if self.ccxt and instrument.market_id is None:
            return None
        if self.datasource_id == 'binance' and binance_history_symbol(instrument.symbol) is None:
            return None
        return instrument, timeframe

    def history_proof(self, symbol, timeframe, observed_at, refresh=False):
        return HistoryStart(self.sql_bars_cache, self.history_key(symbol, timeframe), observed_at, refresh)

    @staticmethod
    def can_read_local_quotes(instrument):
        return instrument is not None and instrument.series_params != UNVERIFIED_SERIES

    @property
    def source_limit(self):
        return self.local_source_limit if self.online_source is None else self.online_source.history_start

    def observed_day_times(self, symbol, timeframe, date):
        return self.sql_bars_cache.observed_times(self.instrument(symbol, timeframe), timeframe, date)

    def check_source_limit(self, symbol, begin):
        limit = self.source_limit
        if limit is not None and begin < limit:
            error = LTIExceptionBadTimeParameter(f'A very early date for {self.datasource_id}: {begin}')
            request = _ohlcv_request(self, symbol)
            if request is not None:
                request.annotate(error, 'before_source_limit', 'left', 'source_limit', known_start=limit)
            raise error

    def reject_before_history_start(self, proof, symbol, end):
        floor = proof.first
        if floor is not None and end < floor:
            error = LTIExceptionEmptyBarData()
            request = _ohlcv_request(self, symbol)
            if request is not None:
                request.annotate(error, 'no_data', boundary_kind='available_history', known_start=floor)
            raise error

    def validate_local_symbol(self, symbol):
        if self.datasource_id == 'binance':
            from .binance import BinanceSource
            BinanceSource.symbol_decode(symbol)

    def local_history_bounds(self, proof, symbol, timeframe, begin, end, *, days, retained):
        self.validate_local_symbol(symbol)
        if not self.can_read_local_quotes(self.instrument(symbol, timeframe)):
            return UNKNOWN

        def has_bar(label):
            for labels in retained:
                index = np.searchsorted(labels, label)
                if index < len(labels) and labels[index] == label:
                    return True
            date = label.astype('datetime64[D]')
            if date not in days:
                days[date] = self.observed_day_times(symbol, timeframe, date)
            labels = days[date]
            index = np.searchsorted(labels, label)
            return index < len(labels) and labels[index] == label

        return local_bounds(proof.first, begin, end, has_bar)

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
            return result if result.status != 'partial' else UNKNOWN
        first, last = result.first_available_time, result.last_available_time
        if (timeframe.begin_of_tf(first) != first or timeframe.begin_of_tf(last) != last
                or (time_begin is not None and first < time_begin) or last > time_end):
            return UNKNOWN
        return result

    def save_to_cache_verified(self, symbol, timeframe, bar_data, day_date, now=None, *, proof=None):

        if bar_data.is_incomplete_day:
            return False

        if now is None:
            now = _utc_now()

        # if bar_data.is_empty():
        #     return

        if not bar_data.is_entire():
            if (np.datetime64(now, 'D') - day_date).astype(np.int64) < DAYS_WAIT_FOR_ENTIRE:
                return False

        instrument = self.instrument(symbol, timeframe)
        if (self.can_read_local_quotes(instrument) and vars(bar_data).get('cacheable', True)
                and (instrument.market_id is not None or not self.ccxt
                     or not self.online_source.uses_market_catalogue)):
            labels = vars(bar_data).get('source_labels', ())
            source_observed = len(labels) > 0 and np.array_equal(
                labels, strict_times(timeframe, bar_data.time, bar_data.open, bar_data.high,
                                     bar_data.low, bar_data.close, bar_data.volume))
            self.sql_bars_cache.save_day(instrument, timeframe, day_date, bar_data,
                                         source_observed=source_observed, proof=proof)
        return True

    def save_live_day(self, date, day, now, live_days, retry_days, proof=None):
        if proof is None:
            proof = self.history_proof(day.symbol, day.timeframe, now)
            proof.check((day,))
        if self.save_to_cache_verified(day.symbol, day.timeframe, day, date, now, proof=proof):
            live_days[date] = day
            retry_days.pop(date)
            return True
        return False

    def bars_of_day_from_cache(self, symbol, timeframe, day_date):

        instrument = self.instrument(symbol, timeframe)
        if not self.can_read_local_quotes(instrument):
            return None
        bar_data = self.sql_bars_cache.load_day(instrument, timeframe, day_date)

        if bar_data is not None:
            self.count_file_load += 1

        return bar_data

    def bars_online_request_with_grow(self, symbol, timeframe, query_time_start, query_time_end, day_for_grow,
                                      source_read):

        logging.debug(f'bars_online_request_with_grow {symbol} {timeframe!s} {query_time_start} {query_time_end}')
        grow = day_for_grow is not None and day_for_grow.time[0] == query_time_start
        if grow:
            query_time_start = day_for_grow.time[-1]

        bars_data = source_read.run(query_time_start, query_time_end)
        if bars_data is not None:
            self.count_datasource_bars_get += len(bars_data[0])
        source_labels = source_read.observed_times(bars_data, query_time_end)
        if grow:
            old = (day_for_grow.time, day_for_grow.open, day_for_grow.high,
                   day_for_grow.low, day_for_grow.close, day_for_grow.volume)
            if bars_data is None:
                return old, source_labels
            assert day_for_grow.time[-1] == bars_data[0][0]
            return tuple(np.hstack((previous[:-1], bars_data[i])) for i, previous in enumerate(old)), source_labels
        return bars_data, source_labels

    def download_days(self, symbol, timeframe, date_start, date_end, day_for_grow, live_now=None, time_end=None,
                      *, live_days=None, retry_days=None, day_updates=None, proof=None):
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

        if proof is None:
            proof = self.history_proof(symbol, timeframe, now if live_now is None else live_now)
            proof.check()
        floor = proof.first
        if floor is not None:
            query_time_start = max(query_time_start, floor)
            if grid_start is not None and grid_start < floor:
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
        source_read = _SourceRead(self.online_source, request, symbol, timeframe, proof, query_time_end)
        try:
            bars_data, labels = self.bars_online_request_with_grow(symbol, timeframe, query_time_start, request_end,
                                                          day_for_grow, source_read)
        except Exception as error:
            labels = source_read.observed_times(None, min(query_time_end, proof.observed_at))
            if len(labels):
                proof.observe(labels[0])
                try:
                    proof.save(publish=False)
                except sqlite3.Error as cache_error:
                    error.add_note(f'Could not invalidate the cached history start: {cache_error}')
            raise

        labels = labels[labels <= min(query_time_end, proof.observed_at)]
        if len(labels):
            proof.observe(labels[0])

        downloaded_days = []
        ready_to_save = []
        saved = False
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
                source_read.accept_day(day_data, query_time_end)

            left, right = np.searchsorted(labels, (time_start_day, time_end_day))
            day_data.source_labels = np.intersect1d(
                labels[left:right], strict_times(timeframe, day_data.time, day_data.open, day_data.high,
                                     day_data.low, day_data.close, day_data.volume))
            day_data.cacheable = source_read.can_cache_day(
                timeframe.begin_of_tf(time_start_day), timeframe.begin_of_tf(time_end_day - ONE_MILLISECOND))
            market_read = self._active_market(symbol)
            if market_read is not None and not day_data.cacheable:
                market_read.cacheable = False

            accepted = live_days.get(day_date) if live_days is not None else None
            retry = retry_days.get(day_date) if retry_days is not None else None
            previous = accepted if retry is None else retry.day
            if previous is not None:
                day_data = self.merge_live_observations(day_data, previous)
                if request is not None:
                    self.observe_live_day(request, day_data)

            if retry_days is None:
                saved |= self.save_to_cache_verified(symbol, timeframe, day_data, day_date, live_now,
                                                     proof=proof) and day_data.cacheable
                if day_for_grow is not None and day_for_grow.time[0] == query_time_start and day_date == date_start:
                    # Only new observations can certify the mixed day for SQLite.
                    retained = vars(day_for_grow).get('source_labels')
                    if retained is not None:
                        if source_read.has_rows:
                            retained = retained[retained < source_read.start]
                        day_data.source_labels = np.union1d(
                            np.intersect1d(retained, day_data.time), day_data.source_labels)
            elif day_data.cacheable:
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
            saved |= self.save_live_day(date, day, live_now, live_days, retry_days, proof) and day.cacheable

        if not saved and len(labels):
            proof.save(publish=False)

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

    @staticmethod
    def merge_live_observations(day, previous):
        merged = day.merge_live_day(previous)
        replaced = day.time[~np.isnan(day.close)]
        previous_labels = vars(previous).get('source_labels')
        merged.source_labels = day.source_labels
        if previous_labels is not None:
            retained = np.setdiff1d(previous_labels, replaced, assume_unique=True)
            merged.source_labels = np.union1d(day.source_labels, np.intersect1d(merged.time, retained))
        merged.cacheable = day.cacheable and vars(previous).get('cacheable', True)
        return merged

    @staticmethod
    def closed_live_prefix(day, now):
        prefix = day.closed_prefix(now)
        if prefix is not None:
            prefix.source_labels = day.source_labels[day.source_labels <= prefix.end_bar_time]
            prefix.cacheable = day.cacheable
        return prefix

    def stage_live_day(self, date, day, accepted, now, retry_days, day_updates):
        # Accepted gaps before the overlap stay fixed. Gaps introduced by this
        # read remain eligible for retry even when valid quotes follow them.
        first = self.online_source.history_start if accepted is None else accepted.end_bar_time
        start = np.searchsorted(day.time, first)
        missing = day.time[start:][np.isnan(day.close[start:])]
        retry_start = missing[0] if len(missing) else None
        closed = self.closed_live_prefix(day, now) if day.is_incomplete_day else day
        if retry_start is None and day.is_incomplete_day and closed is not None:
            retry_start = closed.end_bar_time

        at_overlap = (date == now.astype('datetime64[D]') - ONE_DAY
                      and day.end_bar_time == day.timeframe.prev_bar_time(now))
        missing_overlap = at_overlap and np.isnan(day.close[-1])
        if missing_overlap and retry_start is None:
            retry_start = day.end_bar_time
        if closed is not None:
            retry_days[date] = _LiveRetry(closed, retry_start)
        day_updates[date] = self.closed_live_prefix(day, now) if missing_overlap and not day.is_incomplete_day else closed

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
                                live_now=None, time_end=None, *, live_days=None, retry_days=None,
                                day_updates=None, proof=None, observed_chunks=None):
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
                                                     day_updates=day_updates, proof=proof)
            except (_MarketChanged, LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound):
                raise
            except Exception as error:
                if request is not None and getattr(error, 'details', None) is None:
                    request.annotate(error, 'read_failed')
                raise
            date_from = date_to + ONE_DAY
            for downloaded_day_data in downloaded_days:
                self.append_series_from_day_data(downloaded_day_data, series)
                if observed_chunks is not None and len(downloaded_day_data.source_labels):
                    observed_chunks.append(downloaded_day_data.source_labels)
                if downloaded_day_data.is_incomplete_day:
                    return True

        return False

    def get_bar_data(self, symbol, timeframe, time_begin, time_end, day_for_grow=None, live_now=None,
                     *, live_days=None, retry_days=None, day_updates=None, retained=()):
        assert time_begin is not None
        assert time_end is not None
        assert live_now is not None or time_begin <= time_end

        if time_begin > time_end:
            return self.assemble_series(symbol, timeframe, ([], [], [], [], [], []), True)

        request = _ohlcv_request(self, symbol)
        self.check_source_limit(symbol, time_begin)
        proof = self.history_proof(symbol, timeframe, live_now if live_now is not None else _utc_now())
        proof.check(() if live_days is None else live_days.values(),
                    () if retry_days is None else (retry.day for retry in retry_days.values()), retained=retained)
        floor = proof.first

        self.reject_before_history_start(proof, symbol, time_end)

        if self.cache_only:
            return self.get_local_bar_data(symbol, timeframe, time_begin, time_end, live_now, floor)

        series = [], [], [], [], [], []
        date_end = time_end.astype('datetime64[D]')
        day_date = self.append_proven_prefix(series, timeframe, time_begin, floor)

        is_live = live_now is not None
        observed_chunks = None if is_live else []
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
                                self.save_live_day(day_date, day_data, live_now, live_days, retry_days, proof)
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
                                                                      retry_days=retry_days,
                                                                      day_updates=day_updates, proof=proof,
                                                                      observed_chunks=observed_chunks)
                assert not last_day_is_incomplete
                start_day_for_download = None

            self.append_series_from_day_data(day_data, series)
            day_date += ONE_DAY

        if start_day_for_download is not None:
            tail_is_incomplete = self.download_days_to_series(symbol, timeframe, start_day_for_download,
                                                              day_date - ONE_DAY, day_for_grow, series,
                                                              live_now, time_end, live_days=live_days,
                                                              retry_days=retry_days, day_updates=day_updates,
                                                              proof=proof, observed_chunks=observed_chunks)
            is_live = is_live or tail_is_incomplete

        if not series[0] and not is_live:
            error = LTIExceptionEmptyBarData()
            if (request is not None and request.clock_time is not None
                    and time_begin > request.clock_time + _MAX_CLIENT_TIME_ERROR_DELTA):
                request.annotate(error, 'after_current_time', 'left', 'current_time',
                                 known_end=request.clock_time)
            raise error

        out = self.assemble_series(symbol, timeframe, series, is_live)
        if observed_chunks:
            out.source_labels = np.concatenate(observed_chunks)
        return out

    def get_local_bar_data(self, symbol, timeframe, begin, end, live_now, floor):
        series = [], [], [], [], [], []
        day = self.append_proven_prefix(series, timeframe, begin, floor)
        last_day = end.astype('datetime64[D]')
        while day <= last_day:
            data = self.bars_of_day_from_cache(symbol, timeframe, day)
            if data is None:
                error = LTIExceptionCacheMiss(symbol, timeframe, day)
                request = _ohlcv_request(self, symbol)
                if request is not None:
                    request.annotate(error, 'cache_miss')
                raise error
            self.append_series_from_day_data(data, series)
            day += ONE_DAY

        return self.assemble_series(symbol, timeframe, series, live_now is not None)

    @staticmethod
    def append_proven_prefix(series, timeframe, begin, floor):
        start = begin.astype('datetime64[D]')
        if floor is None or floor <= begin:
            return start

        first_data_day = floor.astype('datetime64[D]')
        if first_data_day > start:
            # Preserve the requested grid and gap policy without reading or writing absent days.
            times = np.arange(start.astype(TIME_TYPE), first_data_day.astype(TIME_TYPE), timeframe.timedelta64())
            series[0].append(times)
            for column in series[1:5]:
                column.append(np.full(len(times), UNKNOWN_PRICE, dtype=PRICE_TYPE))
            series[5].append(np.zeros(len(times), dtype=VOLUME_TYPE))
        return first_data_day

    def assemble_series(self, symbol, timeframe, series, is_live):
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
