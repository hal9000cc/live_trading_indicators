"""Deterministic clock and recorded exchange requests at the wire boundary."""

import datetime as dt
import io
import json
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from .wire import MarketTape, Query


@pytest.fixture
def utc_clock(monkeypatch):
    real_datetime = dt.datetime

    class FrozenDatetime(real_datetime):
        value = '2024-02-06T06:30'
        observations = None

        @classmethod
        def _read(cls):
            if cls.observations is not None:
                return next(cls.observations)
            return real_datetime.fromisoformat(cls.value)

        @classmethod
        def now(cls, tz=None):
            stamp = cls._read()
            return stamp if tz is None else stamp.replace(tzinfo=tz)

        @classmethod
        def utcnow(cls):
            return cls._read()

    monkeypatch.setattr(dt, 'datetime', FrozenDatetime)
    return FrozenDatetime


@pytest.fixture
def binance_wire(monkeypatch):
    tape = MarketTape()
    hosts = {'api.binance.com': 'spot', 'fapi.binance.com': 'linear',
             'dapi.binance.com': 'inverse'}
    symbols = {'spot': {'BTCUSDT', 'ETHUSDT'}, 'linear': {'BTCUSDT'},
               'inverse': {'BTCUSD_PERP'}}

    def urlopen(url, timeout=None):
        tape.transport_attempts.append(url)
        parsed = urlparse(url)
        market = hosts[parsed.hostname]
        if parsed.path.endswith('/exchangeInfo'):
            tape.metadata_queries.append(market)
            payload = {'symbols': [{'symbol': name, 'status': 'TRADING'}
                                   for name in sorted(symbols[market])]}
        else:
            assert parsed.path.endswith('/klines'), url
            args = {name: values[0] for name, values in parse_qs(parsed.query).items()}
            if args['symbol'] not in symbols[market]:
                payload = io.BytesIO(b'{"code":-1121,"msg":"Invalid symbol."}')
                raise HTTPError(url, 400, 'Invalid symbol', {}, payload)
            query = Query(market, args['symbol'], args['interval'],
                          int(args['startTime']) if 'startTime' in args else None,
                          int(args['endTime']) if 'endTime' in args else None,
                          int(args.get('limit', 500)))
            payload = tape.page(query)
        response = io.BytesIO(json.dumps(payload).encode())
        response.headers = {'X-MBX-USED-WEIGHT-1M': '1'}
        return response

    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    return tape


