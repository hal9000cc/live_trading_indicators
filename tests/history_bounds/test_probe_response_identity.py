"""Response markers must belong to the same candle request as the evidence."""

from copy import deepcopy
import logging
from urllib.parse import urlsplit

import ccxt
import pytest

import live_trading_indicators as lti
from adapters.test_pagination_http import HOUR, install_market, midnight_ms

from .assertions import assert_bounds
from .test_probe_identity_transport import make_tape, series_rows

logger = logging.getLogger(__name__)

DAY = '2026-12-09'
START, END = f'{DAY}T00:00', f'{DAY}T02:00'
OPENINGS = (midnight_ms(DAY), midnight_ms(DAY) + 2 * HOUR)
TARGET = series_rows(DAY, (0, 2), 500)
FOREIGN_SYMBOL = series_rows(DAY, (0, 2), 1300)
BYBIT_TARGET = {'symbol': 'ETHUSDT', 'category': 'linear'}
ABSENT = object()


def probe_edges(monkeypatch, exchange, market, host, path, queries, replies, target_rows,
                *, params=None, market_fields=None, bad_request=False):
    """Drive the public probe through real CCXT and a cloned Requests adapter."""
    events = []

    def respond(actual_path, query):
        assert len(events) < len(replies), events
        assert actual_path == path
        assert query == queries[len(events)]
        return deepcopy(replies[len(events)])

    transport = make_tape(respond, events.append)
    monkeypatch.setattr(getattr(ccxt, exchange), 'enableRateLimit', False)
    client = lti.Indicators(f'ccxt.{exchange}', START, END, exchange_params=params)
    symbol, market_id, market_type = market
    install_market(client, symbol, market_id, market_type, transport)
    source = client.source_data.online_source
    session = source.exchange.session
    if market_fields:
        source.exchange.set_markets([{**source.exchange.market(symbol), **market_fields}])
    options = deepcopy(source.exchange.options)
    if bad_request:
        with pytest.raises(ccxt.BadRequest, match='10001') as error:
            client.history_bounds(symbol, '1h')
        assert type(error.value) is ccxt.BadRequest
        result = None
        outcome = {'exception': type(error.value).__name__, 'message': str(error.value)}
    else:
        result = client.history_bounds(symbol, '1h')
        outcome = {'status': result.status, 'first': str(result.first_available_time),
                   'last': str(result.last_available_time)}

    logger.debug('Probe HTTP evidence: %s', dict(events=events, target_rows=target_rows,
                                                 original_sender=id(transport), outcome=outcome))
    assert len(events) == len(replies)
    assert len({event['sender'] for event in events}) == 1
    for event, query, payload in zip(events, queries, replies, strict=True):
        assert event['method'] == 'GET' and event['status'] == 200 and event['location'] is None
        assert event['sender'] != id(transport)
        assert urlsplit(event['url']).netloc == host
        assert (event['path'], event['query'], event['raw']) == (path, query, payload)
    assert source.exchange.session is session
    assert session.get_adapter(f'https://{host}') is transport
    assert source.exchange.options == options
    assert source.exchange_params == (params or {})
    return result


def bybit_probe(monkeypatch, replies, target_rows, *, price=None, bad_request=False):
    route = f'{price}-price-kline' if price else 'kline'
    queries = [dict(symbol='ETHUSDT', category='linear', interval='60', limit='1',
                    start=str(opening), end=str(opening)) for opening in OPENINGS[:len(replies)]]
    return probe_edges(monkeypatch, 'bybit', ('ETH/USDT:USDT', 'ETHUSDT', 'linear'),
                       'api.bybit.com', f'/v5/market/{route}', queries, replies, target_rows,
                       params={'price': price} if price else None, bad_request=bad_request)


def bybit_reply(markers, rows):
    return {'retCode': 0, 'retMsg': 'OK', 'result': {**markers, 'list': rows}}


def assert_outcome(result, known):
    if known:
        assert_bounds(result, 'known', START, END)
    else:
        assert_bounds(result, 'unknown')


