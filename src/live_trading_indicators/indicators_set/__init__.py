import logging
import logging.config
import importlib
import sqlite3
from hashlib import sha256
from types import ModuleType
from enum import Enum
from abc import ABC, abstractmethod
from ..config import config_load, get_logging_config
from ..cast_input_params import *
from ..exceptions import *
from ..exceptions import _OHLCVRequest, _active_ohlcv_request, _ohlcv_request
from ..timeframe import *
from .. import datasources
from ..indicator_data import OHLCV_data
from ..constants import PRICE_TYPE, VOLUME_TYPE, TIME_TYPE, TIME_UNITS_IN_ONE_SECOND, ONE_DAY, ONE_MILLISECOND
from ..period_validation import check_declared_windows
from ..datasources.history_bounds import EMPTY, MILLISECOND, UNKNOWN, known
from ..datasources.history_start import active_history_start, alias_market_context, quote_parameters_are_ambiguous
from ..datasources.instrument import Instrument, active_market_read
from ..datasources.online_source import _MarketChanged
from ..history_bounds import HistoryBounds

logger = logging.getLogger(__name__)

_OFFLINE_DATASOURCE_ID = 'pandas'

_OFFLINE_REQUIRED_COLUMNS = ('time', 'open', 'high', 'low', 'close', 'volume')


_UTC = dt.timezone.utc


def _history_bounds_now():
    # The timezone is bound at import so a frozen clock can replace the module `dt` alias
    # while every read stays explicitly UTC.
    return np.datetime64(dt.datetime.now(_UTC).replace(tzinfo=None), TIME_TYPE_UNIT)


class IndicatorsMode(Enum):
    fixed = 1
    live = 2
    flex = 3
    offline = 4


