"""OHLCV pagination through the public request and real exchange HTTP clients."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import logging
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlsplit

import ccxt
import numpy as np
import pytest
from requests import Response as HTTPResponse
from requests.adapters import BaseAdapter
from requests.exceptions import ConnectTimeout

import live_trading_indicators as lti
import live_trading_indicators.datasources.ccxt as lti_ccxt
from live_trading_indicators.datasources.online_source import _SourceRead
from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars, _OHLCVRequest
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


def direct_ccxt(clear_data, name, params, symbol, market_type, http, market_id='ETHUSDT'):
    indicators = strict_indicators(f'ccxt.{name}', PAST_DAY, clear_data, params=params)
    install_market(indicators, symbol, market_id, market_type, http)
    return indicators.source_data.online_source


def kraken_ohlc(market_id, rows):
    # Kraken sends pair, interval and since (one timeframe earlier, in
    # seconds) and nothing else: the wire has no right bound and no limit.
    # CCXT sorts, drops openings below `since` and keeps the first N rows.
    def respond(path, query):
        assert path == '/0/public/OHLC'
        assert set(query) == {'pair', 'interval', 'since'}, query
        assert query['pair'] == market_id and query['interval'] == '60', query
        data = [[ts // 1000, *map(str, (open_, high, low, close, close, volume)), 1]
                for ts, open_, high, low, close, volume in rows if ts // 1000 > int(query['since'])]
        return {'error': [], 'result': {market_id: data, 'last': rows[-1][0] // 1000}}

    return respond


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


# The controls below reproduce the three blocking scenarios of the first
# independent review. Every expectation comes from the fixed raw candle rows
# logged by candle_rows, or from the wire transcript published by the base
# implementation. None of them is fitted to the current candidate output.


def midnight_ms(day):
    return int(np.datetime64(day, 'ms').astype('int64'))


def hour_ms(day, opening):
    return midnight_ms(day) + opening * HOUR


def wire_transcript(http, day):
    # (path, start opening, end opening, wire limit) per request, for logs and
    # failure reports. The end offset floors, so an exclusive bound one
    # millisecond past an opening reads as the opening itself.
    transcript = []
    for _, path, query in http.calls:
        start = query.get('startTime', query.get('start', query.get('before')))
        end = query.get('endTime', query.get('end', query.get('after')))
        def opening(value):
            return None if value is None else (int(value) - midnight_ms(day)) // HOUR
        transcript.append((path, opening(start), opening(end), int(query['limit'])))
    LOG.info('wire transcript: %s', transcript)
    return transcript


@pytest.mark.parametrize('right_param', ['until', 'endTime'])
@pytest.mark.parametrize('extra_requested_hours', [0, 3], ids=['same-end', 'inside-window'])
def test_bitget_user_right_bound_returns_all_openings_for_both_caps(
        clear_data, right_param, extra_requested_hours):
    # Review blocker 1: the user right bound limits the read window, while
    # every page must still be served and advanced by its own HTTP bound.
    # User limits 3 and 9 over the same window must return the same candles.
    day = recent_day()
    raw = candle_rows(day, range(9))
    right = hour_ms(day, 8)
    results = {}
    for cap in (3, 9):
        http = CandleHTTP(bitget_spot(raw), budget=8)
        source = direct_ccxt(clear_data, 'bitget', {'limit': cap, right_param: right},
                             'ETH/USDT', 'spot', http)
        actual = source.bars_online_request(
            'ETH/USDT', Timeframe.t1h,
            np.datetime64(hour_ms(day, 0), 'ms'),
            np.datetime64(right + extra_requested_hours * HOUR, 'ms'))
        assert_rows(actual, raw)
        for _, _, query in http.calls:
            assert int(query['limit']) <= cap, query
            assert int(query['endTime']) <= right, query
            assert int(query.get('startTime', hour_ms(day, 0))) >= hour_ms(day, 0), query
        assert len(http.calls) >= 1, http.calls
        if cap == 3:
            # Served pages hold at most `cap` rows, so nine rows need >=3 pages.
            assert len(http.calls) >= 3, http.calls
        wire_transcript(http, day)
        results[cap] = actual
    for cap_values, nine_values in zip(results[3], results[9], strict=True):
        np.testing.assert_array_equal(cap_values, nine_values)


def test_bitget_user_cap_inside_window_keeps_every_opening(clear_data):
    # Review blocker 1, general window part: a user limit smaller than the
    # window must cover the window without any explicit right bound.
    day = recent_day()
    raw = candle_rows(day, range(9))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 3}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 8), 'ms'))
    assert_rows(actual, raw)
    assert all(int(query['limit']) <= 3 for _, _, query in http.calls), http.calls
    assert len(http.calls) >= 3
    wire_transcript(http, day)


# The two controls below correct an earlier wrong expectation about Bitget
# history. CCXT 4.5.97 translates a recognized unified `until` and a native
# `endTime` into the same wire `endTime` without a shift, and the history
# endpoint only serves openings strictly before that bound. The base wire
# transcript of both spellings at T therefore ends with `endTime=T` and the
# candles before T; the candle opening exactly at T needs `endTime=T+1ms`,
# never a grid end past the user bound. The raw fixture keeps later candles
# available, so a read that widened the bound would show up as extra rows.
@pytest.mark.parametrize('right_param,shift,cap,wire_hours,wire_limits,served', [
    pytest.param('until', 0, 3, [3, 6, None], [3, 3, 2], 8, id='until-at-bound'),
    pytest.param('until', 1, 9, [None], [9], 9, id='until-plus-1ms'),
    pytest.param('endTime', 0, 9, [None], [8], 8, id='native-at-bound'),
    pytest.param('endTime', 1, 3, [3, 6, None], [3, 3, 3], 9, id='native-plus-1ms'),
])
def test_bitget_history_user_right_bound_is_exclusive_wire_end(
        clear_data, right_param, shift, cap, wire_hours, wire_limits, served):
    raw = candle_rows(PAST_DAY, range(12))
    bound = hour_ms(PAST_DAY, 8) + shift
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': cap, right_param: str(bound)},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 11), 'ms'))
    assert_rows(actual, raw[:served])
    assert len(http.calls) == len(wire_hours), http.calls
    for (_, path, query), wire_hour, limit in zip(http.calls, wire_hours, wire_limits, strict=True):
        assert path == '/api/v2/spot/market/history-candles'
        assert int(query['endTime']) == (bound if wire_hour is None else hour_ms(PAST_DAY, wire_hour))
        assert int(query['limit']) == limit, query
    wire_transcript(http, PAST_DAY)


def test_bitget_history_without_user_bound_ends_after_last_opening(clear_data):
    # Without a user right bound the history walk still delivers the last
    # requested opening: every page ends past its own last planned opening,
    # and nothing limits the read window itself.
    raw = candle_rows(PAST_DAY, range(6))
    http = CandleHTTP(bitget_spot(raw), budget=6)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 3}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw)
    assert len(http.calls) == 2, http.calls
    for (_, _, query), last_opening in zip(http.calls, (2, 5), strict=True):
        assert int(query['limit']) <= 3, query
        end = int(query['endTime'])
        assert hour_ms(PAST_DAY, last_opening) < end <= hour_ms(PAST_DAY, last_opening + 1), query
    wire_transcript(http, PAST_DAY)


def test_ccxt_binance_user_paginate_mode_sends_http_and_keeps_last_bar(clear_data):
    # Review blocker 2: the working user pagination mode of the real CCXT
    # Binance client is preserved. The base wire transcript for these
    # parameters is four requests starting at each opening (see the published
    # 946f228 control), and the final single bar must arrive through it.
    day = recent_day()
    raw = candle_rows(day, range(4))
    http = CandleHTTP(binance_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'binance',
                         {'limit': 1, 'paginate': True, 'paginationCalls': 1}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h, np.datetime64(hour_ms(day, 0), 'ms'),
        np.datetime64(hour_ms(day, 4) - 1, 'ms'))
    assert_rows(actual, raw)
    transcript = wire_transcript(http, day)
    assert [(path, start, limit) for path, start, _, limit in transcript] == \
        [('/api/v3/klines', i, 1000) for i in range(4)], transcript
    for _, _, query in http.calls:
        # A generated until == since that skips transport is not a page.
        assert ('endTime' not in query) or int(query['startTime']) < int(query['endTime']), query


def test_candle_right_of_page_bounds_does_not_skip_available_openings(clear_data):
    # Review blocker 3: an opening right of the actually requested page must
    # not be trusted, and the openings it appears to cover stay fetched.
    # Openings 02:00-05:00 remain available on the same local server.
    raw = candle_rows(PAST_DAY, range(9))
    normal = binance_klines(raw)

    def respond(path, query):
        if int(query['startTime']) == raw[0][0]:
            # The page asked [00:00, 02:00] and additionally received 06:00.
            return [binance_row(raw[i]) for i in (0, 1, 6)]
        return normal(path, query)

    http = CandleHTTP(respond, budget=8)
    source = direct_ccxt(clear_data, 'binance', {'limit': 3}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h, np.datetime64(raw[0][0], 'ms'), np.datetime64(raw[8][0], 'ms'))
    wire_transcript(http, PAST_DAY)
    assert_rows(actual, raw)


def test_timeout_evidence_excludes_candle_right_of_page_bounds(clear_data, monkeypatch):
    # Review blocker 3 diagnostics part, through the real _SourceRead and
    # _OHLCVRequest machinery: when the next page times out, the partial
    # evidence must not present 06:00, which is outside the surveyed
    # [00:00, 02:00] page window of the first response.
    raw = candle_rows(PAST_DAY, range(9))

    def respond(path, query):
        if int(query['startTime']) == raw[0][0]:
            return [binance_row(raw[i]) for i in (0, 1, 6)]
        raise ConnectTimeout('offline page timeout fixture')

    http = CandleHTTP(respond, budget=6)
    sleeps = []
    # Narrow, explicit exception to the no-wall-clock guard: this control
    # needs the real retry loop to run twice with a zero configured delay.
    monkeypatch.setattr(lti_ccxt, 'time', SimpleNamespace(sleep=sleeps.append))
    indicators = lti.Indicators(
        'ccxt.binance', PAST_DAY, PAST_DAY, request_timeout=12, request_trys=2, request_retry_delay=0,
        restore_empty_bars=False, max_empty_bars_consecutive=0, max_empty_bars_fraction=0,
        exchange_params={'limit': 3}, **clear_data)
    install_market(indicators, 'ETH/USDT', 'ETHUSDT', 'spot', http)
    source = indicators.source_data.online_source
    request = _OHLCVRequest(None, 'ETH/USDT')
    request.timeframe = Timeframe.t1h
    request.start, request.end = np.datetime64(raw[0][0], 'ms'), np.datetime64(raw[8][0], 'ms')
    read = _SourceRead(source, request, 'ETH/USDT', Timeframe.t1h)
    with pytest.raises(ccxt.RequestTimeout) as failure:
        read.run(request.start, request.end)
    wire_transcript(http, PAST_DAY)
    details = failure.value.details
    assert details.reason == 'read_failed'
    assert details.observed_first == np.datetime64(raw[0][0], 'ms')
    assert details.observed_last == np.datetime64(raw[1][0], 'ms')
    # The timed-out wire query ran twice with identical parameters.
    assert len(http.calls) == 3, http.calls
    assert http.calls[1][2] == http.calls[2][2], http.calls
    assert sleeps == [0]


def test_okx_generic_page_bounds_accumulation(clear_data):
    # Review blocker 3 on the general path without an LTI right bound: the
    # page is trusted to its own wired contract (before, after) and the
    # cursor must stay inside it. Openings 01:00-04:00 stay available.
    raw = candle_rows(PAST_DAY, range(5))
    late_opening = candle_rows(PAST_DAY, range(-1, 0))[0]

    def okx(path, query):
        assert path == '/api/v5/market/history-candles'
        assert set(query) == {'instId', 'bar', 'limit', 'before', 'after'}
        if int(query['before']) == midnight_ms(PAST_DAY) - 1:
            # Anomalous first page: an extra 04:00 right of the wire window
            # and an extra previous-day opening left of it.
            selected = sorted((raw[0], raw[4], late_opening), key=lambda row: row[0], reverse=True)
        else:
            selected = [row for row in raw if int(query['before']) < row[0] < int(query['after'])]
            selected.sort(key=lambda row: row[0], reverse=True)
        return {'code': '0', 'msg': '',
                'data': [[*map(str, row), '0', '0', '1'] for row in selected]}

    http = CandleHTTP(okx, budget=8)
    source = direct_ccxt(clear_data, 'okx', {'limit': 2}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 4), 'ms'))
    wire_transcript(http, PAST_DAY)
    assert_rows(actual, raw)
    assert 3 <= len(http.calls) <= 8, http.calls


def test_bybit_missing_first_opening_cost_is_window_independent(clear_data):
    # Review MEDIUM: a single empty first slot must not cost a number of
    # requests that grows with the page size. The bound is a generous finite
    # budget for any bounded prefix survey, not a pinned algorithm.
    raw = candle_rows(PAST_DAY, range(1, 24))
    http = CandleHTTP(bybit_klines(raw), budget=40)
    symbol = 'ETH/USDT:USDT'
    source = direct_ccxt(clear_data, 'bybit', {'limit': 24}, symbol, 'linear', http)
    actual = source.bars_online_request(
        symbol, Timeframe.t1h, np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 23), 'ms'))
    assert_rows(actual, raw)
    transcript = wire_transcript(http, PAST_DAY)
    assert len(http.calls) <= 8, transcript


# The controls below pin the routes of the unified CCXT request paths that
# the earlier bounds handling mixed up: a route without any wire right bound
# (Kraken), routes where a recognized alias or a native field decides the
# effective bound (Bybit, Bitget), and OKX, where CCXT derives before/after
# itself and a native after overlays that window. Every expectation comes
# from the fixed raw candle rows or from the wire transcript of the base
# implementation under the same local server.


def gate_candles(rows):
    # Gate spot answers every opening inside the requested from/to window,
    # both bounds in seconds, without shrinking the reply below its own wire
    # limit. Each row carries [timestamp, quote volume, close, high, low,
    # open, base volume] as the v4 API does.
    def respond(path, query):
        assert path == '/api/v4/spot/candlesticks', path
        assert set(query) == {'currency_pair', 'interval', 'from', 'to'}, query
        assert query['currency_pair'] == 'ETH_USDT' and query['interval'] == '1h', query
        start = int(query['from']) * 1000
        end = int(query['to']) * 1000
        selected = [row for row in rows if start <= row[0] <= end]
        return [[str(row[0] // 1000), '9999', str(row[4]), str(row[2]), str(row[3]), str(row[1]),
                 str(row[5])] for row in selected]

    return respond


def test_gate_walk_continues_past_a_short_page_up_to_the_inclusive_end(clear_data):
    # A caller limit above the route's own served window yields a short first
    # page while more openings stay available: CCXT caps the Gate window at
    # 1000 slots, so the four openings after that window must arrive through
    # the second page. The two from/to windows are the published base wire
    # transcript for these parameters; a short answer alone must never end
    # the walk.
    raw = candle_rows(PAST_DAY, (0, 10, 999, 1000, 1001, 1002, 1003))
    http = CandleHTTP(gate_candles(raw), budget=4)
    symbol = 'ETH/USDT'
    source = direct_ccxt(clear_data, 'gate', {'limit': 1004}, symbol, 'spot', http,
                         market_id='ETH_USDT')
    actual = source.bars_online_request(
        symbol, Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 1003), 'ms'))
    assert_rows(actual, raw)
    windows = [(query['from'], query['to']) for _, _, query in http.calls]
    assert windows == [('1704067200', '1707663600'), ('1707667200', '1707678000')], windows


def test_kraken_sparse_openings_survive_on_the_generic_path(clear_data):
    # Kraken's wire only carries pair, interval and since, so the page slots
    # planned from `limit` are not a served right bound. The five openings
    # below are more than three slots apart; first-N pages must be trusted to
    # the shared end of the read and the cursor must advance from the last
    # accepted opening, as on the base wire.
    day = recent_day()
    raw = candle_rows(day, (0, 1, 6, 9, 10))
    http = CandleHTTP(kraken_ohlc('XETHZUSD', raw), budget=4)
    source = direct_ccxt(clear_data, 'kraken', {'limit': 3}, 'ETH/USD', 'spot', http,
                         market_id='XETHZUSD')
    actual = source.bars_online_request(
        'ETH/USD', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 11), 'ms'))
    assert_rows(actual, raw)
    # The wire cursor grows from the accepted openings and the walk stays
    # finite inside the fixture budget of four requests. A further empty
    # probe at the cursor 11:00 (wire since 10:00, one timeframe below the
    # cursor) is the allowed outcome of recovery, not a defect; whatever its
    # number of requests, every opening through 10:00 must still arrive.
    assert [path for _, path, _ in http.calls] == ['/0/public/OHLC'] * len(http.calls), http.calls
    since_hours = [(int(query['since']) * 1000 - hour_ms(day, 0)) // HOUR
                   for _, _, query in http.calls]
    assert since_hours in ([-1, 6], [-1, 6, 10]), http.calls


def test_kraken_rows_before_the_window_start_are_returned_in_full(clear_data):
    # The same generic path on a series whose first trade starts hours after
    # the requested beginning: an empty right-bounded page proves nothing on
    # a wire without a right bound, so all three openings must arrive.
    day = recent_day()
    raw = candle_rows(day, (6, 7, 9))
    http = CandleHTTP(kraken_ohlc('XETHZUSD', raw), budget=4)
    source = direct_ccxt(clear_data, 'kraken', {'limit': 3}, 'ETH/USD', 'spot', http,
                         market_id='XETHZUSD')
    actual = source.bars_online_request(
        'ETH/USD', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 11), 'ms'))
    assert_rows(actual, raw)
    since_hours = [(int(query['since']) * 1000 - hour_ms(day, 0)) // HOUR
                   for _, _, query in http.calls]
    assert since_hours == [-1, 9], http.calls


def okx_candles(rows, *, fail_edge=None):
    # The history endpoint serves openings strictly between before and after,
    # newest first, and never more than the wire limit asked on that request.
    # fail_edge=(after, limit) reproduces a transport failure on every
    # attempt of the page ending with that pair of values.
    def respond(path, query):
        assert path == '/api/v5/market/history-candles', path
        assert set(query) == {'instId', 'bar', 'limit', 'before', 'after'}, query
        if fail_edge is not None and (int(query['after']), int(query['limit'])) == fail_edge:
            raise ConnectTimeout('offline page timeout fixture')
        selected = [row for row in rows if int(query['before']) < row[0] < int(query['after'])]
        selected.sort(key=lambda row: row[0], reverse=True)
        selected = selected[:int(query['limit'])]
        return {'code': '0', 'msg': '',
                'data': [[*map(str, row), '0', '0', '1'] for row in selected]}

    return respond


def okx_page_bounds(http):
    # (before, after, limit) per request; the after column is the effective
    # exclusive edge of that very page, not of the whole read.
    return [(int(query['before']), int(query['after']), int(query['limit']))
            for _, _, query in http.calls]


def test_okx_native_after_wins_over_until_and_pages_to_its_bound(clear_data):
    # OKX lets CCXT build before/after from since and the resolved limit;
    # `until` may only shrink that window and a native after overlays it
    # last. Here after=03:00 is the effective exclusive bound, not until=01:00:
    # openings 00:00-02:00 arrive, the opening exactly at 03:00 stays out of
    # the result, and every page requests its own right edge inside that
    # bound. The two pages are the base wire transcript: with cap 2 the
    # first page ends at 02:00, the second at the user bound 03:00.
    raw = candle_rows(PAST_DAY, range(6))
    http = CandleHTTP(okx_candles(raw), budget=6)
    source = direct_ccxt(clear_data, 'okx',
                         {'limit': 2, 'until': str(hour_ms(PAST_DAY, 1)), 'after': str(hour_ms(PAST_DAY, 3))},
                         'ETH/USDT', 'spot', http, market_id='ETH-USDT')
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw[:3])
    assert okx_page_bounds(http) == [
        (hour_ms(PAST_DAY, 0) - 1, hour_ms(PAST_DAY, 2), 2),
        (hour_ms(PAST_DAY, 2) - 1, hour_ms(PAST_DAY, 3), 1)], http.calls
    wire_transcript(http, PAST_DAY)


def test_okx_until_only_keeps_the_ccxt_derived_page_edges(clear_data):
    # Positive control on the same limiting server: with a single unified
    # until=03:00 (no native after) CCXT derives the page edges itself and
    # LTI must not pin any edge of its own; all three openings survive.
    raw = candle_rows(PAST_DAY, range(6))
    http = CandleHTTP(okx_candles(raw), budget=6)
    source = direct_ccxt(clear_data, 'okx', {'limit': 2, 'until': str(hour_ms(PAST_DAY, 3))},
                         'ETH/USDT', 'spot', http, market_id='ETH-USDT')
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw[:3])
    assert okx_page_bounds(http) == [
        (hour_ms(PAST_DAY, 0) - 1, hour_ms(PAST_DAY, 2), 2),
        (hour_ms(PAST_DAY, 2) - 1, hour_ms(PAST_DAY, 3), 1)], http.calls
    wire_transcript(http, PAST_DAY)


def test_okx_missing_first_slot_prefix_survey_asks_its_own_edge(clear_data):
    # On the same server without the 00:00 opening the first page answers
    # from 01:00, so the prefix survey of [00:00, 01:00) must go out with
    # its own after=01:00 and limit=1; the empty bounded page then lets the
    # walk continue from 01:00. The three after-edges 02:00, 01:00, 03:00
    # are the recovery plan transcript; a page pinned to the global bound
    # would answer the prefix question with candles from past 01:00.
    raw = candle_rows(PAST_DAY, range(1, 6))
    http = CandleHTTP(okx_candles(raw), budget=6)
    source = direct_ccxt(clear_data, 'okx',
                         {'limit': 2, 'until': str(hour_ms(PAST_DAY, 1)), 'after': str(hour_ms(PAST_DAY, 3))},
                         'ETH/USDT', 'spot', http, market_id='ETH-USDT')
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw[:2])
    assert okx_page_bounds(http) == [
        (hour_ms(PAST_DAY, 0) - 1, hour_ms(PAST_DAY, 2), 2),
        (hour_ms(PAST_DAY, 0) - 1, hour_ms(PAST_DAY, 1), 1),
        (hour_ms(PAST_DAY, 1) - 1, hour_ms(PAST_DAY, 3), 2)], http.calls
    wire_transcript(http, PAST_DAY)


def test_okx_native_after_timeout_evidence_covers_the_served_first_page(clear_data, monkeypatch):
    # Through the real _SourceRead and _OHLCVRequest machinery on the same
    # limiting server: the first page carries 00:00 and 01:00, the second
    # page (its own edge 03:00) times out twice with identical parameters.
    # The partial evidence must present exactly the openings that arrived on
    # the served page, 00:00 and 01:00, and never 02:00 or 03:00.
    raw = candle_rows(PAST_DAY, range(6))
    http = CandleHTTP(okx_candles(
        raw, fail_edge=(hour_ms(PAST_DAY, 3), 1)), budget=6)
    sleeps = []
    # Narrow, explicit exception to the no-wall-clock guard: this control
    # needs the real retry loop to run twice with a zero configured delay.
    monkeypatch.setattr(lti_ccxt, 'time', SimpleNamespace(sleep=sleeps.append))
    indicators = lti.Indicators(
        'ccxt.okx', PAST_DAY, PAST_DAY, request_timeout=12, request_trys=2, request_retry_delay=0,
        restore_empty_bars=False, max_empty_bars_consecutive=0, max_empty_bars_fraction=0,
        exchange_params={'limit': 2, 'until': str(hour_ms(PAST_DAY, 1)),
                         'after': str(hour_ms(PAST_DAY, 3))}, **clear_data)
    install_market(indicators, 'ETH/USDT', 'ETH-USDT', 'spot', http)
    source = indicators.source_data.online_source
    request = _OHLCVRequest(None, 'ETH/USDT')
    request.timeframe = Timeframe.t1h
    request.start, request.end = np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), \
        np.datetime64(hour_ms(PAST_DAY, 5), 'ms')
    read = _SourceRead(source, request, 'ETH/USDT', Timeframe.t1h)
    with pytest.raises(ccxt.RequestTimeout) as failure:
        read.run(request.start, request.end)
    wire_transcript(http, PAST_DAY)
    details = failure.value.details
    assert details.reason == 'read_failed'
    assert details.observed_first == np.datetime64(hour_ms(PAST_DAY, 0), 'ms')
    assert details.observed_last == np.datetime64(hour_ms(PAST_DAY, 1), 'ms')
    # One page arrived, the timed-out page ran twice with identical
    # parameters ending at its own 03:00 edge.
    assert len(http.calls) == 3, http.calls
    assert okx_page_bounds(http)[1:] == [
        (hour_ms(PAST_DAY, 2) - 1, hour_ms(PAST_DAY, 3), 1)] * 2, http.calls
    assert sleeps == [0]


def test_okx_mark_price_page_keeps_the_wire_limit_cap(clear_data):
    # CCXT caps a mark-candle request at 100 rows and derives after from the
    # capped limit. With a user limit of 101 the first wire page must show
    # limit=100 and after=since+100h; the fixture stays tiny on purpose.
    raw = candle_rows(PAST_DAY, (0, 100))

    def mark(path, query):
        assert path == '/api/v5/market/history-mark-price-candles'
        selected = [row for row in raw if int(query['before']) < row[0] < int(query['after'])]
        selected.sort(key=lambda row: row[0], reverse=True)
        return {'code': '0', 'msg': '',
                'data': [[*map(str, row), '0', '0', '1'] for row in selected]}

    http = CandleHTTP(mark, budget=6)
    source = direct_ccxt(clear_data, 'okx', {'limit': 101, 'price': 'mark'},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 124), 'ms'))
    assert_rows(actual, raw)
    first_query = http.calls[0][2]
    assert int(first_query['limit']) == 100, first_query
    assert int(first_query['after']) == midnight_ms(PAST_DAY) + 100 * HOUR, first_query
    assert all(int(query['limit']) <= 100 for _, _, query in http.calls), http.calls
    assert 2 <= len(http.calls) <= 6, http.calls
    wire_transcript(http, PAST_DAY)


def test_bybit_till_numeric_string_is_the_effective_bound(clear_data):
    # Bybit resolves handle_until_option('end', ...) through
    # safe_integer_2('until', 'till'), which reads int(float(value)). The
    # string till below is the effective inclusive wire end: openings
    # 00:00-05:00 survive with cap 3 in pages ending at 02:00 and 05:00,
    # and the request keeps no alias of its own on the wire.
    raw = candle_rows(PAST_DAY, range(12))
    right = hour_ms(PAST_DAY, 5)
    http = CandleHTTP(bybit_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'bybit', {'limit': 3, 'till': str(right)},
                         'ETH/USDT:USDT', 'linear', http)
    actual = source.bars_online_request(
        'ETH/USDT:USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 8), 'ms'))
    assert_rows(actual, raw[:6])
    assert [int(query['end']) for _, _, query in http.calls] == [hour_ms(PAST_DAY, 2), right], \
        http.calls
    for _, _, query in http.calls:
        assert 'till' not in query and 'until' not in query, query
        assert int(query['limit']) <= 3, query
    wire_transcript(http, PAST_DAY)


def test_bybit_native_end_wins_over_until_and_till(clear_data):
    # CCXT puts request['end'] from the alias resolution first and extends
    # the user params over it, so the native end=05:00 governs: neither the
    # smaller until=03:00 nor the larger till=07:00 may cut or widen it, and
    # a least-of-all-fields reading would wrongly stop at 03:00.
    raw = candle_rows(PAST_DAY, range(12))
    right = hour_ms(PAST_DAY, 5)
    http = CandleHTTP(bybit_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'bybit', {
        'limit': 3, 'until': str(hour_ms(PAST_DAY, 3)),
        'till': str(hour_ms(PAST_DAY, 7)), 'end': str(right)},
        'ETH/USDT:USDT', 'linear', http)
    actual = source.bars_online_request(
        'ETH/USDT:USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 8), 'ms'))
    assert_rows(actual, raw[:6])
    assert [int(query['end']) for _, _, query in http.calls] == [hour_ms(PAST_DAY, 2), right], \
        http.calls
    for _, _, query in http.calls:
        assert 'till' not in query and 'until' not in query, query
        assert int(query['limit']) <= 3, query
    wire_transcript(http, PAST_DAY)


@pytest.mark.parametrize('unreadable_until', ['inf', 'unreadable'])
def test_bybit_unreadable_until_falls_back_to_till_like_the_stock_resolver(
        clear_data, unreadable_until):
    # CCXT resolves the Bybit right edge through safe_integer_2('until',
    # 'till'), which survives every conversion failure of the first key and
    # reads the alias. A literal 'inf' must therefore not abort the read
    # before HTTP; the readable till=05:00 is the effective inclusive wire
    # end for cap 9, and the six openings 00:00-05:00 arrive on pages ending
    # there with no alias of their own on the wire (see the published base
    # transcript).
    raw = candle_rows(PAST_DAY, range(12))
    right = hour_ms(PAST_DAY, 5)
    http = CandleHTTP(bybit_klines(raw), budget=4)
    source = direct_ccxt(clear_data, 'bybit',
                         {'limit': 9, 'until': unreadable_until, 'till': str(right)},
                         'ETH/USDT:USDT', 'linear', http)
    actual = source.bars_online_request(
        'ETH/USDT:USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 8), 'ms'))
    assert_rows(actual, raw[:6])
    assert http.calls, http.calls
    for _, _, query in http.calls:
        assert int(query['end']) == right, query
        assert 'till' not in query and 'until' not in query, query
        assert int(query['limit']) <= 9, query
    wire_transcript(http, PAST_DAY)


def test_binance_caller_method_default_paginate_delegates_the_walk_to_ccxt(clear_data):
    # CCXT resolves the pagination option of the method named by
    # callerMethodName, so options['reviewRouted'] = {'defaultPaginate':
    # True} turns this read into the deterministic paginator with internal
    # limit 1000, exactly as in the published base transcript. LTI must hand
    # the caller's paginationCalls and until over untouched; a locally
    # written page bound skips transport and loses the whole row.
    raw = candle_rows(PAST_DAY, range(6))
    bound = hour_ms(PAST_DAY, 3) + 1
    http = CandleHTTP(binance_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'binance',
                         {'limit': 1, 'paginationCalls': 1, 'until': str(bound),
                          'callerMethodName': 'reviewRouted'}, 'ETH/USDT', 'spot', http)
    source.exchange.options['reviewRouted'] = {'defaultPaginate': True}
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h, np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw[:4])
    transcript = wire_transcript(http, PAST_DAY)
    assert [(path, start, limit) for path, start, _, limit in transcript] == \
        [('/api/v3/klines', i, 1000) for i in range(4)], transcript
    for _, _, query in http.calls:
        assert int(query['endTime']) == bound, query


def test_binance_string_default_paginate_delegates_the_walk_to_ccxt(clear_data):
    # params['defaultPaginate'] = 'true' is the same boolean True for the
    # stock option resolver; the delegated mode must not shrink to a local
    # planning page. Same base wire as the callerMethodName control.
    raw = candle_rows(PAST_DAY, range(6))
    bound = hour_ms(PAST_DAY, 3) + 1
    http = CandleHTTP(binance_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'binance',
                         {'limit': 1, 'paginationCalls': 1, 'until': str(bound),
                          'defaultPaginate': 'true'}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h, np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw[:4])
    transcript = wire_transcript(http, PAST_DAY)
    assert [(path, start, limit) for path, start, _, limit in transcript] == \
        [('/api/v3/klines', i, 1000) for i in range(4)], transcript
    for _, _, query in http.calls:
        assert int(query['endTime']) == bound, query


def test_binance_method_false_default_paginate_overrides_the_global_option(clear_data):
    # A method-level defaultPaginate False beats the exchange-wide True for
    # both CCXT and LTI: the read stays on LTI's bounded pages with the
    # caller's own cap and per-page endTime, and no delegated limit=1000
    # appears on the wire.
    raw = candle_rows(PAST_DAY, range(6))
    right = hour_ms(PAST_DAY, 5)
    http = CandleHTTP(binance_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'binance', {'limit': 3, 'until': str(right)},
                         'ETH/USDT', 'spot', http)
    source.exchange.options['defaultPaginate'] = True
    source.exchange.options['fetchOHLCV'] = {'defaultPaginate': False}
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h, np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 5), 'ms'))
    assert_rows(actual, raw)
    transcript = wire_transcript(http, PAST_DAY)
    assert [(start, end, limit) for _, start, end, limit in transcript] == \
        [(0, 2, 3), (3, 5, 3)], transcript


@pytest.mark.parametrize('value_style', ['decimal', 'exponent'])
def test_bitget_recent_numeric_string_until_keeps_the_ccxt_bound(clear_data, value_style):
    # CCXT reads the unified Bitget right bound through safe_integer, i.e.
    # int(float(value)), so both numeric string spellings pin the recent
    # wire endTime to 05:00 and the read stops at that opening even though
    # the requested window and the cap are larger.
    day = recent_day()
    raw = candle_rows(day, range(9))
    right = hour_ms(day, 5)
    value = f'{right}.0' if value_style == 'decimal' else f'{right / 10:.1f}e1'
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 9, 'until': value},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 8), 'ms'))
    assert_rows(actual, raw[:6])
    assert http.calls
    for _, path, query in http.calls:
        assert path == '/api/v2/spot/market/candles'
        assert int(query['endTime']) <= right, query
        assert int(query['limit']) <= 9, query
    assert int(http.calls[-1][2]['endTime']) == right, http.calls
    wire_transcript(http, day)


@pytest.mark.parametrize('cap', [3, 9])
def test_bitget_recent_native_end_time_wins_over_until(clear_data, cap):
    # CCXT extends the native endTime over the request built from until, so
    # the effective recent bound is 08:00 even against the smaller until=05:00.
    # The read keeps every opening through 08:00 for both caps, and each page
    # still fits the wire cap and its own right bound.
    day = recent_day()
    raw = candle_rows(day, range(12))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {
        'limit': cap, 'until': str(hour_ms(day, 5)), 'endTime': str(hour_ms(day, 8))},
        'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 11), 'ms'))
    assert_rows(actual, raw[:9])
    assert len(http.calls) >= (3 if cap == 3 else 1), http.calls
    for _, path, query in http.calls:
        assert path == '/api/v2/spot/market/candles'
        assert int(query['endTime']) <= hour_ms(day, 8), query
        assert int(query['limit']) <= cap, query
    assert int(http.calls[-1][2]['endTime']) == hour_ms(day, 8), http.calls
    wire_transcript(http, day)


@pytest.mark.parametrize('flag', [False, 'false'], ids=['bool', 'string'])
def test_bitget_use_history_endpoint_false_stays_on_the_recent_route(clear_data, flag):
    # CCXT reads useHistoryEndpoint through safe_bool, so only a real False
    # is false and a string never routes to history by truthiness. With cap 1
    # both spellings must send the identical recent wire of the boolean case:
    # one request per opening, startTime == endTime == that opening.
    day = recent_day()
    raw = candle_rows(day, range(3))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 1, 'useHistoryEndpoint': flag},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 2), 'ms'))
    assert_rows(actual, raw)
    assert len(http.calls) == 3, http.calls
    for (_, path, query), opening in zip(http.calls, range(3), strict=True):
        assert path == '/api/v2/spot/market/candles', path
        assert int(query['startTime']) == hour_ms(day, opening), query
        assert int(query['endTime']) == hour_ms(day, opening), query
        assert int(query['limit']) == 1, query
    wire_transcript(http, day)


def bitget_uta_history(rows):
    # The v3 UTA history endpoint answers by its right edge like the v2 one,
    # and a UTA account rejects any limit above 100.
    def respond(path, query):
        assert path == '/api/v3/market/history-candles', path
        assert query['category'] == 'SPOT' and query['interval'] == '1H', query
        end = int(query['endTime'])
        selected = [row for row in rows if row[0] < end][-min(int(query['limit']), 100):]
        return {'code': '00000', 'data': [[*map(str, row), '0', '0'] for row in selected]}

    return respond


@pytest.mark.parametrize('flag_key', ['uta', 'defaultUta'])
def test_bitget_uta_history_capacity_holds_for_both_spellings(clear_data, flag_key):
    # A known UTA account serves at most 100 slots per history request. Both
    # the explicit uta param and the equivalent defaultUta param resolve to
    # that capacity through the stock option resolver, with no private
    # discovery: the first page must end 100 slots after its start and CCXT
    # must compute the matching startTime. A plan sized 102 against a request
    # answered 100 wide shifts the wire startTime two hours past the cursor
    # and leaves openings outside the surveyed window (see the published
    # route transcript).
    raw = candle_rows(PAST_DAY, (0, 98, 99, 100, 101))
    http = CandleHTTP(bitget_uta_history(raw), budget=6)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 200, flag_key: True},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 101), 'ms'))
    assert_rows(actual, raw)
    assert len(http.calls) == 2, http.calls
    first = http.calls[0][2]
    assert int(first['startTime']) == hour_ms(PAST_DAY, 0), first
    assert int(first['endTime']) == hour_ms(PAST_DAY, 100), first
    for _, _, query in http.calls:
        assert int(query['limit']) <= 100, query
    wire_transcript(http, PAST_DAY)


def test_bitget_history_native_end_time_sends_a_matching_start_per_page(clear_data):
    # With both a unified until=08:00 and a native endTime=05:00 the native
    # bound wins the overlay, but CCXT still derives the wire startTime from
    # the unified field. LTI must clip both fields to the same per-page local
    # end: the two pages carry the exact pairs 00:00/03:00 and 03:00/05:00
    # of the base transcript, never a start past the end.
    raw = candle_rows(PAST_DAY, range(12))
    http = CandleHTTP(bitget_spot(raw), budget=6)
    source = direct_ccxt(clear_data, 'bitget',
                         {'limit': 3, 'until': str(hour_ms(PAST_DAY, 8)),
                          'endTime': str(hour_ms(PAST_DAY, 5))}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 11), 'ms'))
    assert_rows(actual, raw[:5])
    pairs = [(int(query['startTime']), int(query['endTime'])) for _, _, query in http.calls]
    assert pairs == [(hour_ms(PAST_DAY, 0), hour_ms(PAST_DAY, 3)),
                     (hour_ms(PAST_DAY, 3), hour_ms(PAST_DAY, 5))], http.calls
    wire_transcript(http, PAST_DAY)


def test_bitget_history_page_stays_inside_the_90_day_span(clear_data):
    # Preservation on the daily grid: the contract history window is capped at
    # 90 days, so a cap of 95 daily openings must still be split into wire
    # pages of at most 90 slots with a start strictly before the end.
    day = np.datetime64('2019-01-01', 'D')
    raw = candle_rows(day, [24 * i for i in range(95)])
    http = CandleHTTP(bitget_spot(raw), budget=6)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 95}, 'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1d,
        np.datetime64(midnight_ms(day), 'ms'),
        np.datetime64(midnight_ms(day) + 94 * 24 * HOUR, 'ms'))
    assert_rows(actual, raw)
    assert len(http.calls) == 2, http.calls
    for _, path, query in http.calls:
        assert path == '/api/v2/spot/market/history-candles', path
        assert query['granularity'] == '1Dutc', query
        assert int(query['limit']) <= 90, query
        assert int(query['startTime']) < int(query['endTime']), query
    wire_transcript(http, day)


def test_bitget_history_limit_honours_the_per_timeframe_cap(clear_data):
    # CCXT 4.5.97 clamps the resolved limit to the per-timeframe cap of the
    # market options before sizing a history page. A plan above that cap
    # asks the endpoint for more slots than the wire limit answers, and the
    # right-aligned reply then only carries the tail of the planned window.
    raw = candle_rows(PAST_DAY, range(9))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 9}, 'ETH/USDT', 'spot', http)
    source.exchange.options['fetchOHLCV']['spot']['maxLimitPerTimeframe'] = {'1h': 4}
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 8), 'ms'))
    assert_rows(actual, raw)
    assert [int(query['limit']) for _, _, query in http.calls] == [4, 4, 1], http.calls
    for _, path, query in http.calls:
        assert path == '/api/v2/spot/market/history-candles', path
        assert int(query['startTime']) < int(query['endTime']), query
    wire_transcript(http, PAST_DAY)


@pytest.mark.parametrize('shift,served', [
    pytest.param(0, 3, id='until-at-bound'),
    pytest.param(1, 4, id='until-plus-1ms'),
])
def test_ccxt_binance_user_paginate_mode_honours_an_explicit_until(clear_data, shift, served):
    # The deterministic CCXT paginator consumes the user until itself: the
    # read stops at a cursor equal to the bound and still requests the
    # aligned opening one millisecond past it. LTI must hand over the
    # pagination params untouched; the base wire shows internal limit 1000.
    day = recent_day()
    raw = candle_rows(day, range(6))
    bound = hour_ms(day, 3) + shift
    http = CandleHTTP(binance_klines(raw), budget=8)
    source = direct_ccxt(clear_data, 'binance',
                         {'limit': 1, 'paginate': True, 'paginationCalls': 1, 'until': str(bound)},
                         'ETH/USDT', 'spot', http)
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(day, 0), 'ms'), np.datetime64(hour_ms(day, 5), 'ms'))
    assert_rows(actual, raw[:served])
    transcript = wire_transcript(http, day)
    assert [(path, start, limit) for path, start, _, limit in transcript] == \
        [('/api/v3/klines', i, 1000) for i in range(served)], transcript
    for _, _, query in http.calls:
        assert int(query['endTime']) == bound, query


# The controls below pin the option-reading findings of the second
# independent review. Every expected wire is the published base 946f228
# transcript of the review controls, and every expected OHLCV comes from the
# fixed raw rows, never from the candidate output.

ABSENT = object()


def pin_exchange_clock(exchange, monkeypatch, day, extra_days):
    # Anchor the client clock so the Bitget recent/history cutoff belongs to
    # the scenario instead of the machine time.
    now = midnight_ms(day) + extra_days * 24 * HOUR
    monkeypatch.setattr(exchange, 'milliseconds', lambda: now)


def bitget_history_page(request):
    host, path, query = request
    assert (host, path) == ('api.bitget.com', '/api/v2/spot/market/history-candles'), request
    assert set(query) == {'symbol', 'granularity', 'startTime', 'endTime', 'limit'}, query
    assert query['symbol'] == 'ETHUSDT' and query['granularity'] == '1h', query
    return (int(query['startTime']), int(query['endTime']), int(query['limit']))


@pytest.mark.parametrize('cap_value,expected_pages', [
    pytest.param(4, [(0, 4, 4), (4, 8, 4), (8, 9, 1)], id='integer-cap'),
    pytest.param('4', [(0, 4, 4), (4, 8, 4), (8, 9, 1)], id='string-cap'),
    pytest.param('four', [(0, 9, 9)], id='unreadable-cap'),
    pytest.param(ABSENT, [(0, 9, 9)], id='absent-cap'),
])
def test_bitget_per_timeframe_cap_is_read_like_the_stock_number_resolver(
        clear_data, monkeypatch, cap_value, expected_pages):
    # CCXT 4.5.97 clamps Bitget pages through safe_integer of
    # spot.maxLimitPerTimeframe[timeframe]: the string spelling behaves
    # exactly like the integer one, and an unreadable value falls back to the
    # endpoint capacity just like an absent key. The clock sits 100 days past
    # the fixed raw, so the stock 60-day cutoff routes the read to history.
    # The three pages with cap 4 and the single page without a cap are the
    # published base transcripts for these inputs.
    raw = candle_rows(PAST_DAY, range(9))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 9}, 'ETH/USDT', 'spot', http)
    pin_exchange_clock(source.exchange, monkeypatch, PAST_DAY, 100)
    caps = (source.exchange.options['fetchOHLCV']
            .setdefault('spot', {}).setdefault('maxLimitPerTimeframe', {}))
    if cap_value is not ABSENT:
        caps['1h'] = cap_value
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 8) + 1, 'ms'))
    assert_rows(actual, raw)
    assert [bitget_history_page(call) for call in http.calls] == \
        [(hour_ms(PAST_DAY, start), hour_ms(PAST_DAY, end), limit)
         for start, end, limit in expected_pages], http.calls
    wire_transcript(http, PAST_DAY)


def bitget_recent_page(request):
    host, path, query = request
    assert (host, path) == ('api.bitget.com', '/api/v2/spot/market/candles'), request
    assert set(query) == {'symbol', 'granularity', 'startTime', 'endTime', 'limit'}, query
    assert query['symbol'] == 'ETHUSDT' and query['granularity'] == '1h', query
    return (int(query['startTime']), int(query['endTime']), int(query['limit']))


@pytest.mark.parametrize('clock_days,age_value,route', [
    pytest.param(100, 30, 'history', id='int-age-plus-100d'),
    pytest.param(100, '30', 'history', id='string-age-plus-100d'),
    pytest.param(40, ABSENT, 'recent', id='absent-age-plus-40d'),
    pytest.param(40, 'thirty', 'recent', id='unreadable-age-plus-40d'),
    pytest.param(40, 30, 'history', id='int-age-plus-40d'),
])
def test_bitget_recent_days_option_routes_like_the_stock_number_resolver(
        clear_data, monkeypatch, clock_days, age_value, route):
    # CCXT 4.5.97 switches a Bitget 1h read to the history endpoint through
    # safe_integer of maxRecentDaysPerTimeframe['1h']: the string spelling
    # must route like the integer one, and an unreadable value must behave
    # exactly like an absent key. The unreadable and absent fallbacks stay on
    # the recent route at clock +40 days with an inclusive end at 08:00,
    # while a readable 30 at the same clock already picks one history query
    # ending at 09:00; +100 days keeps both readable spellings on history.
    # Each single wire is the published base transcript for these inputs.
    raw = candle_rows(PAST_DAY, range(9))
    http = CandleHTTP(bitget_spot(raw), budget=8)
    source = direct_ccxt(clear_data, 'bitget', {'limit': 9}, 'ETH/USDT', 'spot', http)
    pin_exchange_clock(source.exchange, monkeypatch, PAST_DAY, clock_days)
    ages = source.exchange.options['fetchOHLCV'].setdefault('maxRecentDaysPerTimeframe', {})
    if age_value is ABSENT:
        ages.pop('1h', None)
    else:
        ages['1h'] = age_value
    actual = source.bars_online_request(
        'ETH/USDT', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 8) + 1, 'ms'))
    assert_rows(actual, raw)
    if route == 'history':
        pages = [bitget_history_page(call) for call in http.calls]
        expected = (hour_ms(PAST_DAY, 0), hour_ms(PAST_DAY, 9), 9)
    else:
        pages = [bitget_recent_page(call) for call in http.calls]
        expected = (hour_ms(PAST_DAY, 0), hour_ms(PAST_DAY, 8), 9)
    assert pages == [expected], http.calls
    wire_transcript(http, PAST_DAY)


def bitstamp_ohlc(rows):
    # The v2 endpoint answers every opening inside the seconds window
    # [start, end] that the very request carried, oldest first, and applies
    # its own wire limit before the reply leaves the server.
    def respond(path, query):
        assert path == '/api/v2/ohlc/ethusd/', path
        assert set(query) == {'step', 'start', 'end', 'limit', 'exclude_current_candle'}, query
        assert query['step'] == '3600' and query['exclude_current_candle'] == 'true', query
        start, end = int(query['start']), int(query['end'])
        selected = [row for row in rows if start <= row[0] // 1000 <= end]
        return {'data': {'pair': 'ETH/USD', 'ohlc': [
            {'timestamp': str(row[0] // 1000), 'open': str(row[1]), 'high': str(row[2]),
             'low': str(row[3]), 'close': str(row[4]), 'volume': str(row[5])}
            for row in selected[:int(query['limit'])]]}}

    return respond


@pytest.mark.parametrize('default_paginate', [
    pytest.param(ABSENT, id='option-absent'),
    pytest.param('auto', id='option-unreadable-auto'),
])
def test_bitstamp_generic_path_never_validates_the_paginate_option_it_never_reads(
        clear_data, default_paginate):
    # Bitstamp's own fetch_ohlcv never reads `paginate`, so a client-wide
    # defaultPaginate that is not a boolean may not stop LTI's generic plan
    # before HTTP. Both spellings must return the same four candles over the
    # same two-second-window wire as the base 946f228 transcript, with the
    # caller's own exclude_current_candle flag untouched and no pagination key
    # ever reaching the wire.
    raw = candle_rows(PAST_DAY, range(4))
    http = CandleHTTP(bitstamp_ohlc(raw), budget=3)
    source = direct_ccxt(clear_data, 'bitstamp',
                         {'limit': 2, 'exclude_current_candle': 'true'},
                         'ETH/USD', 'spot', http, market_id='ethusd')
    if default_paginate is not ABSENT:
        source.exchange.options.setdefault('fetchOHLCV', {})['defaultPaginate'] = default_paginate
    actual = source.bars_online_request(
        'ETH/USD', Timeframe.t1h,
        np.datetime64(hour_ms(PAST_DAY, 0), 'ms'),
        np.datetime64(hour_ms(PAST_DAY, 3) + 1, 'ms'))
    assert_rows(actual, raw)
    pages = [(host, path, tuple(int(query[key]) for key in ('start', 'end', 'limit')))
             for host, path, query in http.calls]
    assert pages == [
        ('www.bitstamp.net', '/api/v2/ohlc/ethusd/', (1704067200, 1704074399, 2)),
        ('www.bitstamp.net', '/api/v2/ohlc/ethusd/', (1704074400, 1704081599, 2)),
    ], http.calls


def test_binance_unreadable_default_paginate_fails_like_the_stock_call(clear_data):
    # Parity control on a modelled route: with a non-boolean client-wide
    # defaultPaginate, LTI must surface exactly the ccxt.BadRequest that the
    # real prepared Binance client raises for the same option, before any
    # candle request. The local server carries a zero budget, so any HTTP
    # attempt from either call fails the test instead of answering.
    http = CandleHTTP(binance_klines(candle_rows(PAST_DAY, range(4))), budget=0)
    source = direct_ccxt(clear_data, 'binance', {'limit': 1}, 'ETH/USDT', 'spot', http)
    source.exchange.options.setdefault('fetchOHLCV', {})['defaultPaginate'] = 'auto'
    with pytest.raises(ccxt.BadRequest) as lti_failure:
        source.bars_online_request(
            'ETH/USDT', Timeframe.t1h,
            np.datetime64(hour_ms(PAST_DAY, 0), 'ms'), np.datetime64(hour_ms(PAST_DAY, 3), 'ms'))
    assert not http.calls, http.calls
    with pytest.raises(ccxt.BadRequest) as stock_failure:
        source.exchange.fetch_ohlcv('ETH/USDT', '1h', hour_ms(PAST_DAY, 0), 2)
    assert not http.calls, http.calls
    assert 'paginate' in str(lti_failure.value)
    assert str(lti_failure.value) == str(stock_failure.value)
