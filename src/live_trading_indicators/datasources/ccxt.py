import numpy as np
import logging
import time
from copy import copy, deepcopy
from requests import Session
from packaging import version
import ccxt
from ..exceptions import *
from ..constants import TIME_TYPE, TIME_TYPE_UNIT, PRICE_TYPE, VOLUME_TYPE
from ..timeframe import Timeframe
from .online_source import OnlineSource
from .history_bounds import BUDGET, UNKNOWN, GlobalLeftCache, Probe, binance_spot_bounds, bybit_spot_bounds, exact_bounds

CCXT_VERSION_REQUIRED = '2.2.92'

MAX_LIMITS = {
    'bequant': 1000,
    'bibox': 1000,
    'binance': 1000,
    'binancecoinm': 500,
    'binanceusdm': 1500
}

# CCXT candle endpoints that accept an explicit page right bound through
# params['until']. CCXT maps it to the native parameter (endTime for the
# binance family, end for bybit, endTime for bitget), so the served window
# ends at the requested candle opening instead of floating to since + limit.
CANDLE_UNTIL_EXCHANGES = ('binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget')

# Bitget v2 candle endpoints as transpiled in CCXT 4.5.97: each reply is
# aligned to endTime. The recent endpoint also honors startTime and counts an
# opening exactly at endTime into the served page; the history endpoint
# ignores startTime and serves only openings strictly before endTime.
BITGET_RECENT_CAPACITY = 1000
BITGET_HISTORY_CAPACITY = 200
BITGET_UTA_HISTORY_CAPACITY = 100
MILLISECONDS_IN_DAY = 86_400_000

HISTORY_START = '2010-01-01'

_HISTORY_SPOT_STRATEGIES = {
    ('binance', 'spot'): binance_spot_bounds,
    ('bybit', 'spot'): bybit_spot_bounds,
}


class _HistoryRequestBudgetExhausted(Exception):
    pass

if version.parse(ccxt.__version__) < version.parse(CCXT_VERSION_REQUIRED):
    raise LTIException(f'Requires a version of ccxt at least {CCXT_VERSION_REQUIRED}')


def get_source(config, datasource_id, exchange_params):
    return CCXTSource(config, datasource_id, exchange_params)