@pytest.fixture
def ccxt_wire(monkeypatch):
    """Keep real CCXT market resolution, endpoint routing and data decoding."""
    import ccxt

    from adapters.test_pagination_http import CandleHTTP

    tapes = {name: MarketTape() for name in ('binance', 'bybit', 'bitget')}
    bybit_intervals = {'60': '1h', '120': '2h', 'D': '1d', 'M': '1M'}
    bitget_intervals = {'1H': '1h', '2H': '2h', '1D': '1d'}

    def markets(exchange, params=None, **kwargs):
        tape = tapes[exchange.id]
        tape.transport_attempts.append('fetch_markets')
        tape.metadata_queries.append(exchange.id)
        return [
            {'id': base + 'USDT', 'symbol': base + '/USDT' + suffix,
             'spot': not suffix, 'linear': bool(suffix), 'inverse': False,
             'contract': bool(suffix), 'swap': bool(suffix), 'stock': False,
             'type': 'swap' if suffix else 'spot', 'active': True,
             'base': base, 'quote': 'USDT', 'settle': 'USDT' if suffix else None,
             'baseId': base, 'quoteId': 'USDT',
             'precision': {'amount': 0.001, 'price': 0.01}}
            for base, suffix in (('BTC', ''), ('ETH', ''), ('BTC', ':USDT'))
        ]

    def respond(exchange, path, args):
        if path in ('/api/v3/exchangeInfo', '/v5/market/instruments-info'):
            tapes[exchange.id].metadata_queries.append(path)
            names = {f'{base}USDT': base for base in ('BTC', 'ETH')}
            if 'symbol' in args:
                names = {key: value for key, value in names.items() if key == args['symbol']}
            if exchange.id == 'binance':
                return {'symbols': [{'symbol': key, 'baseAsset': base, 'quoteAsset': 'USDT'}
                                    for key, base in names.items()]}
            assert args['category'] == 'spot'
            return {'retCode': 0, 'retMsg': 'OK', 'result': {
                'category': 'spot',
                'list': [{'symbol': key, 'baseCoin': base, 'quoteCoin': 'USDT'}
                         for key, base in names.items()],
            }}
        if path == '/api/v2/spot/public/coins':
            tapes[exchange.id].metadata_queries.append(path)
            return {'code': '00000', 'msg': 'success', 'data': []}

        market = 'spot'
        series = 'trade'
        if exchange.id == 'bybit':
            assert path in ('/v5/market/kline', '/v5/market/mark-price-kline'), path
            market = args['category']
            timeframe = bybit_intervals[args['interval']]
            lo, hi = 'start', 'end'
            if '/mark-price-' in path:
                series = 'mark'
        elif exchange.id == 'bitget':
            assert path in ('/api/v2/spot/market/candles',
                                   '/api/v2/spot/market/history-candles'), path
            timeframe = bitget_intervals.get(args['granularity'], args['granularity'])
            lo, hi = 'startTime', 'endTime'
        else:
            assert path in ('/api/v3/klines', '/fapi/v1/klines',
                                   '/fapi/v1/markPriceKlines', '/fapi/v1/indexPriceKlines'), path
            market = 'linear' if path.startswith('/fapi/') else 'spot'
            timeframe = args['interval']
            lo, hi = 'startTime', 'endTime'
            if '/markPrice' in path:
                series = 'mark'
            if '/indexPrice' in path:
                series = 'index'
        query = Query(market, args['pair' if series == 'index' else 'symbol'], timeframe,
                      int(args[lo]) if lo in args else None,
                      int(args[hi]) if hi in args else None,
                      int(args.get('limit', 200)), series)
        rows = tapes[exchange.id].page(query, reverse=exchange.id != 'binance')
        if exchange.id == 'bybit':
            return {'retCode': 0, 'retMsg': 'OK', 'result': {
                'category': market, 'symbol': query.symbol,
                'list': [list(map(str, row)) + ['0'] for row in rows],
            }}
        if exchange.id == 'bitget':
            return {'code': '00000', 'msg': 'success',
                    'data': [list(map(str, row)) + ['0', '0'] for row in rows]}
        return [[row[0], *map(str, row[1:])] for row in rows]

    def fetch(exchange, url, method='GET', headers=None, body=None):
        tapes[exchange.id].transport_attempts.append(url)
        parsed = urlparse(url)
        args = {key: values[0] for key, values in parse_qs(parsed.query).items()}
        return respond(exchange, parsed.path, args)

    # The direct Bybit prefix proof observes the actual response request.
    # Run its existing candle transcript through the stock Requests path.
    initialize_bybit = ccxt.bybit.__init__

    def initialize(exchange, *args, **kwargs):
        initialize_bybit(exchange, *args, **kwargs)
        def response(path, query):
            tapes[exchange.id].transport_attempts.append((path, dict(query)))
            return respond(exchange, path, query)

        http = CandleHTTP(response, budget=256)
        exchange.session.mount('https://', http)

    monkeypatch.setattr(ccxt.bybit, '__init__', initialize)
    for name in tapes:
        client = getattr(ccxt, name)
        monkeypatch.setattr(client, 'enableRateLimit', False)
        monkeypatch.setattr(client, 'fetch_markets', markets)
        if name != 'bybit':
            monkeypatch.setattr(client, 'fetch', fetch)
    return tapes