@pytest.mark.parametrize('markers,served,target', [
    pytest.param({'symbol': 'SOLUSDT', 'category': 'linear'}, FOREIGN_SYMBOL, [], id='foreign-symbol'),
    pytest.param({'symbol': 'ETHUSDT', 'category': 'spot'}, series_rows(DAY, (0, 2), 2300), [],
                 id='foreign-category'),
    pytest.param(BYBIT_TARGET, TARGET, TARGET, id='matching'),
    pytest.param(BYBIT_TARGET, [], [], id='empty'),
])
def test_bybit_trade_response_identity(monkeypatch, markers, served, target):
    replies = ([bybit_reply(markers, [list(map(str, row)) + ['0']]) for row in served]
               if served else [bybit_reply(markers, []) for _ in OPENINGS])
    assert_outcome(bybit_probe(monkeypatch, replies, target), known=bool(target))


def test_bybit_matching_first_edge_does_not_prove_foreign_second_edge(monkeypatch):
    replies = [
        bybit_reply(BYBIT_TARGET, [list(map(str, TARGET[0])) + ['0']]),
        bybit_reply({**BYBIT_TARGET, 'symbol': 'SOLUSDT'},
                    [list(map(str, FOREIGN_SYMBOL[1])) + ['0']]),
    ]
    assert_bounds(bybit_probe(monkeypatch, replies, TARGET[:1]), 'unknown')


@pytest.mark.parametrize('field,value', [
    pytest.param('symbol', ABSENT, id='missing-symbol'),
    pytest.param('category', ABSENT, id='missing-category'),
    pytest.param('symbol', None, id='null-symbol'),
    pytest.param('category', None, id='null-category'),
    pytest.param('symbol', '', id='empty-symbol'),
    pytest.param('category', '', id='empty-category'),
    pytest.param('symbol', 100, id='numeric-symbol'),
    pytest.param('category', [], id='nonstring-category'),
    pytest.param('symbol', 'ethusdt', id='lowercase-symbol'),
    pytest.param('category', 'Linear', id='uppercase-category'),
])
def test_bybit_requires_both_exact_response_markers(monkeypatch, field, value):
    markers = dict(BYBIT_TARGET)
    if value is ABSENT:
        del markers[field]
    else:
        markers[field] = value
    replies = [bybit_reply(markers, [list(map(str, row)) + ['0']]) for row in TARGET]
    assert_bounds(bybit_probe(monkeypatch, replies, TARGET), 'unknown')


def test_bybit_bad_request_survives_response_identity_check(monkeypatch):
    reply = {'retCode': 10001, 'retMsg': 'Parameter error', 'result': {}}
    bybit_probe(monkeypatch, [reply], [], bad_request=True)


@pytest.mark.parametrize('price', ['mark', 'index'])
@pytest.mark.parametrize('native,foreign', [
    pytest.param(True, False, id='native-ohlc'),
    pytest.param(False, False, id='synthetic-volume-matching'),
    pytest.param(False, True, id='synthetic-volume-foreign'),
])
def test_bybit_price_response_identity(monkeypatch, price, native, foreign):
    # Native price rows have no volume. The sixth column is synthetic and
    # isolates the response marker check from Probe's volume prerequisite.
    markers = {**BYBIT_TARGET, 'symbol': 'SOLUSDT' if foreign else 'ETHUSDT'}
    rows = FOREIGN_SYMBOL if foreign else TARGET
    if native:
        rows = [row[:5] for row in rows]
    replies = [bybit_reply(markers, [list(map(str, row))]) for row in rows]
    assert_outcome(bybit_probe(monkeypatch, replies, [] if foreign else rows, price=price),
                   known=not (native or foreign))


