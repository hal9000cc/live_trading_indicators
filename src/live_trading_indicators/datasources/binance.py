import urllib
import urllib.request
from urllib.parse import urlencode
import io
import json
import numpy as np
import logging
import time as time_module
from .online_source import OnlineSource
from .history_bounds import Probe, binance_spot_bounds
from .history_start import current_history_start
from .online_source import strict_times
from ..constants import (TIME_TYPE, TIME_TYPE_UNIT, PRICE_TYPE, VOLUME_TYPE, TIME_UNITS_IN_ONE_DAY,
                         TIME_UNITS_IN_ONE_SECOND, ONE_MILLISECOND)
from ..exceptions import *

BINANCE_TIME_TYPE = 'datetime64[ms]'
BINANCE_TIME_TYPE_UNIT = 'ms'

SPOT_API_URL = 'https://api.binance.com/api/v3/'
UM_API_URL = 'https://fapi.binance.com/fapi/v1/'
CM_API_URL = 'https://dapi.binance.com/dapi/v1/'

HISTORY_START = '2017-01-01'

# Now request bar limit is 500 for spot and coin-m, and 1500 for usd-m.
# Spot and usd-m apply the restriction from the start time, but coin-m do it from the end.
# Therefore, specifying the limit for coin-m is mandatory.
REQUEST_BAR_LIMITS = {'cm': 500, 'um': 1500, 'spot': 1000}

MINIMAL_BAR_LIMITS = 500


def get_source(config, datasource_id, exchange_params):
    return BinanceSource(config, datasource_id, exchange_params)