class Indicators:
    """
    Pool af indicators.

    Indicators(datasource, date_begin, date_end, **config_mod)

        datasource:
            Source of trading quotes. The name of the module from datasources or the module itself.
            A module of a built-in adapter is identified by its registered short name, so passing
            the binance module equals the 'binance' string. A third-party module is identified by
            its full import name and must provide get_source(config, datasource_id, exchange_params).
            The built-in ccxt adapter is parametrized by an exchange, so only its string form
            (for example 'ccxt.bybit') is a valid datasource.

        date_begin, date_end:
            Start and end dates of the indicator calculation interval. Dates are set inclusive.
            Dates can be set as date, datetime, datetime64, string ISO 8601, or as an integer of the form YYYYMMDD.
            A DataFrame datasource defines the working period by itself; setting these dates for it
            is a parameter error.

        config_mod:
            Configuration modification.
    """

    def __init__(self, datasource, time_begin=None, time_end=None, with_incomplete_bar=False, symbol=None,
                 exchange_params=None,
                 **config_mod):

        self.config = config_load()
        self.config.update(config_mod)
        self._cache_only = self.config['cache_only']

        self.indicators = {}
        self.cache = {}
        self._live_days = {}

        self.with_incomplete_bar = with_incomplete_bar

        self.offline_timeframe = None
        self.offline_symbol = symbol
        self.time_begin = None
        self.time_end = None
        self.source_data = None
        self.indicators_mode = None
        self.datasource_id = None
        self.datasource_name = None
        self.custom_indicators = self.config.get('custom_indicators')

        self.init_log()

        datasource_type = type(datasource)
        if datasource_type == str:

            try:
                datasource_module = importlib.import_module(f'..datasources.{datasource.split(".")[0]}', __package__)
            except ModuleNotFoundError as error:
                raise LTIExceptionBadDatasource(datasource, error.name) from error

            self.init_online_source(datasource_module, datasource, exchange_params, time_begin, time_end)

        elif isinstance(datasource, ModuleType):
            self.init_online_source(datasource, self._module_datasource_id(datasource), exchange_params,
                                    time_begin, time_end)
        elif datasource_type.__name__ == 'DataFrame':
            self.init_offline_source(datasource, time_begin, time_end, with_incomplete_bar)
        else:
            raise LTIExceptionBadDatasource(datasource)

        self._history_time_begin = self.time_begin
        self._history_time_end = self.time_end

    @staticmethod
    def _module_datasource_id(datasource_module):
        """Return the persistent datasource id of a module: built-in short name or full import name."""

        module_name = getattr(datasource_module, '__name__', None)
        if not isinstance(module_name, str) or not module_name:
            raise LTIExceptionBadDatasource(datasource_module)

        builtin_prefix = f'{datasources.__name__}.'
        short_name = module_name[len(builtin_prefix):] if module_name.startswith(builtin_prefix) else None
        if short_name is not None and (not short_name or '.' in short_name):
            raise LTIExceptionBadDatasource(module_name)

        if not callable(getattr(datasource_module, 'get_source', None)):
            if module_name in ('ccxt', f'{builtin_prefix}ccxt'):
                raise LTIExceptionBadDatasource(
                    f'{module_name} is a ccxt module without an exchange; '
                    'pass a datasource string like "ccxt.bybit"')
            raise LTIExceptionBadDatasource(
                f'{module_name} is not a datasource module: '
                'it has no get_source(config, datasource_id, exchange_params)')

        if short_name == 'ccxt':
            raise LTIExceptionBadDatasource(
                f'{module_name} is the built-in ccxt module without an exchange; '
                'pass a datasource string like "ccxt.bybit"')

        return short_name if short_name is not None else module_name

    def init_offline_source(self, datasource, time_begin, time_end, with_incomplete_bar):

        for parameter_name, parameter_value in (('time_begin', time_begin), ('time_end', time_end)):
            if parameter_value is not None:
                raise LTIExceptionBadParameterValue(
                    f'{parameter_name} cannot be set for a dataframe datasource: '
                    'the table defines the working period')

        if with_incomplete_bar:
            raise LTIExceptionBadParameterValue(
                'with_incomplete_bar cannot be set for a dataframe datasource: '
                'the table defines the working period')

        not_found_columns = set(_OFFLINE_REQUIRED_COLUMNS) - set(datasource.columns)
        if not_found_columns:
            raise LTIExceptionBadOfflineDataSource(
                f'columns not found: {not_found_columns}'
            )

        if len(datasource) < 2:
            raise LTIExceptionBadOfflineDataSource(
                f'too little data: {len(datasource)} time marks, '
                'at least two rows are required to determine the timeframe'
            )

        try:
            time_series = datasource.time.to_numpy(dtype=TIME_TYPE, copy=True)
        except (TypeError, ValueError, OverflowError) as error:
            raise LTIExceptionBadOfflineDataSource(f'cannot read the time marks from the time column: {error}') \
                from error

        if time_series.ndim != 1:
            raise LTIExceptionBadOfflineDataSource('time marks must come from one time column')

        if np.isnat(time_series[0]) or np.isnat(time_series[1]):
            raise LTIExceptionBadOfflineDataSource(
                f'no suitable pair of time marks to determine the timeframe: {time_series[0]} and {time_series[1]}'
            )

        try:
            self.offline_timeframe = Timeframe.cast(int((time_series[1] - time_series[0]).astype(np.int64)))
        except LTIExceptionBadTimeframeValue as error:
            raise LTIExceptionBadOfflineDataSource(
                f'no suitable pair of time marks to determine the timeframe: {time_series[0]} and {time_series[1]}'
            ) from error

        self.time_begin = time_series[0]
        self.time_end = Timeframe.begin_of_tf(self.offline_timeframe, time_series[-1])

        self.datasource_id = _OFFLINE_DATASOURCE_ID
        self.source_data = OHLCV_data({
            'symbol': self.offline_symbol,
            'timeframe': self.offline_timeframe,
            'source': self.datasource_id,
            'time': time_series,
            'open': datasource.open.to_numpy(dtype=PRICE_TYPE, copy=True),
            'high': datasource.high.to_numpy(dtype=PRICE_TYPE, copy=True),
            'low': datasource.low.to_numpy(dtype=PRICE_TYPE, copy=True),
            'close': datasource.close.to_numpy(dtype=PRICE_TYPE, copy=True),
            'volume': datasource.volume.to_numpy(dtype=VOLUME_TYPE, copy=True)
        })

        self.check_bar_data(self.source_data)

        real = (np.isfinite(self.source_data.close) & (self.source_data.close > 0)
                & np.isfinite(self.source_data.open) & np.isfinite(self.source_data.high)
                & np.isfinite(self.source_data.low) & np.isfinite(self.source_data.volume)
                & (self.source_data.low > 0) & (self.source_data.volume >= 0)
                & (self.source_data.high >= np.maximum(self.source_data.open, self.source_data.close))
                & (self.source_data.low <= np.minimum(self.source_data.open, self.source_data.close)))
        times = time_series[real & ~np.isnat(time_series)]
        self._offline_history_bounds = known(times.min(), times.max()) if len(times) else EMPTY

        if self.config['restore_empty_bars']:
            self.source_data.restore_bar_data()

        self.source_data.read_only = True

        self.indicators_mode = IndicatorsMode.offline

    def init_online_source(self, datasource_module, datasource_id, exchange_params, time_begin, time_end):

        self.datasource_id = datasource_id
        local = self._cache_only
        builtin = datasource_module.__name__.startswith(f'{datasources.__name__}.')
        ambiguous = quote_parameters_are_ambiguous(datasource_id, exchange_params, builtin=builtin)
        online_source = None if local else datasource_module.get_source(self.config, datasource_id, exchange_params)
        self.datasource_name = datasource_id if local else online_source.datasource_name()
        self.source_data = datasources.SourceData(online_source, datasource_id, self.config)
        ccxt_source = builtin and datasource_id.startswith('ccxt.')
        self.source_data.ccxt = ccxt_source
        if ccxt_source:
            self.source_data.alias_context = alias_market_context(exchange_params or {}, source=datasource_id)
            self.source_data.exchange_params = dict(exchange_params or {})
        self.source_data.sql_bars_cache.exact_symbols = not builtin
        self.source_data.sql_bars_cache.ccxt_symbols = ccxt_source
        self.source_data.ambiguous_parameters = ambiguous
        self.source_data.quote_identity_known = builtin or not (
            datasource_id == 'binance' or datasource_id.startswith('ccxt.'))
        if local and builtin:
            source_limit = getattr(datasource_module, 'HISTORY_START', None)
            if source_limit is not None:
                self.source_data.local_source_limit = np.datetime64(source_limit, TIME_TYPE_UNIT)

        self.time_begin = cast_time(time_begin)
        self.time_end = cast_time(time_end, True)

        if self.time_begin is not None:
            if self.time_end is not None:

                if self.time_begin > self.time_end:
                    raise LTIExceptionTimeBeginLaterTimeEnd(self.time_begin, self.time_end)

                self.indicators_mode = IndicatorsMode.fixed

            else:
                self.indicators_mode = IndicatorsMode.live
        else:
            if self.time_end is None:
                self.indicators_mode = IndicatorsMode.flex
            else:
                raise LTIExceptionBadTimeParameter(self.time_begin)

    def history_bounds(self, symbol, timeframe, *, cache_only=False, refresh=False):
        """Return proven opening times for the constructor's original interval.

        A cache-only call may return a single proven edge. Refresh requires
        an online pool and bypasses any previously stored start.
        """
        local = self._cache_only or cache_only
        if local and refresh:
            raise LTIExceptionBadParameterValue('cache_only and refresh cannot be combined')

        timeframe = Timeframe.cast(timeframe)
        if not isinstance(symbol, str) or not symbol.strip():
            raise LTIExceptionBadParameterValue('Expected a nonempty symbol string')
        if self.indicators_mode == IndicatorsMode.offline:
            if self.offline_symbol is not None and symbol != self.offline_symbol:
                raise LTIExceptionSymbolNotFound(symbol)
            if timeframe != self.offline_timeframe:
                raise LTIExceptionBadTimeframeValue(timeframe)
            return self._offline_history_bounds

        observed_at = _history_bounds_now()
        begin, end = self._history_time_begin, self._history_time_end
        if self.indicators_mode == IndicatorsMode.live and begin > observed_at:
            raise LTIExceptionBadTimeParameter('Time begin later of the now time')

        observation_end = observed_at if self.with_incomplete_bar else timeframe.begin_of_tf(observed_at) - MILLISECOND
        selected_end = observation_end if end is None else min(end, observation_end)
        synthetic = timeframe.is_calendar or timeframe > Timeframe.t1d
        source_tf = Timeframe.t1d if synthetic else timeframe

        read = None
        adapter = self.source_data.online_source
        if local or not self.source_data.ccxt or (adapter.uses_market_catalogue and adapter.exchange.markets):
            read = self.source_data.market_read(symbol, local=local, bounds=True)
        else:
            self.source_data.validate_exchange_params()
        if local and read.instrument is None:
            return UNKNOWN

        token = active_market_read.set(read)
        try:
            return self._online_history_bounds(symbol, source_tf, timeframe, begin, end, selected_end,
                                               observed_at, synthetic, local, refresh, read)
        finally:
            active_market_read.reset(token)

    def _online_history_bounds(self, symbol, source_tf, timeframe, begin, end, selected_end,
                               observed_at, synthetic, local, refresh, read):
        resolved = symbol if read is None else read.symbol
        proof = self.source_data.history_proof(resolved, source_tf, observed_at, refresh)
        if proof.key is not None:
            self._check_history_proof(proof, resolved, source_tf, invalidate=local)
        if begin is not None and timeframe.begin_of_tf(begin) > timeframe.begin_of_tf(selected_end):
            if not local:
                proof.save(publish=False)
            return EMPTY

        if local:
            symbol = resolved
            days = {}
            retained = tuple(self._retained_source_labels(symbol, source_tf))
            if self.indicators_mode == IndicatorsMode.live:
                accepted, _ = self._live_days.get(self._live_key(symbol, source_tf), ({}, {}))
                retained += tuple(vars(day)['source_labels'] for day in accepted.values()
                                  if day is not None and 'source_labels' in vars(day))

            def query(left, right):
                return self.source_data.local_history_bounds(proof, symbol, source_tf, left, right,
                                                             days=days, retained=retained)

            if synthetic:
                if self.indicators_mode == IndicatorsMode.live:
                    return self._local_live_synthetic_bounds(proof, symbol, timeframe, begin, selected_end, retained)
                return self._local_synthetic_history_bounds(query, timeframe, begin, selected_end)
            return self._query_history_bounds(query, timeframe, begin, end, selected_end, synthetic)

        def query(left, right):
            return self.source_data.history_bounds(symbol, source_tf, left, right,
                                                   observed_at=observed_at, series=timeframe)

        token = active_history_start.set((self.source_data.online_source, symbol, source_tf, proof))
        try:
            result = self._query_history_bounds(query, timeframe, begin, end, selected_end, synthetic)
        except Exception as error:
            try:
                proof.save(publish=False)
            except sqlite3.Error as cache_error:
                error.add_note(f'Could not invalidate the cached history start: {cache_error}')
            raise
        finally:
            active_history_start.reset(token)
        proof.save()
        return UNKNOWN if proof.contradicted else result

    def _check_history_proof(self, proof, symbol, timeframe, *, invalidate=True):
        accepted, retry = self._live_days.get(self._live_key(symbol, timeframe), ({}, {}))
        proof.check(accepted.values(), (state.day for state in retry.values()),
                    retained=self._retained_source_labels(symbol, timeframe), invalidate=invalidate)

    def _retained_source_labels(self, symbol, timeframe):
        instrument, timeframe = self._live_key(symbol, timeframe)
        for key, result in self.cache.items():
            if key[:3] == ('OHLCV', instrument, timeframe) and 'source_labels' in vars(result):
                yield result.source_labels

    def _live_key(self, symbol, timeframe):
        return self.source_data.instrument(symbol, timeframe), timeframe

    def _local_live_synthetic_bounds(self, proof, symbol, timeframe, begin, end, retained):
        self.source_data.validate_local_symbol(symbol)
        if not self.source_data.can_read_local_quotes(self.source_data.instrument(symbol, Timeframe.t1d)):
            return UNKNOWN
        floor = proof.first
        limit = self.source_data.source_limit
        if (floor is not None and floor > end) or (limit is not None and limit > end):
            return EMPTY

        first = timeframe.begin_of_tf(begin)
        if floor is not None:
            first = max(first, timeframe.begin_of_tf(floor))
        if limit is not None:
            first = max(first, timeframe.begin_of_tf(limit))
        last = timeframe.begin_of_tf(end)

        def period_exists(label):
            left = label if limit is None else max(label, limit)
            right = min(end, timeframe.next_bar_time(label) - ONE_MILLISECOND)
            if floor is not None and left <= floor <= right:
                return True
            for labels in retained:
                index = np.searchsorted(labels, left)
                if index < len(labels) and labels[index] <= right:
                    return True
            key = self._live_key(symbol, Timeframe.t1d)
            return self.source_data.sql_bars_cache.first_observation(key, left, right) is not None

        if first > last:
            return EMPTY
        left_proven = period_exists(first)
        right_proven = left_proven if first == last else period_exists(last)
        if left_proven and right_proven:
            return known(first, last)
        if left_proven or right_proven:
            return HistoryBounds('partial', first if left_proven else None, last if right_proven else None)
        return UNKNOWN

    def _query_history_bounds(self, query, timeframe, begin, end, selected_end, synthetic):
        if not synthetic:
            return query(None if begin is None else timeframe.begin_of_tf(begin),
                         timeframe.begin_of_tf(selected_end))
        if end is None:
            bounds = query(None if begin is None else timeframe.begin_of_tf(begin),
                           Timeframe.t1d.begin_of_tf(selected_end))
            if bounds.status != 'known':
                return bounds
            if self.indicators_mode == IndicatorsMode.live:
                return known(timeframe.begin_of_tf(bounds.first_available_time),
                             timeframe.begin_of_tf(bounds.last_available_time))
            return self._fixed_synthetic_history_bounds(
                query, timeframe, bounds.first_available_time, bounds.last_available_time)

        return self._fixed_synthetic_history_bounds(query, timeframe, Timeframe.t1d.begin_of_tf(begin),
                                                    Timeframe.t1d.begin_of_tf(selected_end))

    @staticmethod
    def _local_synthetic_history_bounds(query, timeframe, begin, end):
        right = Timeframe.t1d.begin_of_tf(end)
        left = None if begin is None else timeframe.begin_of_tf(begin)
        if begin is not None and left < Timeframe.t1d.begin_of_tf(begin):
            left = timeframe.next_bar_time(left)

        last_period = timeframe.begin_of_tf(right)
        if timeframe.next_bar_time(last_period) - ONE_DAY > right:
            right = last_period - ONE_DAY
        if left is not None and left > right:
            return EMPTY

        daily = query(left, right)
        first, last = daily.first_available_time, daily.last_available_time
        if first is not None:
            label = timeframe.begin_of_tf(first)
            if label < first:
                label = timeframe.next_bar_time(label)
            final_day = timeframe.next_bar_time(label) - ONE_DAY
            if final_day > right:
                return EMPTY
            first = label if query(label, final_day) == known(label, final_day) else None
        if last is not None:
            label = timeframe.begin_of_tf(last)
            last = label if query(label, last) == known(label, last) else None

        if first is not None and last is not None:
            return known(first, last)
        if first is not None or last is not None:
            return HistoryBounds('partial', first, last)
        return daily if daily.status == 'empty' else UNKNOWN

    @staticmethod
    def _fixed_synthetic_history_bounds(query, timeframe, begin, end):
        # Fixed OHLCV aggregates require the first and last daily openings of a
        # period. Inspect only candidate edge periods, with a fixed retry bound.
        for _ in range(4):
            if begin > end:
                return EMPTY
            daily = query(begin, end)
            if daily.status != 'known':
                return daily

            first = timeframe.begin_of_tf(daily.first_available_time)
            last = timeframe.begin_of_tf(daily.last_available_time)
            eligible = {}
            for label in dict.fromkeys((first, last)):
                final_day = timeframe.next_bar_time(label) - ONE_DAY
                if label < daily.first_available_time or final_day > daily.last_available_time:
                    eligible[label] = False
                    continue
                if label == daily.first_available_time and final_day == daily.last_available_time:
                    eligible[label] = True
                    continue
                edge = query(label, final_day)
                if edge.status == 'unknown':
                    return UNKNOWN
                eligible[label] = edge == known(label, final_day)

            if eligible[first] and eligible[last]:
                return known(first, last)
            begin = begin if eligible[first] else timeframe.next_bar_time(first)
            end = end if eligible[last] else last - ONE_DAY

        return EMPTY if begin > end else UNKNOWN

    def range_bars(self, symbol, range_size, timeframe_low='1m', start=None):
        """Create a derived Range Bars source over the closed candles of the chosen timeframe.

        range_size is mandatory: a positive finite number in the price units of the
        instrument. timeframe_low selects the source candles (default '1m'). The
        construction start is fixed once: the constructor time_begin (live included),
        the first row of an offline table, or the explicit start in flex mode. The
        returned series provides the indicator protocol (OHLCV(), SMA(period=20), ...)
        on the produced rows; see docs/tasks/range-bars.md.
        """
        from ..range_bars import RangeBarsSeries
        return RangeBarsSeries(self, symbol, range_size, timeframe_low, start)

    def init_log(self):
        logging.config.dictConfig(get_logging_config(self.config))

    def __del__(self):
        # A partially built object must not mask the original constructor error:
        # touch the instance dict directly, never the __getattr__ indicator lookup.
        if 'source_data' in self.__dict__:
            del self.source_data
        self.indicators = None

    def __str__(self):

        str_time_begin = self.time_begin if self.time_begin is None else self.time_begin.astype("datetime64[m]")
        str_time_end = self.time_begin if self.time_end is None else self.time_end.astype("datetime64[m]")

        str_list = [f'<Indicators> source: {self.datasource_name}',
                    f'work period = {str_time_begin} : {str_time_end}']

        return '\n'.join(str_list)

    def __repr__(self):
        return self.__str__()

    def check_call_time_intervals_fixed(self, time_begin, time_end):

        if time_begin is None:
            time_begin = self.time_begin

        if time_end is None:
            time_end = self.time_end

        return time_begin, time_end

    def check_call_time_intervals_flex(self, time_begin, time_end):

        if time_begin is None:
            raise LTIExceptionBadTimeParameter('No time begin')

        if time_end is None:
            raise LTIExceptionBadTimeParameter('No time end')

        if time_begin > time_end:
            raise LTIExceptionTimeBeginLaterTimeEnd(time_begin, time_end)

        if self.time_begin is None or self.time_begin > time_begin:
            self.time_begin = time_begin

        if self.time_end is None or self.time_end < time_end:
            self.time_end = time_end

        return time_begin, time_end

    def check_call_time_intervals_live(self, time_begin, time_end, timeframe):

        if time_begin is None:
            time_begin = self.time_begin

        if time_end is not None:
            raise LTIExceptionBadTimeParameter('Time end cannot be set in live mode')

        now = _history_bounds_now()
        if time_begin > now:
            error = LTIExceptionBadTimeParameter('Time begin later of the now time')
            request = _active_ohlcv_request.get()
            if request is not None and request.indicators is self and request.timeframe == timeframe:
                request.end = now if self.with_incomplete_bar else timeframe.begin_of_tf(now) - ONE_MILLISECOND
                request.annotate(error, 'after_current_time', 'left', 'current_time', known_end=now)
            raise error

        self.time_end = now
        return time_begin, self.live_time_end(timeframe)

    def live_time_end(self, timeframe):
        if self.with_incomplete_bar:
            return self.time_end
        return timeframe.begin_of_tf(self.time_end) - ONE_MILLISECOND

    def check_call_time_intervals(self, time_begin, time_end, timeframe):

        if self.indicators_mode == IndicatorsMode.fixed:
            return self.check_call_time_intervals_fixed(time_begin, time_end)
        if self.indicators_mode == IndicatorsMode.flex:
            return self.check_call_time_intervals_flex(time_begin, time_end)
        if self.indicators_mode == IndicatorsMode.live:
            return self.check_call_time_intervals_live(time_begin, time_end, timeframe)
        if self.indicators_mode == IndicatorsMode.offline:
            return self.check_call_time_intervals_fixed(time_begin, time_end)

        raise NotImplementedError(self.indicators_mode)

    def __getattr__(self, item):
        # Python looks up special methods such as __deepcopy__ on instances that support the
        # copy protocol; such names are method probes, never indicator requests.
        if item.startswith('__') and item.endswith('__') and len(item) > 4:
            raise AttributeError(f'{type(self).__name__} object has no attribute {item!r}')
        return self.get_indicator(item)

    def get_indicator(self, indicator_name):

        indicator_proxy = self.indicators.get(indicator_name)
        if indicator_proxy is None:

            if self.indicators_mode == IndicatorsMode.offline:
                indicator_proxy = IndicatorProxyOffline(indicator_name, self)
            else:
                indicator_proxy = IndicatorProxyOnline(indicator_name, self)

            self.indicators[indicator_name] = indicator_proxy

        return indicator_proxy

    def _indicator_identity(self, symbols, timeframe=None):
        if self.indicators_mode == IndicatorsMode.offline:
            return Instrument(self.datasource_id, self.offline_symbol if self.offline_symbol is not None else '')
        if timeframe is not None and (timeframe.is_calendar or timeframe > Timeframe.t1d):
            timeframe = Timeframe.t1d
        instrument = self.source_data.instrument(symbols, timeframe)
        if self.source_data.can_read_local_quotes(instrument):
            return instrument
        if instrument is not None and not self._cache_only:
            # Ordinary OHLCV may be repeated within this pool for an override
            # that cannot use shared quotes. Keep those outputs private to
            # the request settings and keep raw parameter values out of keys.
            adapter = self.source_data.online_source
            if self.source_data.ccxt and adapter.uses_market_catalogue:
                settings = repr((adapter.exchange_params, adapter.private_candle_context())).encode()
                return instrument, sha256(settings).digest()
            return instrument

    def _out_identity(self, indicator, symbols, timeframe, kwargs):
        if indicator == 'VolumeClusters':
            lower = self._indicator_identity(symbols, Timeframe.cast(kwargs.get('timeframe_low', '1m')))
            if not isinstance(lower, Instrument):
                return None
        return self._indicator_identity(symbols, timeframe)

    def get_out_from_cache(self, indicator, symbols, timeframe, kwargs):
        instrument = self._out_identity(indicator, symbols, timeframe, kwargs)
        if instrument is not None:
            return self.cache.get(self.key_from_args(indicator, instrument, timeframe, kwargs))

    def put_out_to_cache(self, indicator, symbols, timeframe, kwargs, out):
        read = None if self.indicators_mode == IndicatorsMode.offline else self.source_data._active_market(symbols)
        if read is not None and not read.cacheable:
            return
        instrument = self._out_identity(indicator, symbols, timeframe, kwargs)
        if instrument is not None:
            key = self.key_from_args(indicator, instrument, timeframe, kwargs)
            self.cache[key] = out

    def get_indicator_out_valid(self, indicator_name, symbols, timeframe, indicator_kwargs, time_begin, time_end):

        if time_begin < self.time_begin:
            return None, None

        out = self.get_out_from_cache(indicator_name, symbols, timeframe, indicator_kwargs)

        if out is None:
            return None, None

        if self.indicators_mode == IndicatorsMode.live:
            if not len(out):
                return None, None
            # A closed label can still change when its quote arrives late.
            return None, self._cached_growth_input(out, indicator_name, symbols, timeframe, indicator_kwargs)

        if out.first_bar_time > timeframe.begin_of_tf(self.time_begin):
            return None, None

        if timeframe.next_bar_time(out.end_bar_time) <= time_end:
            return None, self._cached_growth_input(out, indicator_name, symbols, timeframe, indicator_kwargs)

        return out, None

    def _cached_growth_input(self, out, indicator, symbols, timeframe, kwargs):
        # Unverified requests can reuse an answer within its window. Incremental
        # growth needs a verified page boundary on the requested time grid.
        if not isinstance(self._out_identity(indicator, symbols, timeframe, kwargs), tuple):
            return out

    def get_indicator_out_cached(self, indicator_name, indicator_module, symbols, timeframe, indicator_kwargs,
                                 time_begin, time_end):

        if self.indicators_mode == IndicatorsMode.live and indicator_name == 'OHLCV':
            # Refresh source candles before slicing the public result.
            out = indicator_module.get_indicator_out(self, symbols, timeframe, None, **indicator_kwargs)
            return out[time_begin: timeframe.next_bar_time(time_end)]

        out_valid, out_for_grow = self.get_indicator_out_valid(indicator_name, symbols, timeframe,
                                                               indicator_kwargs, time_begin, time_end)
        if out_valid is None:
            out_valid = indicator_module.get_indicator_out(self, symbols, timeframe, out_for_grow, **indicator_kwargs)
            self.put_out_to_cache(indicator_name, symbols, timeframe, indicator_kwargs, out_valid)

        time_begin_slice = time_begin
        if self.indicators_mode != IndicatorsMode.live and self.indicators_mode != IndicatorsMode.offline:
            time_begin_slice = self._coverage_start(indicator_name, symbols, timeframe, time_begin, time_end,
                                                    out_valid.time[0], out_valid.time[-1])

        return out_valid[time_begin_slice: timeframe.next_bar_time(time_end)]

    def _coverage_start(self, indicator_name, symbols, timeframe, begin, end, first, last):
        native = not timeframe.is_calendar and timeframe <= Timeframe.t1d
        if timeframe.next_bar_time(last) < end and (native or last < timeframe.prev_bar_time(end)):
            raise self._coverage_period_error(indicator_name, symbols, timeframe, 'right')
        if begin < first:
            if native or timeframe.next_bar_time(begin) < first:
                raise self._coverage_period_error(indicator_name, symbols, timeframe, 'left')
            return timeframe.next_bar_time(begin)
        return begin

    def _check_fixed_ohlcv_window(self, symbol, timeframe, source_tf, begin, end):
        first = self.time_begin.astype('datetime64[D]').astype(TIME_TYPE)
        stop = (self.time_end.astype('datetime64[D]') + ONE_DAY).astype(TIME_TYPE)
        if timeframe == source_tf:
            last = stop - timeframe.timedelta64()
        else:
            aligned = timeframe.begin_of_tf(first)
            first = aligned if aligned == first else timeframe.next_bar_time(aligned)
            last = timeframe.prev_bar_time(stop)
        self._coverage_start('OHLCV', symbol, timeframe, begin, end, first, last)

    def _coverage_period_error(self, indicator_name, symbol, timeframe, side):
        error = LTIExceptionOutOfThePeriod()
        request = _ohlcv_request(self, symbol)
        if request is None or indicator_name != 'OHLCV':
            return error

        if self.indicators_mode == IndicatorsMode.fixed:
            outside_left = request.start < self.time_begin
            outside_right = request.end > self.time_end
            if (side == 'left' and outside_left) or (side == 'right' and outside_right):
                return request.annotate(error, 'outside_work_period',
                                        'both' if outside_left and outside_right else side, 'work_period',
                                        self.time_begin, self.time_end)

        if side == 'right':
            now = request.clock_time
            if now is None:
                now = _history_bounds_now()
            if timeframe.begin_of_tf(request.end) > now + datasources._MAX_CLIENT_TIME_ERROR_DELTA:
                return request.annotate(error, 'after_current_time', 'right', 'current_time', known_end=now)

        side = side if timeframe == request.timeframe else None
        return request.coverage_error(error, side)

    def get_indicator_out(self, indicator_name, indicator_module, symbols, timeframe, indicator_kwargs, time_begin,
                          time_end):

        use_time_begin, use_time_end = self.check_call_time_intervals(time_begin, time_end, timeframe)
        request = _ohlcv_request(self, symbols)
        if request is not None and indicator_name == 'OHLCV' and request.timeframe == timeframe:
            request.start, request.end = use_time_begin, use_time_end

        if self.indicators_mode == IndicatorsMode.offline:
            return self.get_indicator_out_raw(indicator_name, indicator_module, symbols, timeframe, indicator_kwargs,
                                              use_time_begin, use_time_end)

        check_declared_windows(indicator_module, indicator_kwargs)

        def read(symbol):
            return self._read_indicator(indicator_name, indicator_module, symbol, timeframe, indicator_kwargs,
                                        use_time_begin, use_time_end, request)

        return self._with_instrument(symbols, read, request)

    def _with_instrument(self, symbol, operation, request=None):
        current = active_market_read.get()
        if current is not None and current.matches(self.source_data, symbol):
            return operation(current.symbol)
        market_read = self.source_data.market_read(symbol, local=self._cache_only, allow_legacy=True)
        token = active_market_read.set(market_read)
        try:
            try:
                return operation(market_read.symbol)
            except _MarketChanged:
                # The adapter stopped before sending a candle request. Plan
                # again without using the earlier series' prefix or state.
                if request is not None:
                    request.clear_observations()
                return operation(market_read.symbol)
        finally:
            active_market_read.reset(token)

    def _read_indicator(self, indicator_name, indicator_module, symbol, timeframe, indicator_kwargs, begin, end,
                        request):
        if request is not None:
            request.symbol = symbol
            if indicator_name == 'OHLCV' and request.timeframe == timeframe:
                source_tf = Timeframe.t1d if timeframe.is_calendar or timeframe > Timeframe.t1d else timeframe
                proof = self.source_data.history_proof(symbol, source_tf, _history_bounds_now())
                right = source_tf.begin_of_tf(end)
                if proof.first is not None:
                    self._check_history_proof(proof, symbol, source_tf)
                    if proof.first is not None and right < proof.first:
                        if self.indicators_mode == IndicatorsMode.fixed:
                            self._check_fixed_ohlcv_window(symbol, timeframe, source_tf, begin, end)
                        if self.indicators_mode != IndicatorsMode.live:
                            self.source_data.check_source_limit(symbol, self.time_begin.astype('datetime64[D]'))
                        self.source_data.reject_before_history_start(proof, symbol, right)

        return self.get_indicator_out_raw(indicator_name, indicator_module, symbol, timeframe, indicator_kwargs,
                                          begin, end)

    def get_indicator_out_raw(self, indicator_name, indicator_module, symbols, timeframe, indicator_kwargs, time_begin,
                          time_end):

        # The declared bar-count windows are refused below 1 before the cache lookup,
        # the first quote of any dependency and the first line of the calculation.
        check_declared_windows(indicator_module, indicator_kwargs)

        no_cached = hasattr(indicator_module, 'no_cached') and indicator_module.no_cached

        if no_cached:
            out = indicator_module.get_indicator_out(self, symbols, timeframe, time_begin, time_end,
                                                     **indicator_kwargs)
        else:
            out = self.get_indicator_out_cached(indicator_name, indicator_module, symbols, timeframe, indicator_kwargs,
                                                time_begin, time_end)

        return out

    def reset(self, timeframe=None):

        if timeframe is None:
            self.cache = {}
            self._live_days.clear()
            return

        timeframe = Timeframe.cast(timeframe)
        for key in tuple(self.cache.keys()):
            key_timeframe = key[2]
            assert isinstance(key_timeframe, Timeframe)
            if key_timeframe == timeframe:
                self.cache.pop(key)

        source_timeframe = timeframe
        if timeframe.is_calendar or timeframe.value > TIME_UNITS_IN_ONE_DAY:
            source_timeframe = Timeframe.t1d
        for key in tuple(self._live_days):
            if key[1] == source_timeframe:
                self._live_days.pop(key)

    @staticmethod
    def key_from_args(indicator, instrument, timeframe, kwargs):
        return indicator, instrument, timeframe, tuple(kwargs.items())

    def get_bar_data(self, symbol, timeframe, bar_for_grow=None):

        if self.indicators_mode == IndicatorsMode.offline:
            return self.get_bar_data_offline()  # from pandas

        return self.get_bar_data_online(symbol, timeframe, bar_for_grow)

    def get_bar_data_offline(self):
        return self.source_data

    def get_bar_data_online(self, symbol, timeframe, bar_for_grow, *, restore_empty_bars=True):

        if self.indicators_mode == IndicatorsMode.live:
            return self.get_bar_data_live(symbol, timeframe, timeframe, restore_empty_bars=restore_empty_bars)

        time_start_d = np.datetime64(self.time_begin, 'D')
        time_end = timeframe.begin_of_tf(self.time_end)
        retained = self._retained_source_labels(symbol, timeframe)
        empty_labels = np.empty(0, dtype=TIME_TYPE)

        if bar_for_grow is None or len(bar_for_grow) < 2:
            bar_data = self.source_data.get_bar_data(symbol, timeframe, time_start_d, time_end, retained=retained)
        else:

            time_start_last_day_d = np.datetime64(bar_for_grow.time[-1], 'D')
            time_start_last_day = np.datetime64(time_start_last_day_d, TIME_TYPE_UNIT)
            old_labels = vars(bar_for_grow).get('source_labels', empty_labels)
            last_day = bar_for_grow[time_start_last_day:]
            last_day.source_labels = old_labels[old_labels >= time_start_last_day]

            new_day_data = self.source_data.get_bar_data(symbol, timeframe,
                                                         time_start_last_day_d, time_end,
                                                         last_day, retained=retained)

            if bar_for_grow.time[0] == time_start_last_day:
                bar_data = new_day_data
            else:
                bar_data = bar_for_grow[:time_start_last_day] + new_day_data
                bar_data.source_labels = np.concatenate((old_labels[old_labels < time_start_last_day],
                                                        vars(new_day_data).get('source_labels', empty_labels)))

        labels = vars(bar_data).get('source_labels', empty_labels)
        if bar_data.is_live:
            step = timeframe.timedelta64()
            time_end = bar_data.time[-1] + (step if self.with_incomplete_bar else -ONE_MILLISECOND)
            bar_data = bar_data[: time_end + step]
        if len(labels) and len(bar_data):
            bar_data.source_labels = labels[labels <= bar_data.end_bar_time]

        bar_data.close[bar_data.close == 0] = np.nan  # for old version compatibility
        self.check_bar_data(bar_data)

        if restore_empty_bars and self.config['restore_empty_bars']:
            bar_data.restore_bar_data()

        return bar_data

    def get_bar_data_live(self, symbol, source_timeframe, output_timeframe, *, restore_empty_bars=True):

        history_start = self.source_data.source_limit
        if source_timeframe == output_timeframe:
            time_start = self.time_begin.astype('datetime64[D]')
            if history_start is not None:
                time_start = max(time_start, history_start)
        else:
            # A label denotes the whole aggregate, even when the pool starts inside it.
            time_start = output_timeframe.begin_of_tf(self.time_begin).astype('datetime64[D]')
            if history_start is not None:
                first_day = history_start.astype('datetime64[D]')
                if first_day < history_start:
                    first_day += ONE_DAY
                time_start = max(time_start, first_day)
        time_end = self.live_time_end(output_timeframe)
        key = self._live_key(symbol, source_timeframe)
        live_days, retry_days = ({}, {})
        if self.source_data.can_read_local_quotes(key[0]):
            live_days, retry_days = self._live_days.setdefault(key, (live_days, retry_days))
        day_updates = {}
        bar_data = self.source_data.get_bar_data(symbol, source_timeframe, time_start, time_end,
                                                 live_now=self.time_end, live_days=live_days, retry_days=retry_days,
                                                 day_updates=day_updates)

        current_start = source_timeframe.begin_of_tf(self.time_end)
        if self.source_data.cache_only:
            bar_data = bar_data[:int(np.searchsorted(bar_data.time, time_end, side='right'))]
        bar_data.close[bar_data.close == 0] = np.nan  # for old version compatibility
        if bar_data.end_bar_time == current_start and np.isnan(bar_data.close[-1]):
            bar_data = bar_data[:-1]

        # Day normalization keeps its midnight grid; unavailable source history is not a gap.
        bar_data = bar_data[int(np.searchsorted(bar_data.time, time_start)):]
        self.check_bar_data(bar_data)

        if restore_empty_bars and source_timeframe == output_timeframe and self.config['restore_empty_bars']:
            if bar_data.is_empty():
                bar_data = bar_data[:0]
            else:
                bar_data.restore_bar_data()

        # Only an accepted series can commit gaps in its raw daily grids.
        try:
            for date, day in day_updates.items():
                if date in retry_days and day is not None and not day.is_incomplete_day and not day.is_entire():
                    self.source_data.save_live_day(date, day, self.time_end, live_days, retry_days)
        except Exception as error:
            request = _ohlcv_request(self, symbol)
            if request is not None and getattr(error, 'details', None) is None:
                request.annotate(error, 'read_failed')
            raise
        live_days.update(day_updates)
        for date in day_updates:
            retry_days.pop(date, None)
        return bar_data

    def check_bar_data(self, bar_data):

        empty_bars_count, empty_bars_fraction, empty_bars_consecutive = None, None, None

        if self.config['endpoints_required']:
            if len(bar_data) == 0:
                raise self._bar_coverage_error(LTIExceptionQuotationDataNotFound(bar_data.symbol, None), bar_data)
            if np.isnan(bar_data.close[0]):
                error = LTIExceptionQuotationDataNotFound(bar_data.symbol, bar_data.time[0])
                raise self._bar_coverage_error(error, bar_data, 'both' if np.isnan(bar_data.close[-1]) else 'left')
            if np.isnan(bar_data.close[-1]):
                error = LTIExceptionQuotationDataNotFound(bar_data.symbol, bar_data.time[-1])
                raise self._bar_coverage_error(error, bar_data, 'right')

        max_empty_bars_fraction, max_empty_bars_consecutive = self.config['max_empty_bars_fraction'], self.config[
            'max_empty_bars_consecutive']
        if len(bar_data) and (max_empty_bars_fraction >= 0 or max_empty_bars_consecutive >= 0):

            empty_bars_count, empty_bars_fraction, empty_bars_consecutive = bar_data.get_skips()
            bar_data.data.update({
                'empty_bars_count': empty_bars_count,
                'empty_bars_fraction': empty_bars_fraction,
                'empty_bars_consecutive': empty_bars_consecutive
            })
            if (empty_bars_fraction is not None and max_empty_bars_fraction >= 0 and empty_bars_fraction > max_empty_bars_fraction) \
                    or (empty_bars_consecutive is not None and max_empty_bars_consecutive >= 0 and empty_bars_consecutive > max_empty_bars_consecutive):
                error = LTIExceptionTooManyEmptyBars(self.datasource_name,
                                                     bar_data.symbol,
                                                     bar_data.timeframe,
                                                     bar_data.first_bar_time,
                                                     bar_data.end_bar_time,
                                                     empty_bars_fraction,
                                                     empty_bars_consecutive)
                raise self._bar_coverage_error(error, bar_data)

        return empty_bars_count, empty_bars_fraction, empty_bars_consecutive

    @staticmethod
    def _has_partial_coverage(request, bar_data):
        in_window = (bar_data.time >= request.start) & (bar_data.time <= request.end)
        close = bar_data.close[in_window]
        return bool(np.any(np.isfinite(close) & (close > 0)))

    def _bar_coverage_error(self, error, bar_data, side=None):
        symbol = None if self.indicators_mode == IndicatorsMode.offline else bar_data.symbol
        request = _ohlcv_request(self, symbol)
        if request is not None:
            if side is not None and bar_data.timeframe == request.timeframe:
                in_window = (bar_data.time >= request.start) & (bar_data.time <= request.end)
                close = bar_data.close[in_window]
                left = bool(close.size and np.isnan(close[0]))
                right = bool(close.size and np.isnan(close[-1]))
                side = 'both' if left and right else 'left' if left else 'right' if right else None
            else:
                side = None
            # Offline input has known provenance. Legacy online caches do not:
            # their positive closes may have been carried over from earlier bars.
            partial = self.indicators_mode == IndicatorsMode.offline and self._has_partial_coverage(request, bar_data)
            request.coverage_error(error, side, partial)
        return error