def bitstamp_reply(pair, row):
    timestamp, *ohlcv = row
    candle = dict(zip(('open', 'high', 'low', 'close', 'volume'), map(str, ohlcv), strict=True))
    data = {'ohlc': [{'timestamp': str(timestamp // 1000), **candle}]}
    if pair is not ABSENT:
        data['pair'] = pair
    return {'data': data}


def bitstamp_probe(monkeypatch, market, pair, display, rows, target_rows):
    queries = [dict(step='3600', limit='1', start=str(opening // 1000),
                    end=str((opening + HOUR - 1) // 1000)) for opening in OPENINGS]
    return probe_edges(monkeypatch, 'bitstamp', market, 'www.bitstamp.net',
                       f'/api/v2/ohlc/{market[1]}/', queries,
                       [bitstamp_reply(pair, row) for row in rows], target_rows,
                       market_fields={'info': {'name': display}} if display else None)


@pytest.mark.parametrize('pair,display,known', [
    pytest.param('SOL/USD', 'ETH/USD', False, id='foreign-pair'),
    pytest.param('ETH-USD', 'ETH/USD', False, id='foreign-separator'),
    pytest.param('ETHUSD', 'ETH/USD', True, id='native-pair'),
    pytest.param('eth/usd', 'ETH/USD', True, id='display-pair'),
    pytest.param('ETH/USD', None, True, id='spot-display-fallback'),
    pytest.param(ABSENT, 'ETH/USD', True, id='missing-pair'),
    pytest.param('', 'ETH/USD', False, id='empty-pair'),
    pytest.param(None, 'ETH/USD', False, id='null-pair'),
    pytest.param(['ETH/USD'], 'ETH/USD', False, id='nonstring-pair'),
])
def test_bitstamp_response_pair(monkeypatch, pair, display, known):
    rows = TARGET if known else series_rows(DAY, (0, 2), 1700)
    market = ('ETH/USD', 'ethusd', 'spot')
    result = bitstamp_probe(monkeypatch, market, pair, display, rows, TARGET if known else [])
    assert_outcome(result, known)


@pytest.mark.parametrize('pair,display,known', [
    pytest.param('eth/usd-perp', 'ETH/USD-PERP', True, id='derivative-display'),
    pytest.param('ETH/USD', 'ETH/USD-PERP', False, id='spot-alias-with-display'),
    pytest.param('ETH/USD', None, False, id='spot-alias-without-display'),
])
def test_bitstamp_derivative_uses_its_own_display_pair(monkeypatch, pair, display, known):
    rows = TARGET if known else series_rows(DAY, (0, 2), 1700)
    market = ('ETH/USD:USD', 'ethusd-perp', 'linear')
    result = bitstamp_probe(monkeypatch, market, pair, display, rows, TARGET if known else [])
    assert_outcome(result, known)


def option_candle(interval, row):
    opening, o, h, low, c, volume = row
    candle = dict(openTime=opening, closeTime=opening + HOUR, open=str(o), high=str(h), low=str(low),
                  close=str(c), volume=str(volume), tradeCount=1, takerVolume='0', takerAmount='0',
                  amount='0')
    if interval is not ABSENT:
        candle['interval'] = interval
    return candle


def option_probe(monkeypatch, replies, target_rows):
    market_id = 'ETH-261225-3000-C'
    queries = [dict(symbol=market_id, interval='1h', limit='1', startTime=str(opening),
                    endTime=str(opening)) for opening in OPENINGS]
    return probe_edges(monkeypatch, 'binance', ('ETH/USDT:USDT-261225-3000-C', market_id, 'linear'),
                       'eapi.binance.com', '/eapi/v1/klines', queries, replies, target_rows,
                       market_fields=dict(type='option', option=True, swap=False,
                                          settle='USDT', settleId='USDT'))


@pytest.mark.parametrize('interval,known', [
    pytest.param('30m', False, id='foreign-interval'),
    pytest.param('1h', True, id='matching-interval'),
    pytest.param(ABSENT, True, id='missing-interval'),
    pytest.param('', False, id='empty-interval'),
    pytest.param(None, False, id='null-interval'),
    pytest.param(['1h'], False, id='nonstring-interval'),
    pytest.param('1H', False, id='uppercase-interval'),
])
def test_binance_options_response_interval(monkeypatch, interval, known):
    rows = TARGET if known else series_rows(DAY, (0, 2), 1700)
    replies = [[option_candle(interval, row)] for row in rows]
    assert_outcome(option_probe(monkeypatch, replies, TARGET if known else []), known)


@pytest.mark.parametrize('extra_interval,known', [
    pytest.param('1h', True, id='matching-extra-object'),
    pytest.param('30m', False, id='foreign-extra-object'),
    pytest.param(None, False, id='malformed-extra-object'),
])
def test_binance_options_checks_even_objects_ccxt_discards(monkeypatch, extra_interval, known):
    # CCXT sorts and truncates to limit=1. The raw page still carries both objects.
    extra_rows = series_rows(DAY, (1, 3), 2700)
    replies = [[option_candle('1h', target), option_candle(extra_interval, extra)]
               for target, extra in zip(TARGET, extra_rows, strict=True)]
    assert_outcome(option_probe(monkeypatch, replies, TARGET), known)
