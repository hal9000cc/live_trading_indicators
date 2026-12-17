"""The exchange.fetch budgets of the CCXT bounds paths (TASK-114).

The limit counts actual ``exchange.fetch`` calls of one bounds operation, the
unit the approved guarantee uses: market loading, market lookups, every page
and every CCXT retry that re-enters the seam pay into one counter, while
redirect hops and transport repeats below a single fetch are not counted.
A global binary search raises the limit once to the approved formula
``max(16, ceil(1.2 x ceil(log2(N))))`` over the one-second grid of the full
original range; already-spent calls count against the raised limit and the
base budget is never added on top. Every refused call never starts.

The Gate controls use the shared-transcript adapter pattern: the generic
bounds path deep-copies the mounted adapter into its clone, so sends
performed from the clone still land in the test's list.
"""

import json
import logging
from urllib.parse import parse_qsl, urlsplit

import ccxt
import numpy as np
import pytest
import requests
from requests import Response
from requests.adapters import BaseAdapter

import live_trading_indicators as lti
from live_trading_indicators.datasources.history_bounds import BUDGET, binary_search_limit

from .assertions import assert_bounds
from .wire import candle, ms

logger = logging.getLogger(__name__)

BYBIT_KLINE = '/v5/market/kline'


def json_response(payload, status=200, location=None):
    response = Response()
    response.status_code = status
    response.headers['Content-Type'] = 'application/json'
    if location is not None:
        response.headers['Location'] = location
    response._content = json.dumps(payload).encode()
    response._content_consumed = True
    return response


def make_tape(respond, record):
    """A local HTTP model whose transcript survives the clone's deep copy.

    ``record`` is a closure over the test's list: deep-copying the mounted
    adapter keeps the function object, so requests sent from the probe's
    cloned transport land in the same transcript.
    """

    class Tape(BaseAdapter):
        def send(self, request, **kwargs):
            assert request.method == 'GET'
            url = urlsplit(request.url)
            query = dict(parse_qsl(url.query))
            status, location, body = respond(url.path, query)
            record({'path': url.path, 'query': query, 'sender': id(self), 'status': status})
            logger.debug('Local HTTP exchange: %s %s', url.path, query)
            response = json_response(body, status=status, location=location)
            response.url = request.url
            response.request = request
            return response

        def close(self):
            pass

    return Tape()


def gate_tape(redirect, *, fail_first_contracts, ceiling):
    """Cold Gate option discovery: 1 currencies + 1 underlyings + per-underlying
    contracts requests, modelled for fetch-level accounting."""

    class GateTape(BaseAdapter):
        armed = fail_first_contracts

        def send(self, request, **kwargs):
            assert request.method == 'GET'
            assert len(trace) < ceiling, 'runaway transport'
            url = urlsplit(request.url)
            query = dict(parse_qsl(url.query))
            if self.armed and url.path == '/api/v4/options/contracts':
                GateTape.armed = False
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
            trace.append({'path': url.path, 'query': query, 'sender': id(self), 'status': status})
            response = json_response(body, status=status, location=location)
            response.url = request.url
            response.request = request
            return response

        def close(self):
            pass

    trace = []
    GateTape.armed = fail_first_contracts
    return GateTape(), trace


def cold_gate_pool(monkeypatch):
    monkeypatch.setattr(ccxt.gate, 'enableRateLimit', False)
    pool = lti.Indicators('ccxt.gate', '2024-01-01', '2024-01-02')
    source = pool.source_data.online_source
    return pool, source