def _is_missing_module(module_name, missing_name):
    # Falling back to the builtin lookup is allowed only when the custom indicator file itself
    # or one of its parent packages is absent. Any other missing dependency means an existing
    # custom module failed to import, so the original error must reach the caller unchanged.
    return missing_name is not None and (missing_name == module_name
                                         or module_name.startswith(f'{missing_name}.'))


class IndicatorProxy(ABC):

    def __init__(self, indicator_name, indicators):

        self.indicator_name = indicator_name

        self.indicator_module = None
        if indicators.custom_indicators is not None:
            custom_module_name = f'{indicators.custom_indicators}{indicator_name}'
            try:
                self.indicator_module = importlib.import_module(custom_module_name)
                self.indicators = indicators
            except ModuleNotFoundError as error:
                if not _is_missing_module(custom_module_name, error.name):
                    raise

        if self.indicator_module is None:
            try:
                self.indicator_module = importlib.import_module(f'.{indicator_name}', __package__)
                self.indicators = indicators
            except ModuleNotFoundError as error:
                if error.name == f'{__package__}.{indicator_name}':
                    raise LTIExceptionIndicatorNotFound(indicator_name) from error
                raise

    @abstractmethod
    def __call__(self, *args, **kwargs):
        pass

    def full_data(self, symbols, timeframe, **kwargs):

        time_begin = np.datetime64(np.datetime64(self.indicators.time_begin, 'D'), TIME_TYPE_UNIT)

        time_end = None if self.indicators.indicators_mode == IndicatorsMode.live else\
            (np.datetime64(self.indicators.time_end, 'D') + ONE_DAY).astype(TIME_TYPE) - ONE_MILLISECOND

        return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module, symbols, timeframe,
                                                 kwargs, time_begin, time_end)

    def data(self, symbols, timeframe, time_begin, time_end, **kwargs):
        return self.indicators.get_indicator_out_raw(self.indicator_name, self.indicator_module, symbols, timeframe,
                                                     kwargs, time_begin, time_end)

    def _call_ohlcv(self, symbol, timeframe, time_begin, time_end, kwargs):
        request = _OHLCVRequest(self.indicators, symbol)
        token = _active_ohlcv_request.set(request)
        try:
            request.start = cast_time(time_begin)
            request.end = cast_time(time_end, True)
            request.timeframe = Timeframe.cast(timeframe)
            if (self.indicators.indicators_mode != IndicatorsMode.offline
                    and request.start is not None and request.end is not None and request.start > request.end):
                raise LTIExceptionTimeBeginLaterTimeEnd(request.start, request.end)
            if self.indicators.indicators_mode == IndicatorsMode.live and request.start is None:
                request.start = self.indicators.time_begin
            return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module, symbol,
                                                     request.timeframe, kwargs, request.start, request.end)
        except (LTIExceptionQuotationDataNotFound, LTIExceptionEmptyBarData, LTIExceptionTooLittleData) as error:
            if error.details is None:
                request.coverage_error(error)
            raise
        except (LTIExceptionBadTimeParameter, LTIExceptionTimeBeginLaterTimeEnd, LTIExceptionOutOfThePeriod,
                ValueError, IndexError) as error:
            if getattr(error, 'details', None) is None:
                request.annotate(error)
            raise
        finally:
            _active_ohlcv_request.reset(token)