class CCXTSource(OnlineSource):

    def __init__(self, config, datasource_full_name, extra_exchange_params):

        name_patrs = datasource_full_name.split('.')

        if len(name_patrs) != 2 or name_patrs[0] != 'ccxt':
            raise LTIExceptionBadDatasource(datasource_full_name)

        self.exchange_name = name_patrs[1]
        self.exchange = getattr(ccxt, self.exchange_name)()
        self._history_request_timeout = config.get('request_timeout')
        self.history_start = np.datetime64(HISTORY_START)
        self.request_trys = int(config['request_trys'])
        self.request_retry_delay = float(config['request_retry_delay'])
        self._history_left = GlobalLeftCache()

        self.limit_max = MAX_LIMITS.get(self.exchange_name, 500)
        if extra_exchange_params:
            self.limit_max = extra_exchange_params.get('limit', self.limit_max)
            self.exchange_params = {key: val for key, val in extra_exchange_params.items() if key != 'limit'}
        else:
            self.exchange_params = {}

        # Fake clients used by the adapter test infrastructure do not run the CCXT
        # request machinery, so the right page bound is only served to real instances.
        self._until_right_bound = (self.exchange_name in CANDLE_UNTIL_EXCHANGES and
                                   isinstance(self.exchange, ccxt.Exchange))

        self.timeframes = None

        exchange_timeframes = self.exchange.timeframes
        if exchange_timeframes is not None:
            self.timeframes = set()
            for str_timeframe in exchange_timeframes:
                try:
                    timeframe = Timeframe.cast(str_timeframe)
                    self.timeframes.add(timeframe)
                except:
                    pass

    def datasource_name(self):
        return f'ccxt.{self.exchange_name}'

    @staticmethod
    def get_timeframe_ccxt(timeframe):
        return str(timeframe)

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        # Custom CCXT params can select a different series or change the time grid.
        if self.exchange_params:
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end)
        market = self._history_bounds_spot_market(symbol)
        if market is None:
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end)
        strategy = _HISTORY_SPOT_STRATEGIES[self.exchange_name, 'spot']

        probe = Probe(lambda tf, start, end, limit: self._history_bounds_page(market['id'], tf, start, end, limit))
        key = (self.exchange_name, 'spot', market['id'], timeframe, series)
        if strategy is bybit_spot_bounds:
            return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at,
                            max(1, min(self.limit_max, 1000)))
        return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at)

    def _generic_history_bounds(self, symbol, timeframe, time_begin, time_end):
        # Generic market discovery may paginate internally. Account for real
        # requests, keeping CCXT's normal OHLCV settings and markets separate.
        exchange = copy(self.exchange)
        # CCXT's destructor closes its session. A copied exchange must own a
        # separate transport, including when discovery or a probe raises.
        exchange.session = None
        if self.exchange.session is not None:
            exchange.session = Session()
            exchange.session.__setstate__(deepcopy(self.exchange.session.__getstate__()))
        exchange.options = deepcopy(exchange.options)
        if self._history_request_timeout is not None:
            exchange.timeout = min(exchange.timeout, int(float(self._history_request_timeout) * 1000))
        fetch = exchange.fetch
        remaining = BUDGET

        def bounded_fetch(*args, **kwargs):
            nonlocal remaining
            if not remaining:
                raise _HistoryRequestBudgetExhausted()
            remaining -= 1
            return fetch(*args, **kwargs)

        exchange.fetch = bounded_fetch
        try:
            exchange.load_markets()
            exchange.market(symbol)

            def request(tf, start, end, limit):
                params = {**self.exchange_params, 'paginate': False}
                return exchange.fetch_ohlcv(symbol, self.get_timeframe_ccxt(tf), start, limit, params=params)

            return exact_bounds(Probe(request), timeframe, time_begin, time_end)
        except _HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            exchange.close()
            exchange.session = None

    def _history_bounds_spot_market(self, symbol):
        if (self.exchange_name, 'spot') not in _HISTORY_SPOT_STRATEGIES:
            return None
        if self.exchange.markets:
            market = self.exchange.market(symbol)
            return market if market['type'] == 'spot' else None

        # Resolve a unified spot symbol without loading unrelated derivative
        # markets (some CCXT loaders also paginate those markets).
        parts = symbol.split('/')
        if len(parts) == 2 and all(part.isascii() and part.isalnum() for part in parts):
            base, quote = parts
            market_id = base + quote
            if self.exchange_name == 'binance':
                try:
                    reply = self.exchange.publicGetExchangeInfo({'symbol': market_id})
                except ccxt.BadSymbol:
                    raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}') from None
                if any((m['symbol'], m['baseAsset'], m['quoteAsset']) == (market_id, base, quote)
                       for m in reply['symbols']):
                    return {'id': market_id, 'type': 'spot'}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')
            if self.exchange_name == 'bybit':
                reply = self.exchange.publicGetV5MarketInstrumentsInfo({'category': 'spot', 'symbol': market_id})
                if any((m['symbol'], m['baseCoin'], m['quoteCoin']) == (market_id, base, quote)
                       for m in reply['result']['list']):
                    return {'id': market_id, 'type': 'spot'}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')

        return None

    def _history_bounds_page(self, symbol, timeframe, start_ms, end_ms, limit):
        interval = self.exchange.timeframes[self.get_timeframe_ccxt(timeframe)]
        params = {'symbol': symbol, 'interval': interval, 'limit': limit}
        if self.exchange_name == 'binance':
            if start_ms is not None:
                params['startTime'] = start_ms
            if end_ms is not None:
                params['endTime'] = end_ms
            return self.exchange.publicGetKlines(params)

        params['category'] = 'spot'
        if start_ms is not None:
            params['start'] = start_ms
        if end_ms is not None:
            params['end'] = end_ms
        response = self.exchange.publicGetV5MarketKline(params)
        result = response.get('result')
        if (not isinstance(result, dict) or result.get('category') != 'spot'
                or result.get('symbol') != symbol):
            return None
        return result.get('list')

    @staticmethod
    def _time_ms(time):
        return int(time.astype('datetime64[ms]').astype(np.int64))

    @staticmethod
    def _shift(time, milliseconds):
        return (time.astype(np.int64) + milliseconds).astype(TIME_TYPE)

    # Unified and native query keys through which a user can pin the right
    # candle bound. CCXT merges user params over the request, so every one of
    # them can override a planned page bound unless it is consumed first.
    _USER_RIGHT_KEYS = ('until', 'endTime', 'end')

    def _pop_user_right_bound(self, params):
        # Consume the user right bounds and return their strictest value in
        # milliseconds. Values CCXT itself cannot read as an integer stay in
        # `params` untouched, keeping the prior passthrough behaviour.
        bound = None
        for key in self._USER_RIGHT_KEYS:
            value = params.get(key)
            if value is None or isinstance(value, bool):
                continue
            try:
                milliseconds = int(value)
            except (TypeError, ValueError):
                continue
            del params[key]
            if bound is None or milliseconds < bound:
                bound = milliseconds
        return bound

    def _bitget_history_endpoint(self, timeframe_ccxt, since_time):
        # Mirror the CCXT 4.5.97 bitget endpoint routing: candles that opened
        # before the per-timeframe recent window come from the history endpoint.
        if self.exchange_params.get('useHistoryEndpoint'):
            return True
        options = getattr(self.exchange, 'options', None) or {}
        fetch_options = options.get('fetchOHLCV') or {}
        recent_days = (fetch_options.get('maxRecentDaysPerTimeframe') or {}).get(timeframe_ccxt)
        if recent_days is None:
            return False
        return (self._time_ms(since_time) <= self.exchange.milliseconds()
                - (recent_days - 1) * MILLISECONDS_IN_DAY)

    def _bitget_recent_capacity(self, timeframe_ccxt, symbol):
        options = getattr(self.exchange, 'options', None) or {}
        market_key = 'swap' if ':' in symbol else 'spot'
        try:
            # The first page can run before CCXT has loaded the markets.
            market_key = 'spot' if self.exchange.market(symbol)['spot'] else 'swap'
        except (ccxt.ExchangeError, ccxt.BadSymbol, KeyError, TypeError):
            pass
        timeframe_limits = (((options.get('fetchOHLCV') or {}).get(market_key) or {})
                            .get('maxLimitPerTimeframe') or {})
        return min(BITGET_RECENT_CAPACITY, timeframe_limits.get(timeframe_ccxt, BITGET_RECENT_CAPACITY))

    def _candle_page(self, symbol, timeframe, timeframe_ccxt, since_time, window_limit):
        # A page is planned by candle openings: `page_end` is the last opening the page
        # requests. `right` is the wire representation of the page right bound, passed
        # to CCXT as params['until'], or None when the endpoint can only be driven by
        # the start and the limit. The bound must be served by a page that fits the
        # selected endpoint capacity, because Bitget aligns every reply to endTime.
        limit = min(window_limit, self.limit_max)
        page_end = self._shift(since_time, (limit - 1) * timeframe.value)
        if not self._until_right_bound:
            return limit, None, page_end
        if self.exchange_name != 'bitget':
            return limit, self._time_ms(page_end), page_end
        if self._bitget_history_endpoint(timeframe_ccxt, since_time):
            capacity = (BITGET_UTA_HISTORY_CAPACITY if self.exchange_params.get('uta')
                        else BITGET_HISTORY_CAPACITY)
            limit = min(limit, capacity)
            page_end = self._shift(since_time, (limit - 1) * timeframe.value)
            # The history endpoint serves only openings strictly before endTime.
            return limit, self._time_ms(self._shift(page_end, timeframe.value)), page_end
        limit = min(limit, self._bitget_recent_capacity(timeframe_ccxt, symbol))
        page_end = self._shift(since_time, (limit - 1) * timeframe.value)
        return limit, self._time_ms(page_end), page_end

    @staticmethod
    def _ohlcv_arrays(ohlcv):
        if len(ohlcv) == 0:
            bar_data = [(), (), (), (), (), ()]
        else:
            bar_data = [field for field in zip(*ohlcv)]

        return np.array(bar_data[0], dtype='datetime64[ms]'), \
               np.array(bar_data[1], dtype=PRICE_TYPE), \
               np.array(bar_data[2], dtype=PRICE_TYPE), \
               np.array(bar_data[3], dtype=PRICE_TYPE), \
               np.array(bar_data[4], dtype=PRICE_TYPE), \
               np.array(bar_data[5], dtype=VOLUME_TYPE)

    def bars_online_request(self, symbol, timeframe, time_start, time_end):

        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        ohlcv = []
        since_time = time_start
        timeframe_ccxt = self.get_timeframe_ccxt(timeframe)
        read = self._current_read(symbol, timeframe)

        params = dict(self.exchange_params)

        # CCXT's deterministic paginator consumes the user 'until' itself and
        # stops before HTTP when a generated page bound equals its cursor, so
        # the user pagination mode keeps its params and the working base path.
        user_paginates = params.get('paginate') is True

        if self._until_right_bound and not user_paginates:
            # A user right bound limits the read window itself. Every page then
            # sends its own wire bound from the plan, so the endpoint can never
            # align a short page to the far user bound and drop openings that
            # fit the windows served by previous pages.
            user_bound = self._pop_user_right_bound(params)
            if user_bound is not None:
                time_end = min(time_end, np.datetime64(user_bound, 'ms').astype(TIME_TYPE))

        while since_time <= time_end:

            window_limit = int((time_end - since_time).astype(np.int64) // timeframe.value + 1)

            while True:
                limit, right, page_end = self._candle_page(
                    symbol, timeframe, timeframe_ccxt, since_time, window_limit)
                if user_paginates:
                    # CCXT owns the wire right bound inside the page.
                    right = None

                since = self._time_ms(since_time)
                page_params = dict(params)
                if right is not None:
                    # The page owns its wire right bound; the user bound has
                    # already limited the window above.
                    page_params['until'] = right

                for i_try in range(self.request_trys):
                    try:
                        downloaded_ohlcv = self.exchange.fetch_ohlcv(
                            symbol, timeframe_ccxt, since, limit, params=page_params)
                        break
                    except (TimeoutError, ccxt.NetworkError, ConnectionError, OSError) as error:
                        logging.error(error)
                        if i_try >= self.request_trys - 1:
                            raise
                        logging.info(f'Repeat request after {self.request_retry_delay} sec...')
                        time.sleep(self.request_retry_delay)

                n_bars = len(downloaded_ohlcv)
                if n_bars == 0:
                    if right is None:
                        # An unbounded empty answer proves nothing about later windows.
                        return self._ohlcv_arrays(ohlcv)
                    # A right-bounded empty page surveyed [since_time, page_end] and
                    # found no candles there; later windows must remain reachable.
                    since_time = self._shift(page_end, timeframe.value)
                    break

                logging.info(f'Download using {self.datasource_name()} symbol {symbol} timeframe {timeframe!s} from {since_time}, bars: {n_bars}')

                # Only openings inside the page the wire actually surveyed
                # belong to the result, to the cursor and to the page
                # diagnostics. With a plan right bound the edge is that bound;
                # on a generic wire CCXT itself maps (since, limit) onto the
                # endpoint window (okx: since - 1ms < row < since + limit * TF),
                # so the planned page end is the real surveyed edge. The
                # deterministic paginator owns its internal window, and the
                # calendar grid has no millisecond page end to vouch for.
                if right is not None:
                    page_upper = page_end
                elif user_paginates or timeframe.is_calendar:
                    page_upper = time_end
                else:
                    page_upper = page_end
                page_rows = []
                for row in downloaded_ohlcv:
                    open_time = np.datetime64(int(row[0]), 'ms').astype(TIME_TYPE)
                    if since_time <= open_time <= page_upper:
                        page_rows.append(row)

                # A page whose first served opening overlaps the collected
                # candles breaks the cursor contract and must fail loudly, as
                # on the base path; the page-row filter below only protects
                # data and diagnostics, not this invariant.
                assert len(ohlcv) == 0 or int(ohlcv[-1][0]) < int(downloaded_ohlcv[0][0]), \
                    f'{self.datasource_name()} page of {symbol} {timeframe!s} from {since_time} ' \
                    f'overlaps the collected candles'

                if read is not None:
                    # A page vouches only for its own window: the planned right
                    # bound when the wire carried one, otherwise the openings it
                    # actually returned.
                    if right is not None:
                        read.pages.append((since_time, page_end, page_rows))
                    elif page_rows:
                        last_row_open = np.datetime64(int(page_rows[-1][0]), 'ms').astype(TIME_TYPE)
                        read.pages.append((since_time, last_row_open, page_rows))
                    else:
                        read.pages.append((since_time, since_time, page_rows))

                if not page_rows:
                    if right is None:
                        # Rows that all fell outside an unbounded page prove
                        # nothing about the windows after the cursor.
                        return self._ohlcv_arrays(ohlcv)
                    # The served rows were all beyond the wire window; that
                    # window stays surveyed and empty for the cursor.
                    since_time = self._shift(page_end, timeframe.value)
                    break

                first_open = np.datetime64(int(page_rows[0][0]), 'ms').astype(TIME_TYPE)
                if right is not None and first_open > since_time:
                    # The endpoint aligned the reply to the page right bound and
                    # cut the page head. Re-request only the uncovered prefix
                    # before the first served opening; its planned page is
                    # strictly shorter, so these retries stay finite.
                    window_limit = int((first_open - since_time).astype(np.int64) // timeframe.value)
                    continue

                last_open = None
                for row in page_rows:
                    open_time = np.datetime64(int(row[0]), 'ms').astype(TIME_TYPE)
                    if last_open is None or open_time > last_open:
                        ohlcv.append(row)
                        last_open = open_time
                    # else: CCXT can pass a repeated current opening through.
                    # It extends neither the result nor the page cursor.

                since_time = self._shift(timeframe.begin_of_tf(last_open), timeframe.value)
                break

        return self._ohlcv_arrays(ohlcv)