@pytest.mark.parametrize('redirect', [
    pytest.param(False, id='one-send-per-fetch'),
    pytest.param(True, id='local-302-per-contract-list'),
])
def test_gate_cold_discovery_stops_at_the_fetch_limit(monkeypatch, redirect):
    # The limit counts CCXT fetches, not physical sends: a contracts request
    # followed through a redirect is one counted fetch with two sends, so the
    # redirected model serves more sends than 16 while the 17th fetch never
    # starts. The reviewed physical-send guarantee was replaced on purpose.
    assert BUDGET == 16  # the production limit is not to be adjusted here
    transport, trace = gate_tape(redirect, fail_first_contracts=False, ceiling=64)
    pool, source = cold_gate_pool(monkeypatch)
    source.exchange.session.mount('https://', transport)
    source.exchange.options['fetchMarkets'] = {'types': ['option']}

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    logger.debug('Gate sends, original sender %s: %s', id(transport), trace)

    assert all(event['sender'] != id(transport) for event in trace), trace
    if redirect:
        # Two metadata fetches complete; every contracts fetch ends in a
        # redirect pair. 14 counted fetches fit, the 17th never starts.
        assert [event['status'] for event in trace] == [200, 200] + [302, 200] * (BUDGET - 2)
        assert len(trace) == 2 * BUDGET - 2, trace
    else:
        # Without redirects the demand is exactly one budget: the 16th allowed
        # fetch completes and its response is consumed; nothing beyond starts.
        assert len(trace) == BUDGET, trace
        assert all(event['status'] == 200 for event in trace), trace


def test_ccxt_retry_after_timeout_draws_from_the_same_budget(monkeypatch):
    # The first contracts attempt dies in the local transport and CCXT's own
    # maxRetriesOnFailure replays it through fetch2. The replay re-enters the
    # fetch seam and pays its own unit, so the 17th fetch never starts.
    assert BUDGET == 16
    transport, trace = gate_tape(False, fail_first_contracts=True, ceiling=64)
    pool, source = cold_gate_pool(monkeypatch)
    source.exchange.session.mount('https://', transport)
    source.exchange.options['fetchMarkets'] = {'types': ['option']}
    source.exchange.options['maxRetriesOnFailure'] = 1
    source.exchange.options['maxRetriesOnFailureDelay'] = 0

    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    timeouts = [event for event in trace if event['status'] == 'ConnectTimeout']
    assert len(timeouts) == 1, trace
    assert len(trace) == BUDGET, trace
    failed = trace.index(timeouts[0])
    assert trace[failed + 1] == {**timeouts[0], 'status': 200}
    assert trace[-1]['status'] == 200
    assert all(event['sender'] != id(transport) for event in trace), trace


@pytest.mark.parametrize('seconds,expected', [
    pytest.param(1, 16, id='single-position'),
    pytest.param(2, 16, id='two-positions'),
    pytest.param(100, 16, id='small-range'),
    pytest.param(1_577_923_200, 38, id='fifty-years-1976-2026'),
    pytest.param(2 ** 30, 36, id='one-gibisecond'),
    pytest.param(2 ** 31, 38, id='two-gibisecond-exact'),
    pytest.param(2 ** 31 + 1, 39, id='one-over-two-gibisecond'),
])
def test_binary_search_limit_formula(seconds, expected):
    assert binary_search_limit(seconds) == expected


def bybit_spot_responder(rows, override=None):
    """Bybit V5 spot tape, reverse chronological, honouring start and end."""

    def respond(path, query):
        if path == '/v5/market/instruments-info':
            return 200, None, {'retCode': 0, 'retMsg': 'OK', 'result': {'category': 'spot', 'list': [
                {'symbol': 'BTCUSDT', 'baseCoin': 'BTC', 'quoteCoin': 'USDT'}]}}
        assert path == BYBIT_KLINE and query['category'] == 'spot', (path, query)
        assert query['interval'] == '1', query
        if override is not None:
            forced = override(query, rows)
            if forced is not None:
                return 200, None, forced
        start = int(query.get('start', 0))
        end = int(query.get('end', 9_223_372_036_854_775_807))
        limit = int(query['limit'])
        selected = [row for row in rows if start <= row[0] <= end]
        return 200, None, {'retCode': 0, 'retMsg': 'OK', 'result': {
            'category': 'spot', 'symbol': query['symbol'],
            'list': [list(map(str, row)) + ['0'] for row in selected[::-1][:limit]]}}

    return respond


