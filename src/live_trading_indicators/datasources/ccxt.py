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
    def get_store_names(symbol):
        return '', symbol.replace('/', '_')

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

    def bars_online_request(self, symbol, timeframe, time_start, time_end):

        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        ohlcv = []
        since_time = time_start
        timeframe_ccxt = self.get_timeframe_ccxt(timeframe)
        read = self._current_read(symbol, timeframe)

        while since_time < time_end:

            since = int(since_time.astype('datetime64[ms]').astype(np.int64))
            limit = min(int((time_end - since_time).astype(np.int64) // timeframe.value + 1), self.limit_max)

            for i_try in range(self.request_trys):
                try:
                    downloaded_ohlcv = self.exchange.fetch_ohlcv(symbol, timeframe_ccxt, since, limit, params=self.exchange_params)
                    break
                except (TimeoutError, ccxt.NetworkError, ConnectionError, OSError) as error:
                    logging.error(error)
                    if i_try >= self.request_trys - 1:
                        raise
                    logging.info(f'Repeat request after {self.request_retry_delay} sec...')
                    time.sleep(self.request_retry_delay)

            n_bars = len(downloaded_ohlcv)
            if n_bars == 0:
                break

            logging.info(f'Download using {self.datasource_name()} symbol {symbol} timeframe {timeframe!s} from {since_time}, bars: {n_bars}')

            assert len(ohlcv) == 0 or ohlcv[-1][0] < downloaded_ohlcv[0][0]
            ohlcv += downloaded_ohlcv

            last_time = np.datetime64(int(downloaded_ohlcv[-1][0]), 'ms').astype(TIME_TYPE)
            next_since = timeframe.begin_of_tf(last_time) + timeframe.value
            if read is not None:
                read.pages.append((since_time, time_end, downloaded_ohlcv))
            since_time = next_since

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
