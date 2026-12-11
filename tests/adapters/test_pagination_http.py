"""OHLCV pagination through the public request and real exchange HTTP clients."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import logging
from urllib.parse import parse_qsl, urlsplit

import numpy as np
import pytest
from requests import Response as HTTPResponse
from requests.adapters import BaseAdapter

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars
from live_trading_indicators.timeframe import Timeframe


LOG = logging.getLogger(__name__)
HOUR = 3_600_000
PAST_DAY = np.datetime64('2024-01-01', 'D')
FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')


def candle_rows(day, offsets):
    """Build distinctive OHLCV values independently of the transport query."""
    midnight = int(day.astype('datetime64[ms]').astype('int64'))
    rows = [(midnight + i * HOUR, 1100 + i, 1108 + i, 1089 + i, 1103 + i, 25 + i)
            for i in offsets]
    LOG.info('Source OHLCV rows: %s', json.dumps(rows))
    return rows


class CandleHTTP(BaseAdapter):
    def __init__(self, respond, *, budget):
        self.respond = respond
        self.budget = budget
        self.calls = []

    def urlopen(self, url, timeout=None):
        assert timeout == 12
        response = BytesIO(self.request(url))
        response.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return response

    def request(self, url):
        assert len(self.calls) < self.budget, f'HTTP request budget exceeded: {self.calls}'
        parsed = urlsplit(url)
        query = dict(parse_qsl(parsed.query))
        self.calls.append((parsed.netloc, parsed.path, query))
        payload = json.dumps(self.respond(parsed.path, query))
        LOG.info('HTTP %s -> %s', url, payload)
        return payload.encode()

    def send(self, request, **kwargs):
        assert request.method == 'GET'
        response = HTTPResponse()
        response.status_code = 200
        response.url = request.url
        response.request = request
        response.headers['Content-Type'] = 'application/json'
        response._content = self.request(request.url)
        return response

    def close(self):
        pass


def bitget_spot(rows):
    def respond(path, query):
        assert path in ('/api/v2/spot/market/candles', '/api/v2/spot/market/history-candles')
        end = int(query['endTime'])
        limit = int(query['limit'])
        if path.endswith('/history-candles'):
            # The history endpoint serves the tail before endTime, capped at 200.
            selected = [row for row in rows if row[0] < end][-min(limit, 200):]
        else:
            # Model the observed recent-endpoint alignment: the open at an
            # aligned endTime participates in the tail selected by limit.
            start = int(query.get('startTime', 0))
            selected = [row for row in rows if start <= row[0] <= end][-min(limit, 1000):]
        return {'code': '00000', 'msg': 'success', 'requestTime': end,
                'data': [[*map(str, row), '17000', '17000'] for row in selected]}

    return respond


def install_market(indicators, symbol, market_id, market_type, http):
    exchange = indicators.source_data.online_source.exchange
    base, quote_and_settle = symbol.split('/')
    quote, _, settle = quote_and_settle.partition(':')
    market = {
        'id': market_id, 'symbol': symbol, 'base': base, 'quote': quote,
        'baseId': base, 'quoteId': quote, 'settle': settle or None, 'settleId': settle or None,
        'type': 'spot' if market_type == 'spot' else 'swap',
        'spot': market_type == 'spot', 'swap': market_type != 'spot', 'contract': market_type != 'spot',
        'linear': market_type == 'linear', 'inverse': market_type == 'inverse',
        'active': True, 'stock': False,
    }
    exchange.set_markets([market])
    exchange.session.mount('https://', http)


def assert_rows(actual, expected):
    timestamps, *columns = zip(*expected)
    np.testing.assert_array_equal(actual[0], np.array(timestamps, dtype='datetime64[ms]'))
    assert actual[0].dtype == np.dtype('datetime64[ms]')
    for values, expected_values in zip(actual[1:], columns, strict=True):
        assert values.dtype == np.dtype('float64')
        np.testing.assert_array_equal(values, expected_values)


def assert_cache_day(indicators, symbol, day, expected):
    cached = indicators.source_data.bars_of_day_from_cache(symbol, Timeframe.t1h, day)
    assert cached is not None
    assert_rows(tuple(getattr(cached, name) for name in FIELDS), expected)


def assert_public_day(indicators, symbol, day, expected, http):
    bars = indicators.OHLCV(symbol, '1h')
    assert_rows(tuple(getattr(bars, name) for name in FIELDS), expected)
    assert_cache_day(indicators, symbol, day, expected)
    for offset in (-1, 1):
        outside = day + np.timedelta64(offset, 'D')
        assert indicators.source_data.bars_of_day_from_cache(symbol, Timeframe.t1h, outside) is None
    count = len(http.calls)
    reread = indicators.OHLCV(symbol, '1h')
    assert_rows(tuple(getattr(reread, name) for name in FIELDS), expected)
    assert len(http.calls) == count


def strict_indicators(source, day, clear_data, *, params=None, last_day=None):
    return lti.Indicators(
        source, day, day if last_day is None else last_day, request_timeout=12, request_trys=1,
        restore_empty_bars=False, max_empty_bars_consecutive=0,
        max_empty_bars_fraction=0, exchange_params=params, **clear_data)


def check_pages(http, expected, *, host, path, market_params, bounds=('startTime', 'endTime')):
    """Validate bounds by candle openings, allowing any millisecond in the last candle."""
    assert len(http.calls) == len(expected), http.calls
    for (actual_host, actual_path, query), (first, last, limit) in zip(http.calls, expected, strict=True):
        assert (actual_host, actual_path) == (host, path)
        assert all(key in query for key in bounds), query
        assert query == {**market_params, 'limit': str(limit),
                         **{key: query[key] for key in bounds}}
        assert int(query[bounds[0]]) == first
        assert last <= int(query[bounds[1]]) < last + HOUR


def recent_day():
    # Keep CCXT on its recent endpoint under the real clock. The hour labels
    # and OHLCV values within the day are fixed.
    return np.datetime64(datetime.now(timezone.utc).date() - timedelta(days=2), 'D')


@pytest.mark.parametrize('limit,windows', [
    pytest.param(24, [(0, 23, 24)], id='one-page'),
    pytest.param(5, [(0, 4, 5), (5, 9, 5), (10, 14, 5), (15, 19, 5), (20, 23, 4)],
                 id='several-pages'),
])
def test_bitget_midnight_survives_recent_endpoint(clear_data, limit, windows):
    day = recent_day()
    raw = candle_rows(day, range(-1, 26))
    expected = raw[1:25]
    midnight = expected[0][0]
    http = CandleHTTP(bitget_spot(raw), budget=8)
    indicators = strict_indicators('ccxt.bitget', day, clear_data, params={'limit': limit})
    install_market(indicators, 'ETH/USDT', 'ETHUSDT', 'spot', http)

    assert_public_day(indicators, 'ETH/USDT', day, expected, http)
    check_pages(http, [(midnight + first * HOUR, midnight + last * HOUR, size)
                       for first, last, size in windows],
                host='api.bitget.com', path='/api/v2/spot/market/candles',
                market_params={'symbol': 'ETHUSDT', 'granularity': '1h'})


def test_bitget_history_capacity(clear_data):
    raw = candle_rows(PAST_DAY, range(-1, 217))
    expected = raw[1:217]
    http = CandleHTTP(bitget_spot(raw), budget=6)
    last_day = PAST_DAY + np.timedelta64(8, 'D')
    indicators = strict_indicators('ccxt.bitget', PAST_DAY, clear_data, params={'limit': 450},
                                   last_day=last_day)
    install_market(indicators, 'ETH/USDT', 'ETHUSDT', 'spot', http)

    bars = indicators.OHLCV('ETH/USDT', '1h')
    assert_rows(tuple(getattr(bars, name) for name in FIELDS), expected)
    assert_cache_day(indicators, 'ETH/USDT', PAST_DAY, expected[:24])
    assert_cache_day(indicators, 'ETH/USDT', last_day, expected[-24:])
    assert len(http.calls) == 2, http.calls
    for (host, path, query), (last, count) in zip(http.calls, [(199, 200), (215, 16)], strict=True):
        assert (host, path) == ('api.bitget.com', '/api/v2/spot/market/history-candles')
        assert query['symbol'] == 'ETHUSDT'
        assert query['granularity'] == '1h'
        assert int(query['limit']) == count
        endpoint_end = int(query['endTime'])
        last_open = expected[last][0]
        assert last_open < endpoint_end <= last_open + HOUR
        # History only uses endTime. CCXT 4.5.97 also sends a calculated start.
        if 'startTime' in query:
            assert int(query['startTime']) == endpoint_end - count * HOUR


def test_strict_gap_remains_distinct_from_bitget_midnight(clear_data):
    full_day = candle_rows(PAST_DAY, range(24))
    raw = full_day[:11] + full_day[12:]
    LOG.info('Missing opening in fixture: %s', full_day[11][0])
    http = CandleHTTP(bitget_spot(raw), budget=6)
    indicators = strict_indicators('ccxt.bitget', PAST_DAY, clear_data)
    install_market(indicators, 'ETH/USDT', 'ETHUSDT', 'spot', http)

    with pytest.raises(LTIExceptionTooManyEmptyBars) as failure:
        indicators.OHLCV('ETH/USDT', '1h')
    assert failure.value.fraction == pytest.approx(1 / 24)
    assert failure.value.consecutive == 1
    # LTI keeps the missing slot on its day grid but must preserve midnight.
    with_gap = full_day.copy()
    with_gap[11] = (full_day[11][0], np.nan, np.nan, np.nan, np.nan, 0)
    assert_cache_day(indicators, 'ETH/USDT', PAST_DAY, with_gap)


def binance_row(row, *, inverse=False):
    stamp, *ohlcv = row
    turnover = str(ohlcv[-1] + 5000) if inverse else '73520'
    return [stamp, *map(str, ohlcv), stamp + HOUR - 1, turnover, 8, '2', '3', '0']


def binance_klines(rows, *, inverse=False, effective_limit=None):
    def respond(path, query):
        assert path in ('/api/v3/klines', '/fapi/v1/klines', '/dapi/v1/klines')
        start = int(query['startTime'])
        end = int(query.get('endTime', rows[-1][0]))
        limit = int(query['limit'])
        if effective_limit is not None:
            limit = min(limit, effective_limit)
        selected = [row for row in rows if start <= row[0] <= end]
        selected = selected[-limit:] if inverse else selected[:limit]
        return [binance_row(row, inverse=inverse) for row in selected]

    return respond


def bybit_klines(rows):
    def respond(path, query):
        assert path == '/v5/market/kline'
        start = int(query['start'])
        end = int(query.get('end', rows[-1][0]))
        limit = int(query['limit'])
        selected = [row for row in rows if start <= row[0] <= end][-limit:]
        return {'retCode': 0, 'retMsg': 'OK',
                'result': {'symbol': 'ETHUSDT', 'category': 'linear',
                           'list': [[*map(str, row), '73520'] for row in reversed(selected)]}}

    return respond


@pytest.mark.parametrize('name,symbol,market_id,market_type,host,path,limit,windows', [
    pytest.param('binance', 'ETH/USDT', 'ETHUSDT', 'spot', 'api.binance.com', '/api/v3/klines',
                 37, [(0, 23, 24)], id='ccxt_binance'),
    pytest.param('binanceusdm', 'ETH/USDT:USDT', 'ETHUSDT', 'linear', 'fapi.binance.com',
                 '/fapi/v1/klines', 24, [(0, 23, 24)], id='ccxt_binanceusdm'),
    pytest.param('binancecoinm', 'ETH/USD:ETH', 'ETHUSD_PERP', 'inverse', 'dapi.binance.com',
                 '/dapi/v1/klines', 23, [(0, 22, 23), (23, 23, 1)], id='ccxt_binancecoinm'),
    pytest.param('bybit', 'ETH/USDT:USDT', 'ETHUSDT', 'linear', 'api.bybit.com', '/v5/market/kline',
                 8, [(0, 7, 8), (8, 15, 8), (16, 23, 8)], id='ccxt_bybit'),
])
def test_ccxt_http_day(clear_data, name, symbol, market_id, market_type, host, path, limit, windows):
    raw = candle_rows(PAST_DAY, range(-1, 27))
    inverse = market_type == 'inverse'
    respond = bybit_klines(raw) if name == 'bybit' else binance_klines(raw, inverse=inverse)
    http = CandleHTTP(respond, budget=8)
    params = {'limit': limit}
    if name == 'binance':
        params['timeZone'] = '0'
    indicators = strict_indicators(f'ccxt.{name}', PAST_DAY, clear_data, params=params)
    install_market(indicators, symbol, market_id, market_type, http)

    expected = raw[1:25]
    if inverse:
        # The CCXT COIN-M volume column is the base asset volume at index 7.
        expected = [(*row[:5], row[5] + 5000) for row in expected]
    assert_public_day(indicators, symbol, PAST_DAY, expected, http)
    midnight = expected[0][0]
    market_params = {'symbol': market_id, 'interval': '1h'}
    bounds = ('startTime', 'endTime')
    if name == 'bybit':
        bounds = ('start', 'end')
        market_params.update(interval='60', category='linear')
    if name == 'binance':
        market_params['timeZone'] = '0'
    check_pages(http, [(midnight + first * HOUR, midnight + last * HOUR, size)
                       for first, last, size in windows],
                host=host, path=path, market_params=market_params, bounds=bounds)


@pytest.mark.parametrize('symbol,market_id,host,path', [
    pytest.param('ethusdt', 'ETHUSDT', 'api.binance.com', '/api/v3/klines', id='binance_spot'),
    pytest.param('um/ethusdt', 'ETHUSDT', 'fapi.binance.com', '/fapi/v1/klines', id='binance_usdm'),
    pytest.param('cm/ethusd_perp', 'ETHUSD_PERP', 'dapi.binance.com', '/dapi/v1/klines', id='binance_coinm'),
])
def test_native_http_day(monkeypatch, clear_data, symbol, market_id, host, path):
    raw = candle_rows(PAST_DAY, range(-1, 27))
    http = CandleHTTP(binance_klines(raw, inverse=symbol.startswith('cm/')), budget=3)
    monkeypatch.setattr('urllib.request.urlopen', http.urlopen)
    indicators = strict_indicators('binance', PAST_DAY, clear_data)

    expected = raw[1:25]
    assert_public_day(indicators, symbol, PAST_DAY, expected, http)
    [(actual_host, actual_path, query)] = http.calls
    assert (actual_host, actual_path) == (host, path)
    assert query['symbol'] == market_id
    assert query['interval'] == '1h'
    assert int(query['startTime']) == expected[0][0]
    end = int(query['endTime'])
    # Native requests can include one closing lookahead candle. It must not
    # enter the requested day's results or cache.
    assert expected[-1][0] <= end < expected[-1][0] + 2 * HOUR
    assert int(query['limit']) == (end - expected[0][0]) // HOUR + 1


def direct_ccxt(clear_data, name, params, symbol, market_type, http):
    indicators = strict_indicators(f'ccxt.{name}', PAST_DAY, clear_data, params=params)
    install_market(indicators, symbol, 'ETHUSDT', market_type, http)
    return indicators.source_data.online_source


def test_short_server_pages_advance_from_last_open(clear_data):
    raw = candle_rows(PAST_DAY, range(10))
    http = CandleHTTP(binance_klines(raw, effective_limit=3), budget=6)
    symbol = 'ETH/USDT:USDT'
    source = direct_ccxt(clear_data, 'binanceusdm', {'limit': 5}, symbol, 'linear', http)
    actual = source.bars_online_request(
        symbol, Timeframe.t1h, np.datetime64(raw[0][0], 'ms'), np.datetime64(raw[6][0], 'ms'))
    assert_rows(actual, raw[:7])
    assert len(http.calls) >= 3


def test_overlapping_wire_pages_and_duplicate_open(clear_data):
    raw = candle_rows(PAST_DAY, range(-1, 7))
    normal = binance_klines(raw)

    def respond(path, query):
        if int(query['startTime']) == raw[3][0]:
            # The previous opening is discarded by CCXT. The repeated current
            # opening still reaches LTI and consumes a slot in CCXT's limit.
            return [binance_row(raw[i]) for i in (2, 3, 3, 4)]
        return normal(path, query)

    http = CandleHTTP(respond, budget=7)
    symbol = 'ETH/USDT'
    source = direct_ccxt(clear_data, 'binance', {'limit': 2}, symbol, 'spot', http)
    actual = source.bars_online_request(
        symbol, Timeframe.t1h, np.datetime64(raw[1][0], 'ms'), np.datetime64(raw[5][0], 'ms'))
    assert_rows(actual, raw[1:6])


def test_repeated_out_of_window_page_terminates(clear_data):
    raw = candle_rows(PAST_DAY, range(5))

    def respond(path, query):
        indices = (0, 1) if int(query['startTime']) == raw[0][0] else (0, 1, 4)
        return [binance_row(raw[i]) for i in indices]

    http = CandleHTTP(respond, budget=6)
    symbol = 'ETH/USDT'
    source = direct_ccxt(clear_data, 'binance', {'limit': 2}, symbol, 'spot', http)
    actual = source.bars_online_request(
        symbol, Timeframe.t1h, np.datetime64(raw[0][0], 'ms'), np.datetime64(raw[3][0], 'ms'))
    assert_rows(actual, raw[:2])
    assert 2 <= len(http.calls) <= 6


def test_bybit_empty_page_before_listing_does_not_hide_later_rows(clear_data):
    raw = candle_rows(PAST_DAY, range(6, 9))
    http = CandleHTTP(bybit_klines(raw), budget=6)
    symbol = 'ETH/USDT:USDT'
    source = direct_ccxt(clear_data, 'bybit', {'limit': 3}, symbol, 'linear', http)
    actual = source.bars_online_request(
        symbol, Timeframe.t1h, PAST_DAY.astype('datetime64[ms]'), np.datetime64(raw[-1][0], 'ms'))
    assert_rows(actual, raw)
    # The first response is empty only when the page is actually right-bounded.
    first = http.calls[0][2]
    assert 'end' in first, first
    assert int(first['end']) < raw[0][0]
    assert len(http.calls) >= 2