class BinanceSource(OnlineSource):

    RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}

    def __init__(self, config, datasource_full_name, exchange_params):
        self.config = config
        self.exchange_info_data = {}
        self.request_cache = {}
        self.history_start = np.datetime64(HISTORY_START)
        self.request_trys = int(config['request_trys'])
        self.request_retry_delay = float(config['request_retry_delay'])
        self.logger = logging.getLogger(__name__.split('.')[-1])

    @staticmethod
    def datasource_name():
        return 'binance'

    @staticmethod
    def symbol_decode(symbol):

        symbol_parts = symbol.lower().split('/')

        if len(symbol_parts) == 1:
            return 'spot', symbol_parts[0]

        if len(symbol_parts) == 2:
            part = symbol_parts[0]
            if part != 'um' and part != 'cm':
                raise LTIExceptionSymbolNotFound(symbol)
            return part, symbol_parts[-1]

        raise LTIExceptionSymbolNotFound(symbol)

    @staticmethod
    def get_api_url(part):

        if part == 'spot':
            return SPOT_API_URL
        if part == 'um':
            return UM_API_URL
        if part == 'cm':
            return CM_API_URL

        raise NotImplementedError(f'Unknown part: {part}')

    def download_exchange_info_part(self, part):

        api_url = self.get_api_url(part)
        response = urllib.request.urlopen(f'{api_url}exchangeInfo').read()
        part_info = json.loads(response)

        part_info['symbols'] = {symbol_info['symbol'].lower(): symbol_info for symbol_info in part_info['symbols']}

        self.exchange_info_data[part] = part_info
        return part_info

    def exchange_info(self, symbol):

        part, symbol = self.symbol_decode(symbol)

        part_info = self.exchange_info_data.get(part)
        if part_info is None:
            part_info = self.download_exchange_info_part(part)

        return part_info['symbols'].get(symbol)

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        part, _ = self.symbol_decode(symbol)
        if part != 'spot':
            return super().history_bounds(symbol, timeframe, time_begin, time_end,
                                          observed_at=observed_at, series=series)

        proof = current_history_start(self, symbol, timeframe, observed_at)
        probe = Probe(lambda tf, start, end, limit: self._history_bounds_page(symbol, tf, start, end, limit),
                      witness=lambda tf, first: proof.observe(first) if tf == timeframe else None)
        return binance_spot_bounds(probe, timeframe, time_begin, time_end, proof)

    def _history_bounds_page(self, symbol, timeframe, start_ms, end_ms, limit):
        part, native_symbol = self.symbol_decode(symbol)
        params = {'symbol': native_symbol.upper(), 'interval': str(timeframe), 'limit': limit}
        if start_ms is not None:
            params['startTime'] = start_ms
        if end_ms is not None:
            params['endTime'] = end_ms
        url = f'{self.get_api_url(part)}klines?{urlencode(params)}'

        try:
            with urllib.request.urlopen(url, timeout=self.config['request_timeout']) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            if error.code == 400:
                body = error.fp.read()
                try:
                    payload = json.loads(body)
                except (ValueError, UnicodeError):
                    payload = None
                if isinstance(payload, dict) and payload.get('code') == -1121:
                    raise LTIExceptionSymbolNotFound(symbol) from error
                # Retain the body for callers diagnosing the original HTTP error.
                error.fp.close()
                error.fp = io.BytesIO(body)
                error.file = error.fp
                error._closer.file = error.fp
            raise

    def online_request(self, api_url, symbol, timeframe, start_time, end_time):

        start_time_int = start_time.astype(np.int64)
        end_time_int = end_time.astype(np.int64)

        limit = int((end_time - start_time).astype(np.int64)) // timeframe.value + 1
        request_url = f'{api_url}klines?symbol={symbol.upper()}&interval={timeframe!s}&startTime={start_time_int}&endTime={end_time_int}&limit={limit}'

        logging.debug(f'bars request {request_url}')
        response = urllib.request.urlopen(request_url, timeout=self.config['request_timeout'])
        used_weight = response.headers['X-MBX-USED-WEIGHT-1M']
        response_data = response.read()
        logging.debug(f'used_weight={used_weight}')

        return response_data

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        assert time_start <= time_end

        try:

            bars_online = self.bars_raw_online_request(symbol, timeframe, time_start, time_end)

        except urllib.error.HTTPError as error:

            if error.code not in (400,):
                self.logger.error(f'{error}, error.url={error.url}')
                raise

            info = self.exchange_info(symbol)
            if info is None:
                raise LTIExceptionSymbolNotFound(symbol) from error

            self.logger.error(f'{error}, error.url={error.url}')
            raise

        except Exception as error:
            self.logger.error(f'{error}')
            raise

        return bars_online

    def bars_raw_online_request(self, symbol, timeframe, time_start, time_end):
        assert time_start.dtype.name == TIME_TYPE
        assert time_end.dtype.name == TIME_TYPE
        assert time_start <= time_end

        read = self._current_read(symbol, timeframe)
        part, symbol = self.symbol_decode(symbol)

        api_url = self.get_api_url(part)

        limit = REQUEST_BAR_LIMITS.get(part)

        time, open, high, low, close, volume = [], [], [], [], [], []

        step = timeframe.value * ONE_MILLISECOND
        query_time_start = timeframe.begin_of_tf(time_start)
        while query_time_start < time_end:

            query_limit = min(limit, (time_end - query_time_start).astype(np.int64) // timeframe.value + 2)
            query_time_end = query_time_start + query_limit * step - ONE_MILLISECOND

            for i_try in range(self.request_trys):
                try:
                    raw_bars_data = self.online_request(api_url, symbol, timeframe, query_time_start, query_time_end)
                    break
                except urllib.error.HTTPError as error:
                    if not self.is_retryable_http_error(error) or i_try >= self.request_trys - 1:
                        raise
                    self.logger.error(error)
                    self.logger.info(f'Repeat request after {self.request_retry_delay} sec...')
                    time_module.sleep(self.request_retry_delay)
                except (TimeoutError, urllib.error.URLError, ConnectionError, OSError) as error:
                    self.logger.error(error)
                    if i_try >= self.request_trys - 1:
                        raise
                    self.logger.info(f'Repeat request after {self.request_retry_delay} sec...')
                    time_module.sleep(self.request_retry_delay)

            online_bars_data = json.loads(raw_bars_data)

            n_bars = len(online_bars_data)
            if n_bars == 0:
                # This endpoint takes both bounds and its limit can hold every candle in this page's window.
                if read is not None and isinstance(online_bars_data, list):
                    read.empty_windows.append((query_time_start, query_time_end))
                break

            logging.info(f'Download using {self.datasource_name()} symbol {symbol} timeframe {timeframe!s} from {query_time_start}, bars: {n_bars}')

            data = np.array(online_bars_data)
            time.append(data[:, 0].astype(np.int64).astype(BINANCE_TIME_TYPE).astype(TIME_TYPE))
            open.append(data[:, 1].astype(PRICE_TYPE))
            high.append(data[:, 2].astype(PRICE_TYPE))
            low.append(data[:, 3].astype(PRICE_TYPE))
            close.append(data[:, 4].astype(PRICE_TYPE))
            volume.append(data[:, 5].astype(VOLUME_TYPE))

            if read is not None:
                if all(type(row[0]) in (str, int) for row in online_bars_data):
                    labels = strict_times(timeframe, time[-1], open[-1], high[-1], low[-1], close[-1], volume[-1])
                    read.observed_pages.append(labels[(labels >= query_time_start) & (labels <= query_time_end)])
                else:
                    read.observed_pages.append(np.empty(0, dtype=TIME_TYPE))
                rows = zip(time[-1], open[-1], high[-1], low[-1], close[-1], volume[-1])
                read.pages.append((query_time_start, query_time_end, rows))
                read.record_surveyed_page(query_time_start, query_time_end,
                                         time[-1], open[-1], high[-1], low[-1], close[-1], volume[-1])
            query_time_start = timeframe.begin_of_tf(time[-1][-1]) + step

        if len(time) == 0:
            return None

        return np.hstack(time), \
               np.hstack(open),\
               np.hstack(high),\
               np.hstack(low),\
               np.hstack(close),\
               np.hstack(volume)

    @classmethod
    def is_retryable_http_error(cls, error):
        return error.code in cls.RETRYABLE_HTTP_CODES