class IndicatorProxyOnline(IndicatorProxy):

    def data(self, symbols, timeframe, time_begin, time_end, **kwargs):
        check_declared_windows(self.indicator_module, kwargs)
        raw_data = super().data
        return self.indicators._with_instrument(
            symbols, lambda symbol: raw_data(symbol, timeframe, time_begin, time_end, **kwargs))

    def __call__(self, symbols, timeframe, time_begin=None, time_end=None, **kwargs):
        if self.indicator_name == 'OHLCV':
            return self._call_ohlcv(symbols, timeframe, time_begin, time_end, kwargs)
        use_time_begin, use_time_end = cast_time(time_begin), cast_time(time_end, True)
        use_timeframe = Timeframe.cast(timeframe)

        if use_time_begin is not None and use_time_end is not None and use_time_begin > use_time_end:
            raise LTIExceptionTimeBeginLaterTimeEnd(use_time_begin, use_time_end)

        return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module, symbols, use_timeframe,
                                                 kwargs, use_time_begin, use_time_end)


class IndicatorProxyOffline(IndicatorProxy):

    def __call__(self, time_begin=None, time_end=None, **kwargs):
        if self.indicator_name == 'OHLCV':
            return self._call_ohlcv(None, self.indicators.offline_timeframe, time_begin, time_end, kwargs)
        use_time_begin, use_time_end = cast_time(time_begin), cast_time(time_end, True)

        return self.indicators.get_indicator_out(self.indicator_name, self.indicator_module, None,
                                                 self.indicators.offline_timeframe,
                                                 kwargs, use_time_begin, use_time_end)


