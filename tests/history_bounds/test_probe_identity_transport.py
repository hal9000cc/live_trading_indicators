"""Series identity, physical send budget, local validation and paginator hygiene.

These controls extend the accepted point-probe suite at the same real-CCXT
HTTP boundary. Every expectation is derived from the fixed raw series and from
the endpoint models shared with the pagination suite, never from adapter
output:

* an answer is evidence only for the requested market, timeframe and candle
  kind. User parameters and redirects may lead to a foreign series whose
  candles share the requested opening times. Those candles cannot prove
  either edge;
* the generic probe's request budget is a limit on physical HTTP sends of its
  cloned transport: redirect hops, CCXT's own retries and failed attempts all
  draw from the same counter, the boundary send is allowed to complete and the
  next one must never start;
* a standard cloned HTTPAdapter may not carry the source's urllib3 retry
  policy into the clone, while the original client keeps its configuration;
* when the planned page excludes the probed opening, CCXT's own local
  parameter validation still runs, so a stock-market ``BadRequest`` stays as
  visible as in a direct call, and a valid request under the same cutoff
  produces no candle HTTP at all;
* delegated-pagination control keys, including their ``default*`` spellings,
  belong to the disabled paginator and must never reach the one-page wire.
"""

import copy
import json
import logging
from urllib.parse import parse_qsl, urlencode, urlsplit

import ccxt
import numpy as np
import pytest
import requests
from requests import Response
from requests.adapters import BaseAdapter, HTTPAdapter
from urllib3.util import Retry

import live_trading_indicators as lti
from live_trading_indicators.datasources.history_bounds import BUDGET
from live_trading_indicators.exceptions import LTIExceptionQuotationDataNotFound

from adapters.test_pagination_http import (
    FIELDS, HOUR, assert_rows, candle_rows, install_market, midnight_ms, recent_day)

from .assertions import assert_bounds

logger = logging.getLogger(__name__)

BITGET_CANDLES = '/api/v2/spot/market/candles'
BITGET_HISTORY = '/api/v2/spot/market/history-candles'
BITGET_V3_CANDLES = '/api/v3/market/candles'
BITGET_MIX_CANDLES = '/api/v2/mix/market/candles'
BITSTAMP_OHLC = '/api/v2/ohlc/ethusd/'

PAGINATOR_KEYS = {'paginate', 'paginationCalls', 'maxEntriesPerRequest', 'maxRetries',
                  'paginationDirection', 'useHistoryEndpointForPagination',
                  'defaultPaginationCalls', 'defaultMaxEntriesPerRequest',
                  'defaultMaxRetries', 'defaultPaginationDirection'}


def series_rows(day, openings, base):
    """Hourly rows with a per-series value fingerprint, built independently."""
    midnight = int(np.datetime64(day, 'D').astype('datetime64[ms]').astype('int64'))
    return [(midnight + off * HOUR, base + i, base + 8 + i, base - 11 + i, base + 3 + i,
             base + 25 + i) for i, off in enumerate(openings)]