def bybit_pool(rows, override=None, monkeypatch=None):
    events = []
    transport = make_tape(bybit_spot_responder(rows, override), events.append)
    if monkeypatch is not None:
        # Model an exchange whose CCXT client exposes the one-second candle
        # grid; the interval wire code is Bybit's native '1'.
        monkeypatch.setattr(ccxt.bybit, 'timeframes', {**ccxt.bybit.timeframes, '1s': '1'})
    pool = lti.Indicators('ccxt.bybit')
    exchange = pool.source_data.online_source.exchange
    base, quote = 'BTC', 'USDT'
    exchange.set_markets([{'id': 'BTCUSDT', 'symbol': 'BTC/USDT', 'base': base, 'quote': quote,
                           'baseId': base, 'quoteId': quote, 'settle': None, 'settleId': None,
                           'type': 'spot', 'spot': True, 'swap': False, 'contract': False,
                           'linear': False, 'inverse': False, 'active': True, 'stock': False}])
    exchange.session.mount('https://', transport)
    return pool, events


def test_bybit_binary_search_uses_the_formula_limit_on_one_second_candles(utc_clock, monkeypatch):
    # A sparse 50-year one-second tape: the search must find the exact first
    # opening with up to 31 halvings, far past the base 16, inside the 38-call
    # formula for the range up to the UTC cutoff, without a dense grid.
    first = ms('1976-06-01T12:34:56')
    right = ms('2026-01-01T00:00:00')
    utc_clock.value = '2026-01-01T00:00:01'
    rows = [candle(np.datetime64(first, 'ms')), candle(np.datetime64(right, 'ms'))]
    pool, events = bybit_pool(rows, monkeypatch=monkeypatch)

    assert_bounds(pool.history_bounds('BTC/USDT', '1s'), 'known',
                  np.datetime64(first, 'ms'), np.datetime64(right, 'ms'))
    klines = [event for event in events if event['path'] == BYBIT_KLINE]
    # Halvings past the base budget prove the internal counter no longer cuts
    # at 16, and the total demand stays inside the formula limit of 38.
    assert len(klines) > 16, klines
    assert len(klines) <= 38, klines
    # The whole scale from the beginning of the timestamp space was surveyed
    # strictly before T, once, and on the requested timeframe only.
    assert any(int(q['query'].get('start', -1)) == 0 and int(q['query']['end']) == first - 1
               for q in klines), klines
    assert all(q['query']['interval'] == '1' for q in klines)


@pytest.mark.parametrize('observed,cutoff_seconds,limit', [
    pytest.param('2038-01-19T03:14:09', 2 ** 31, 38, id='two-gibisecond'),
    pytest.param('2038-01-19T03:14:10', 2 ** 31 + 1, 39, id='one-over-two-gibisecond'),
])
def test_bybit_binary_search_refuses_one_past_the_formula_limit(utc_clock, monkeypatch, observed,
                                                                cutoff_seconds, limit):
    # An inconsistent full-prefix answer forces a refinement pass. The search
    # spends the formula limit exactly (the N boundary is the cutoff in
    # seconds up to the UTC edge), the next fetch never starts on the wire,
    # and nothing unproven is stored.
    utc_clock.value = observed
    right = cutoff_seconds * 1000
    first = ms('2038-01-01T00:00:00')
    rows = [candle(np.datetime64(first, 'ms')), candle(np.datetime64(right, 'ms'))]
    state = {'revealed': False}

    def inconsistent(query, data):
        end = int(query.get('end', -1))
        if not state['revealed'] and end == first - 1:
            # The prefix survey returns a phantom earlier witness exactly once.
            state['revealed'] = True
            return {'retCode': 0, 'retMsg': 'OK', 'result': {
                'category': 'spot', 'symbol': query['symbol'],
                'list': [[str(first - 7_000_000), '100', '104', '98', '102', '3', '0']]}}
        return None

    pool, events = bybit_pool(rows, inconsistent, monkeypatch=monkeypatch)
    assert_bounds(pool.history_bounds('BTC/USDT', '1s'), 'unknown')
    klines = [event for event in events if event['path'] == BYBIT_KLINE]
    assert state['revealed']
    # The last allowed fetch completed and one past the limit never started.
    assert len(klines) == limit, klines
    assert pool.source_data.sql_bars_cache.sl3base.execute('SELECT * FROM history_start').fetchall() == []