def helo_append(help_list, doc_str):
    help_list.append(f'- {doc_str}')


def indicators_list():
    import os.path as path
    import glob

    indicator_modules_path = path.split(__file__)[0]
    file_indicators = [path.basename(file_name) for file_name in glob.glob(path.join(indicator_modules_path, '*.py'))]
    file_indicators.sort()
    indicator_list = [path.splitext(file)[0] for file in file_indicators]
    return list(filter(lambda x: x[0] != '_', indicator_list))


def help(mode=0):

    class Help:

        def __init__(self, content):
            self.content = content

        def __str__(self):
            return self.content

        def __repr__(self):
            return self.content

    help_list = []
    for module_name in indicators_list():
        module = importlib.import_module(f'.{module_name}', __package__)
        if module.__doc__:
            if mode == 0:
                helo_append(help_list, '\n'.join([module.__doc__, '']))
            elif mode == 1:
                doc = module.__doc__.splitlines()
                first_line = f'{doc[0]} - {doc[1]}'
                doc.pop(0)
                doc[0] = first_line
                helo_append(help_list, '\n'.join(doc))
            else:
                doc = module.__doc__.splitlines()
                first_line = f'{doc[0]} - {doc[1]}'
                helo_append(help_list, first_line)

        else:
            help_list.append(f'{module_name}(?)')

    return Help('\n'.join(help_list))