def half_hour_rows(day):
    midnight = int(np.datetime64(day, 'D').astype('datetime64[ms]').astype('int64'))
    return [(midnight + i * (HOUR // 2), 201, 202, 200, 201, 3) for i in range(7)]


def json_response(payload, status=200, location=None):
    response = Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    if location is not None:
        response.headers['Location'] = location
    response._content = json.dumps(payload).encode()
    response._content_consumed = True
    return response


def make_tape(respond, record, *, fail_once=None):
    """A local HTTP model whose transcript survives the clone's deep copy.

    ``record`` is a closure over the test's list: deep-copying the mounted
    adapter keeps the function object, so requests sent from the probe's
    cloned transport land in the same transcript.
    """

    class Tape(BaseAdapter):
        fired = False

        def send(self, request, **kwargs):
            assert request.method == 'GET'
            url = urlsplit(request.url)
            query = dict(parse_qsl(url.query))
            if fail_once is not None and not self.fired and fail_once(url.path, query):
                self.fired = True
                record({'path': url.path, 'query': query, 'sender': id(self),
                        'status': 'ConnectTimeout'})
                raise requests.ConnectTimeout('fixture offline')
            payload = respond(url.path, query)
            if isinstance(payload, tuple):
                status, location, body = payload
            else:
                status, location, body = 200, None, payload
            event = {'method': request.method, 'url': request.url, 'path': url.path,
                     'query': query, 'sender': id(self), 'status': status,
                     'location': location, 'raw': body}
            record(event)
            logger.debug('Local HTTP exchange: %s', event)
            response = json_response(body, status=status, location=location)
            response.url = request.url
            response.request = request
            return response

        def close(self):
            pass

    return Tape()


def bitget_series_tape(series, record, *, v3_rows=None, fail_once=None):
    """Bitget v2 recent/history modelled like the pagination suite, keyed by
    the native selectors the wire actually carries, plus a minimal v3 stock
    route used only to prove the original client stays loadable."""

    def respond(path, query):
        if path == BITGET_V3_CANDLES:
            assert v3_rows is not None, path
            assert query['interval'] == '1H' and query['symbol'] == 'ETHUSDT', query
            start = int(query['startTime'])
            selected = [row for row in v3_rows if row[0] == start][:int(query['limit'])]
            return {'code': '00000', 'msg': 'success',
                    'data': [[*map(str, row), '0', '0'] for row in selected]}
        assert path in (BITGET_CANDLES, BITGET_HISTORY), path
        rows = series.get((query['symbol'], query['granularity']), [])
        end = int(query['endTime'])
        start = int(query.get('startTime', 0))
        limit = int(query['limit'])
        if path == BITGET_HISTORY:
            selected = [row for row in rows if row[0] < end][-min(limit, 200):]
        else:
            selected = [row for row in rows if start <= row[0] <= end][-min(limit, 1000):]
        return {'code': '00000', 'msg': 'success', 'requestTime': end,
                'data': [[*map(str, row), '17000', '17000'] for row in selected]}

    return make_tape(respond, record, fail_once=fail_once)


def candle_probes(events):
    return [(event['path'], event['query'], event['sender']) for event in events
            if event['path'] in (BITGET_CANDLES, BITGET_HISTORY)]


def bitget_pool(day, first_hour, last_hour, params=None):
    day_text = str(np.datetime64(day, 'D'))
    return lti.Indicators('ccxt.bitget', f'{day_text}T{first_hour:02d}:00',
                          f'{day_text}T{last_hour:02d}:00', exchange_params=params)


def recent_day_probes(events, day):
    """Two exact-edge probes against the inclusive recent endpoint."""
    probes = candle_probes(events)
    openings = [midnight_ms(day), midnight_ms(day) + 2 * HOUR]
    assert [(path, int(query['limit'])) for path, query, _ in probes] == \
        [(BITGET_CANDLES, 1)] * 2, probes
    assert [int(query['startTime']) for _, query, _ in probes] == openings, probes
    for (_, query, _), opening in zip(probes, openings, strict=True):
        assert opening <= int(query['endTime']) < opening + HOUR, query
    return probes


# --------------------------------------------------------------------------
# R1 · market, timeframe and candle kind
# --------------------------------------------------------------------------

def bitget_raw_rows(events):
    return [tuple(map(int, row[:6])) for event in events for row in event['raw']['data']]


@pytest.mark.parametrize('redirect_to', [
    pytest.param(('SOLUSDT', '1h'), id='foreign-symbol'),
    pytest.param(('ETHUSDT', '30min'), id='foreign-timeframe'),
    pytest.param(('ETHUSDT', '1h'), id='same-request'),
    pytest.param(None, id='direct-target'),
])
def test_bitget_candle_redirect_cannot_prove_a_foreign_series(monkeypatch, redirect_to):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    target = ('ETHUSDT', '1h')
    served = redirect_to or target
    series = {target: [] if served != target else series_rows(day, range(4), 500),
              ('SOLUSDT', '1h'): series_rows(day, range(4), 1200),
              ('ETHUSDT', '30min'): half_hour_rows(day)}
    events = []
    redirected_edges = set()
    direct_reply = bitget_responder(series)

    def respond(path, query):
        assert path == BITGET_CANDLES, (path, query)
        start = query['startTime']
        if redirect_to and start not in redirected_edges:
            redirected_edges.add(start)
            redirected = {**query, 'symbol': served[0], 'granularity': served[1]}
            return 302, f'{path}?{urlencode(redirected)}', {'data': []}
        return direct_reply(path, query)

    transport = make_tape(respond, events.append)
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source

    result = pool.history_bounds('ETH/USDT', '1h')
    logger.debug('Original sender=%s, series=%s, bounds=%s', id(transport), series, result)

    assert [event['status'] for event in events] == ([302, 200] * 2 if redirect_to else [200, 200])
    assert len({event['sender'] for event in events}) == 1
    assert all(event['sender'] != id(transport) for event in events)
    assert source.exchange.session.get_adapter('https://api.bitget.com') is transport
    assert source.exchange_params == {}
    initial = events[::2] if redirect_to else events
    for _path, query, _sender in recent_day_probes(initial, day):
        assert (query['symbol'], query['granularity']) == target
    if redirect_to:
        final = events[1::2]
        assert bitget_raw_rows(initial) == []
        for first, last in zip(initial, final, strict=True):
            assert last['query'] == {**first['query'], 'symbol': served[0],
                                     'granularity': served[1]}
            assert last['url'] == f"https://{urlsplit(first['url']).netloc}{first['location']}"
            if served == target:
                assert last['url'] == first['url']
    else:
        final = initial
    openings = {midnight_ms(day), midnight_ms(day) + 2 * HOUR}
    expected = [row for row in series[served] if row[0] in openings]
    assert len(expected) == 2 and bitget_raw_rows(final) == expected

    if served != target:
        assert_bounds(result, 'unknown')
    else:
        assert_bounds(result, 'known', f'{day}T00:00', f'{day}T02:00')


@pytest.mark.parametrize('native', [
    # The wire replaces the resolved market id; the candles answer SOLUSDT.
    pytest.param({'symbol': 'SOLUSDT'}, id='foreign-symbol'),
    # The wire replaces the route's timeframe code; the candles answer 30min.
    pytest.param({'granularity': '30min'}, id='foreign-granularity'),
])
def test_foreign_native_selectors_cannot_prove_the_requested_series(
        monkeypatch, native):
    # ETHUSDT/1h, the only series the public call asks about, is empty. The
    # foreign series carries openings exactly at both hourly interval edges,
    # so timestamps alone cannot tell the series apart; on the reviewed
    # candidate these replies produced known(00:00, 02:00).
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    series = {('ETHUSDT', '1h'): [],
              ('SOLUSDT', '1h'): series_rows(day, range(4), 1200),
              ('ETHUSDT', '30min'): half_hour_rows(day)}
    params_before = dict(native)
    symbol = params_before.get('symbol', 'ETHUSDT')
    granularity = params_before.get('granularity', '1h')
    foreign_rows = series[symbol, granularity]
    events = []
    transport = bitget_series_tape(series, events.append)
    pool = bitget_pool(day, 0, 2, params=native)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')

    # The compatible call itself went out with the user's native selectors:
    # unknown must come from rejecting the answer, never from silently
    # deleting the selectors on the way to the wire.
    probes = recent_day_probes(events, day)
    for _path, query, sender in probes:
        assert (query['symbol'], query['granularity']) == (symbol, granularity), query
        assert sender != id(transport)
    openings = {midnight_ms(day), midnight_ms(day) + 2 * HOUR}
    assert bitget_raw_rows(events) == [row for row in foreign_rows if row[0] in openings]

    # Ordinary loading on the same independent raw keeps honouring the same
    # native params over the original transport.
    def assert_ordinary_wire(new_events):
        assert bitget_raw_rows(new_events) == foreign_rows
        for event in new_events:
            assert event['path'] == BITGET_CANDLES and event['status'] == 200, event
            assert event['sender'] == id(transport), event
            query = event['query']
            assert (query['symbol'], query['granularity']) == (symbol, granularity), event
        assert source.exchange_params == params_before
        assert source.exchange.session.get_adapter('https://api.bitget.com') is transport

    start, end = f'{day}T00:00', f'{day}T01:00'
    before = len(events)
    if granularity == '30min':
        with pytest.raises(LTIExceptionQuotationDataNotFound) as failure:
            pool.OHLCV('ETH/USDT', '1h', start, end)
        assert_ordinary_wire(events[before:])
        logger.debug('Ordinary 1h error over sender %s: %r', id(transport), failure.value)

        before = len(events)
        out = pool.OHLCV('ETH/USDT', '30m', start, end)
        assert_ordinary_wire(events[before:])
        values = tuple(getattr(out, name) for name in FIELDS)
        assert_rows(values, foreign_rows[:3])
        before = len(events)
        reread = pool.OHLCV('ETH/USDT', '30m', start, end)
        assert_rows(tuple(getattr(reread, name) for name in FIELDS), foreign_rows[:3])
        assert len(events) == before
        assert source.exchange_params == params_before
        logger.debug('Ordinary 30m rows=%s, reread sends=%s, params=%s',
                     values, len(events) - before, source.exchange_params)
    else:
        out = pool.OHLCV('ETH/USDT', '1h', start, end)
        assert_ordinary_wire(events[before:])
        values = tuple(getattr(out, name) for name in FIELDS)
        assert_rows(values, foreign_rows[:2])
        logger.debug('Ordinary 1h rows=%s, sender=%s, params=%s',
                     values, id(transport), source.exchange_params)


def test_matching_native_selectors_keep_proving_the_target_series(monkeypatch):
    # The positive twin: selectors that equal the resolved market id and the
    # route's timeframe code must keep the accepted known proof.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    series = {('ETHUSDT', '1h'): candle_rows(day, range(4))}
    events = []
    transport = bitget_series_tape(series, lambda event: events.append(event))
    params = {'symbol': 'ETHUSDT', 'granularity': '1h'}
    pool = bitget_pool(day, 0, 2, params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')
    for _path, query, _sender in recent_day_probes(events, day):
        assert query['symbol'] == 'ETHUSDT' and query['granularity'] == '1h', query

    out = pool.OHLCV('ETH/USDT', '1h', f'{day}T00:00', f'{day}T02:00')
    stamps = out.time.astype('datetime64[ms]').astype('int64')
    assert list(stamps) == [row[0] for row in candle_rows(day, range(3))]
    np.testing.assert_array_equal(out.close, [float(row[4]) for row in candle_rows(day, range(3))])


def test_unverified_alternate_timeframe_selector_stays_unknown(monkeypatch):
    # `interval` is the timeframe selector of Bitget's v3 stock/UTA routes,
    # not of the v2 spot route answered here. Its semantics on this wire are
    # unverified, so the reply of the otherwise correct series proves nothing;
    # the parameter itself must still ride along in the compatible call.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    series = {('ETHUSDT', '1h'): candle_rows(day, range(4))}
    events = []
    transport = bitget_series_tape(series, lambda event: events.append(event))
    pool = bitget_pool(day, 0, 2, params={'interval': '1H'})
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    for _path, query, _sender in candle_probes(events):
        assert query['interval'] == '1H', query
        assert int(query['limit']) == 1, query
    assert source.exchange_params == {'interval': '1H'}


@pytest.mark.parametrize('native, requested, wire', [
    pytest.param({'uta': True, 'category': 'SPOT'}, 'USDT-FUTURES', 'SPOT',
                 id='foreign-category'),
    pytest.param({'uta': True, 'productType': 'SPOT'}, 'USDT-FUTURES', 'SPOT',
                 id='foreign-product-type'),
    pytest.param({'uta': True, 'category': 'USDT-FUTURES'}, 'USDT-FUTURES', 'USDT-FUTURES',
                 id='matching-category'),
    pytest.param({'kLineType': 'mark'}, 'trade', 'mark', id='foreign-kline-type'),
    pytest.param({'price': 'mark'}, 'mark', 'mark', id='unified-mark'),
])
def test_bitget_family_and_candle_kind_must_match_the_public_request(
        monkeypatch, native, requested, wire):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    symbol = 'ETH/USDT:USDT'
    product = 'USDT-FUTURES'
    series = {product: series_rows(day, range(4), 500) if requested == wire else [],
              'SPOT': series_rows(day, range(4), 1700),
              'trade': [], 'mark': series_rows(day, range(4), 2200)}
    params_before = dict(native)
    uta = params_before.get('uta', False)
    endpoint = BITGET_V3_CANDLES if uta else BITGET_MIX_CANDLES
    timeframe_key = 'interval' if uta else 'granularity'
    events = []

    def respond(path, query):
        assert path == endpoint, (path, query)
        selector = query['category'] if uta else query.get('kLineType', 'trade')
        start, end = int(query['startTime']), int(query['endTime'])
        rows = [row for row in series[selector] if start <= row[0] <= end]
        extra_columns = ['17000', '17000', '0'] if uta else ['17000', '17000']
        return {'code': '00000', 'msg': 'success', 'data': [
            [*map(str, row), *extra_columns] for row in rows[-int(query['limit']):]]}

    transport = make_tape(respond, events.append)
    pool = bitget_pool(day, 0, 2, params=native)
    install_market(pool, symbol, 'ETHUSDT', 'linear', transport)
    source = pool.source_data.online_source

    result = pool.history_bounds(symbol, '1h')
    logger.debug('Original sender=%s, params=%s, series=%s, bounds=%s',
                 id(transport), source.exchange_params, series, result)

    openings = [midnight_ms(day), midnight_ms(day) + 2 * HOUR]
    assert len(events) == 2, events
    assert len({event['sender'] for event in events}) == 1
    for event, opening in zip(events, openings, strict=True):
        assert event['sender'] != id(transport) and event['status'] == 200, event
        query = event['query']
        assert query['symbol'] == 'ETHUSDT' and query[timeframe_key] == '1H', query
        assert query['limit'] == '1' and int(query['startTime']) == opening, query
        assert opening <= int(query['endTime']) < opening + HOUR, query
        if uta:
            assert query['category'] == wire, query
        else:
            assert query['productType'] == product and query['kLineType'] == wire, query
    assert bitget_raw_rows(events) == [row for row in series[wire] if row[0] in openings]
    assert source.exchange_params == params_before
    assert source.exchange.session.get_adapter('https://api.bitget.com') is transport

    if requested == wire:
        assert_bounds(result, 'known', f'{day}T00:00', f'{day}T02:00')
    else:
        assert_bounds(result, 'unknown')


@pytest.mark.parametrize('market, symbol, namespace, prefix, endpoint, price, base', [
    pytest.param('spot', 'ETH/USDT', 'public', '/api/v3', 'klines', None, 500, id='spot'),
    pytest.param('linear', 'ETH/USDT:USDT', 'fapiPublic', '/fapi/v1', 'klines', None, 1300,
                 id='linear'),
    pytest.param('linear', 'ETH/USDT:USDT', 'fapiPublic', '/fapi/v1', 'markPriceKlines', 'mark',
                 2300, id='linear-mark'),
])
def test_binance_generic_probe_keeps_the_market_namespace(
        monkeypatch, market, symbol, namespace, prefix, endpoint, price, base):
    monkeypatch.setattr(ccxt.binance, 'enableRateLimit', False)
    day = recent_day()
    raw = series_rows(day, range(4), base)
    events, dispatch = [], []
    real_request = ccxt.binance.request

    def observe_request(exchange, path, api, method, params, **kwargs):
        parts = (api,) if isinstance(api, str) else tuple(api)
        event = (parts, method, path, dict(params))
        dispatch.append(event)
        logger.debug('CCXT dispatch: %s', event)
        return real_request(exchange, path, api, method, params, **kwargs)

    monkeypatch.setattr(ccxt.binance, 'request', observe_request)

    def respond(path, query):
        assert path == f'{prefix}/{endpoint}', (path, query)
        start, end = int(query['startTime']), int(query['endTime'])
        return [list(row) for row in raw if start <= row[0] <= end][:int(query['limit'])]

    transport = make_tape(respond, events.append)
    # Matching custom params select the generic probe even for Binance spot.
    params = {'symbol': 'ETHUSDT'} if price is None else {'symbol': 'ETHUSDT', 'price': price}
    pool = lti.Indicators('ccxt.binance', f'{day}T00:00', f'{day}T02:00', exchange_params=params)
    install_market(pool, symbol, 'ETHUSDT', market, transport)

    result = pool.history_bounds(symbol, '1h')
    logger.debug('Original sender=%s, bounds=%s', id(transport), result)

    assert len(events) == len(dispatch) == 2
    for event, (api, method, path, effective), row in zip(
            events, dispatch, (raw[0], raw[2]), strict=True):
        assert (api, method, path) == ((namespace,), 'GET', endpoint)
        assert event['query'] == {key: str(value) for key, value in effective.items()}
        assert event['query']['symbol'] == 'ETHUSDT' and event['query']['interval'] == '1h'
        assert event['query']['limit'] == '1' and int(event['query']['startTime']) == row[0]
        assert event['status'] == 200 and event['raw'] == [list(row)], event
        assert event['sender'] != id(transport)
    assert_bounds(result, 'known', f'{day}T00:00', f'{day}T02:00')


# --------------------------------------------------------------------------
# R4 · one physical send budget for the cloned transport
# --------------------------------------------------------------------------

def gate_tape(redirect, *, fail_first_contracts):
    """Cold Gate option discovery with 32 underlyings, modelled after the
    published budget trace: 1 currencies + 1 underlyings + 14 contracts
    requests stay inside 16 CCXT fetches without redirects. The transcript
    lives in a closure cell, so sends performed by the probe's cloned
    transport are recorded in the same list."""

    class GateTape(BaseAdapter):
        armed = fail_first_contracts

        def send(self, request, **kwargs):
            assert request.method == 'GET'
            assert len(trace) < 2 * BUDGET + 8, 'runaway transport'
            url = urlsplit(request.url)
            query = dict(parse_qsl(url.query))
            if self.armed and url.path == '/api/v4/options/contracts':
                self.armed = False
                trace.append({'path': url.path, 'query': query,
                              'sender': id(self), 'status': 'ConnectTimeout'})
                raise requests.ConnectTimeout('fixture offline')
            status, location, body = 200, None, None
            if url.path == '/api/v4/spot/currencies':
                body = {}
            elif url.path == '/api/v4/options/underlyings':
                body = [{'name': f'U{i}_USDT'} for i in range(2 * BUDGET)]
            elif url.path == '/api/v4/options/contracts':
                body = []
                if redirect and 'redirected' not in query:
                    status, location = 302, request.url + '&redirected=1'
            else:
                raise AssertionError(url.path)
            trace.append({'path': url.path, 'query': query,
                          'sender': id(self), 'status': status})
            response = json_response(body, status=status, location=location)
            response.url = request.url
            response.request = request
            return response

        def close(self):
            pass

    trace = []
    return GateTape(), trace


@pytest.mark.parametrize('redirect', [
    pytest.param(False, id='no-redirect'),
    pytest.param(True, id='local-302-per-contract-list'),
])
def test_gate_cold_discovery_stops_at_the_physical_send_budget(monkeypatch, redirect):
    # Every HTTP send of the clone's mounted transport draws from the same
    # budget of 16, including each Location hop requests follows inside one
    # CCXT call. The reviewed candidate spent 30 sends on the 302 model while
    # its fetch-level counter still reported 16.
    assert BUDGET == 16  # the production limit is not to be adjusted here
    monkeypatch.setattr(ccxt.gate, 'enableRateLimit', False)
    transport, trace = gate_tape(redirect, fail_first_contracts=False)
    pool = lti.Indicators('ccxt.gate', '2024-01-01', '2024-01-02')
    source = pool.source_data.online_source
    source.exchange.session.mount('https://', transport)
    source.exchange.options['fetchMarkets'] = {'types': ['option']}

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    logger.debug('Gate sends=%s, original sender=%s: %s', len(trace), id(transport), trace)

    assert all(event['sender'] != id(transport) for event in trace), trace
    assert len(trace) == BUDGET, trace
    if redirect:
        # Two metadata requests and seven redirect pairs consume the budget.
        # The final redirected request still completes.
        assert [event['status'] for event in trace] == [200, 200] + [302, 200] * 7
    else:
        # Without redirects the demand is exactly one budget: the 16th allowed
        # send completes and its response is consumed; nothing beyond starts.
        assert all(event['status'] == 200 for event in trace), trace


def test_ccxt_retry_after_timeout_draws_from_the_same_budget(monkeypatch):
    # The first contract-list attempt dies in the local transport; CCXT's own
    # maxRetriesOnFailure replays it. Both the failed attempt and the replay
    # consume the shared budget, so one more unit of demand is cut off at the
    # 16th send and the seventeenth never starts.
    assert BUDGET == 16
    monkeypatch.setattr(ccxt.gate, 'enableRateLimit', False)
    transport, trace = gate_tape(False, fail_first_contracts=True)
    pool = lti.Indicators('ccxt.gate', '2024-01-01', '2024-01-02')
    source = pool.source_data.online_source
    source.exchange.session.mount('https://', transport)
    source.exchange.options['fetchMarkets'] = {'types': ['option']}
    source.exchange.options['maxRetriesOnFailure'] = 1
    source.exchange.options['maxRetriesOnFailureDelay'] = 0

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    logger.debug('Gate sends=%s, original sender=%s: %s', len(trace), id(transport), trace)

    timeouts = [event for event in trace if event['status'] == 'ConnectTimeout']
    assert len(timeouts) == 1, trace
    assert len(trace) == BUDGET, trace
    failed = trace.index(timeouts[0])
    assert trace[failed + 1] == {**timeouts[0], 'status': 200}
    assert trace[-1]['status'] == 200
    assert all(event['sender'] != id(transport) for event in trace), trace


def test_cloned_default_adapter_carries_no_hidden_urllib3_retries(monkeypatch):
    # The mounted transport is a standard requests HTTPAdapter configured
    # with urllib3 retries. Inside the probe the clone must not repeat
    # requests below the counted layer, while the original adapter keeps its
    # configured policy untouched.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    probe_sends = []

    class CloneTape(HTTPAdapter):
        responder = None  # bound below; a class attribute survives the deepcopy

        def send(self, request, **kwargs):
            url = urlsplit(request.url)
            query = dict(parse_qsl(url.query))
            probe_sends.append({'sender': id(self), 'path': url.path,
                                'total': getattr(self.max_retries, 'total', None),
                                'status_forcelist': sorted(
                                    self.max_retries.status_forcelist or ())})
            response = json_response(CloneTape.responder(url.path, query))
            response.url = request.url
            response.request = request
            return response

    series = {('ETHUSDT', '1h'): candle_rows(day, range(4))}
    CloneTape.responder = bitget_responder(series)
    transport = CloneTape(max_retries=Retry(total=5, connect=5, read=5, status=5,
                                            backoff_factor=0))
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')
    assert len(probe_sends) == 2, probe_sends
    assert all(send['sender'] != id(transport) for send in probe_sends), probe_sends
    for send in probe_sends:
        assert send['total'] == 0, 'cloned adapter kept a retrying urllib3 policy'
        assert not send['status_forcelist'], send

    # The original client keeps exactly what its owner configured.
    assert transport.max_retries.total == 5
    assert source.exchange.session.get_adapter('https://api.bitget.com') is transport


def bitget_responder(series):
    def respond(path, query):
        assert path in (BITGET_CANDLES, BITGET_HISTORY), path
        rows = series.get((query['symbol'], query['granularity']), [])
        end = int(query['endTime'])
        start = int(query.get('startTime', 0))
        limit = int(query['limit'])
        selected = [row for row in rows if start <= row[0] <= end][-min(limit, 1000):]
        return {'code': '00000', 'msg': 'success', 'requestTime': end,
                'data': [[*map(str, row), '17000', '17000'] for row in selected]}

    return respond


# --------------------------------------------------------------------------
# R3 · CCXT's own local validation must stay visible under an excluded edge
# --------------------------------------------------------------------------

def stock_pool(monkeypatch, params, day):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    events = []
    transport = bitget_series_tape({('ETHUSDT', '1h'): candle_rows(day, range(4))},
                                   lambda event: events.append(event),
                                   v3_rows=candle_rows(day, range(4)))
    pool = bitget_pool(day, 0, 2, params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    source.exchange.market('ETH/USDT')['stock'] = True
    return pool, source, transport, events


def test_stock_price_rejection_survives_the_excluded_edge(monkeypatch):
    # Bitget stock spot rejects an explicit price parameter locally, before
    # any HTTP. With until=T-1 the planned page for the 00:00 edge is empty,
    # and the reviewed candidate answered unknown there without ever letting
    # the call reach CCXT's validation; the BadRequest must stay as visible as
    # in a direct fetch_ohlcv with the same parameters.
    day = recent_day()
    start = midnight_ms(day)
    pool, source, transport, events = stock_pool(
        monkeypatch, {'price': 'mark', 'until': start - 1}, day)
    exchange = source.exchange
    options_before = copy.deepcopy(exchange.options)
    session_before = exchange.session

    with pytest.raises(ccxt.BadRequest) as direct:
        exchange.fetch_ohlcv('ETH/USDT', '1h', start, 1,
                             {'price': 'mark', 'paginate': False})
    assert events == []

    with pytest.raises(ccxt.BadRequest) as bounded:
        pool.history_bounds('ETH/USDT', '1h')
    assert events == []
    assert str(bounded.value) == str(direct.value)

    # Shared state survived the probe's failure cleanup, and a second probe
    # fails identically: no dry hook or option leaked into the next call.
    with pytest.raises(ccxt.BadRequest):
        pool.history_bounds('ETH/USDT', '1h')
    assert events == []
    assert exchange.session is session_before
    assert exchange.options == options_before
    assert source.exchange_params == {'price': 'mark', 'until': start - 1}
    assert 'ETH/USDT' in exchange.markets

    # The original client remains loadable: the stock v3 route without the
    # rejected parameter answers over the original transport.
    events.clear()
    rows = exchange.fetch_ohlcv('ETH/USDT', '1h', start, 1, {'paginate': False})
    assert [row[0] for row in rows] == [start]
    v3_sends = [event for event in events if event['path'] == BITGET_V3_CANDLES]
    assert len(v3_sends) == 1 and v3_sends[0]['sender'] == id(transport), events


@pytest.mark.parametrize('credentials', [
    pytest.param(False, id='public-client'),
    pytest.param(True, id='credentials-unknown-uta'),
])
def test_excluded_valid_edge_stays_unknown_without_any_candle_http(
        monkeypatch, credentials):
    # The same cutoff with parameters CCXT accepts must answer unknown and
    # send no candle request. A client whose UTA state can only be resolved
    # by a private call must not perform it during this local validation, and
    # its credentials and options must not be touched.
    day = recent_day()
    start = midnight_ms(day)
    pool, source, transport, events = stock_pool(monkeypatch, {'until': start - 1}, day)
    exchange = source.exchange
    if credentials:
        exchange.apiKey, exchange.secret = 'test-key', 'test-secret'
    options_before = copy.deepcopy(exchange.options)

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')

    # Nothing at all went to the mounted transport: no candle request and no
    # private discovery attempt hiding behind it.
    assert events == [], events
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert events == [], events
    assert exchange.session.get_adapter('https://api.bitget.com') is transport
    assert exchange.options == options_before
    if credentials:
        assert exchange.apiKey == 'test-key' and exchange.secret == 'test-secret'
    assert source.exchange_params == {'until': start - 1}


# --------------------------------------------------------------------------
# R2 · disabled delegated pagination must leave no control keys on the wire
# --------------------------------------------------------------------------

@pytest.mark.parametrize('controls', [
    pytest.param({'paginate': True, 'paginationCalls': 3, 'maxEntriesPerRequest': 75,
                  'maxRetries': 1, 'paginationDirection': 'forward',
                  'useHistoryEndpointForPagination': True}, id='native-keys'),
    pytest.param({'defaultPaginate': True, 'defaultPaginationCalls': 3,
                  'defaultMaxEntriesPerRequest': 75, 'defaultMaxRetries': 1,
                  'defaultPaginationDirection': 'forward',
                  'useHistoryEndpointForPagination': True}, id='default-aliases'),
])
def test_disabled_paginator_controls_never_reach_the_probe_wire(monkeypatch, controls):
    # The probe answers with single limit=1 pages, so every key of the
    # delegated paginator it never runs must be gone from the actual query,
    # in both spellings CCXT's option machinery reads.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    series = {('ETHUSDT', '1h'): candle_rows(day, range(4))}
    events = []
    transport = bitget_series_tape(series, lambda event: events.append(event))
    pool = bitget_pool(day, 0, 2, params=controls)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')
    probes = recent_day_probes(events, day)
    for _path, query, _sender in probes:
        leaked = set(query) & PAGINATOR_KEYS
        assert not leaked, f'paginator-only keys on the candle wire: {sorted(leaked)}'
        assert {'symbol', 'granularity', 'startTime', 'endTime', 'limit'} <= set(query)
    assert source.exchange_params == controls


@pytest.mark.parametrize('params, default_paginate', [
    pytest.param({}, 'ABSENT', id='plain-generic'),
    pytest.param({'exclude_current_candle': 'true'}, 'ABSENT', id='caller-series-flag'),
    pytest.param({}, 'auto', id='unreadable-client-default'),
])
def test_generic_route_without_paginate_reader_sends_no_forced_flag(
        monkeypatch, params, default_paginate):
    # Bitstamp's fetch_ohlcv never reads a paginate option, so forcing the
    # flag off for the probe may not turn it into a new wire field. The
    # route's own series parameters stay untouched.
    monkeypatch.setattr(ccxt.bitstamp, 'enableRateLimit', False)
    day = recent_day()
    events = []

    def respond(path, query):
        assert path == BITSTAMP_OHLC, path
        rows = candle_rows(day, range(4))
        start, end = int(query['start']), int(query['end'])
        selected = [row for row in rows if start <= row[0] // 1000 <= end]
        return {'data': {'pair': 'ETH/USD', 'ohlc': [
            {'timestamp': str(row[0] // 1000), 'open': str(row[1]), 'high': str(row[2]),
             'low': str(row[3]), 'close': str(row[4]), 'volume': str(row[5])}
            for row in selected[:int(query['limit'])]]}}

    transport = make_tape(respond, lambda event: events.append(event))
    pool = lti.Indicators('ccxt.bitstamp', f'{day}T00:00', f'{day}T02:00',
                          exchange_params=params or None)
    install_market(pool, 'ETH/USD', 'ethusd', 'spot', transport)
    source = pool.source_data.online_source
    if default_paginate != 'ABSENT':
        source.exchange.options.setdefault('fetchOHLCV', {})['defaultPaginate'] = \
            default_paginate

    assert_bounds(pool.history_bounds('ETH/USD', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')

    queries = [event['query'] for event in events if event['path'] == BITSTAMP_OHLC]
    assert len(queries) == 2, events
    for query, opening in zip(queries, [midnight_ms(day), midnight_ms(day) + 2 * HOUR],
                              strict=True):
        expected_keys = {'step', 'start', 'end', 'limit'} | set(params)
        assert set(query) == expected_keys, query
        assert query['step'] == '3600' and int(query['limit']) == 1, query
        assert int(query['start']) == opening // 1000, query
        for key, value in params.items():
            assert query[key] == value, query
    assert source.exchange_params == params