@pytest.mark.parametrize('pages,status', [(16, 'known'), (17, 'unknown')])
def test_warm_kraken_pagination_shares_budget(monkeypatch, pages, status):
    from adapters.test_pagination_http import install_market

    opening = '2024-01-01T00:00'
    instant = ms(opening)
    hour = 3_600_000
    monkeypatch.setattr(ccxt.kraken, 'enableRateLimit', False)
    monkeypatch.setattr(ccxt.kraken, 'milliseconds', staticmethod(lambda: instant + 100 * hour))

    def respond(path, query):
        assert path == '/0/public/OHLC'
        return {'error': [], 'result': {'XETHZUSD': [
            [instant // 1000, '100', '104', '98', '102', '102', '7', 1],
        ]}}

    events = []
    transport = make_tape(lambda path, query: (200, None, respond(path, query)), events.append)
    pool = lti.Indicators('ccxt.kraken', opening, opening,
                          exchange_params={'paginate': True, 'paginationCalls': pages,
                                           'until': instant + pages * hour, 'maxEntriesPerRequest': 1})
    install_market(pool, 'ETH/USD', 'XETHZUSD', 'spot', transport)
    assert_bounds(pool.history_bounds('ETH/USD', '1h'), status,
                  opening if status == 'known' else None, opening if status == 'known' else None)
    assert len(events) == 16
    assert all(event['sender'] != id(transport) for event in events)


@pytest.mark.parametrize('retry_page,retries,count,status', [
    ('existence', 15, 37, 'known'),
    ('right', 16, 38, 'known'),
    ('right', 17, 38, 'unknown'),
])
def test_bybit_global_shares_binary_budget_from_first_page(ccxt_wire, utc_clock, monkeypatch,
                                                         retry_page, retries, count, status):
    first, right = '2024-02-05T06:00', '2024-02-06T05:00'
    ccxt_wire['bybit'].put('spot', 'BTCUSDT', '1h', [candle(first), candle(right)])
    fetch = ccxt.bybit.fetch
    seen = []

    def with_retries(exchange, url, *args, **kwargs):
        parsed = urlsplit(url)
        query = dict(parse_qsl(parsed.query))
        if parsed.path.endswith('/instruments-info'):
            kind = 'lookup'
        elif 'start' not in query:
            kind = 'right'
        elif query['start'] == '0' and query['end'] == str(ms(right)):
            kind = 'existence'
        else:
            kind = 'candle'
        seen.append(kind)
        if kind == retry_page and seen.count(kind) <= retries:
            raise ccxt.RequestTimeout('local timeout before the page')
        return fetch(exchange, url, *args, **kwargs)

    monkeypatch.setattr(ccxt.bybit, 'fetch', with_retries)
    pool = lti.Indicators('ccxt.bybit')
    source = pool.source_data.online_source
    source.exchange.options.update(maxRetriesOnFailure=20, maxRetriesOnFailureDelay=0)
    edges = (first, right) if status == 'known' else ()
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), status, *edges)
    assert seen[0] == 'lookup' and len(seen) == count
    assert bool(pool.source_data.sql_bars_cache.sl3base.execute('SELECT * FROM history_start').fetchall()) == (status == 'known')
