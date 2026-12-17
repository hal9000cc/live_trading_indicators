"""Regressions for active CCXT selectors and the Bybit prefix read."""

from contextlib import ExitStack, closing
from copy import deepcopy

import ccxt
import numpy as np
import pytest
import requests

import live_trading_indicators as lti
from live_trading_indicators.datasources.ccxt_capabilities import HISTORY_CAPABILITIES
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
from live_trading_indicators.timeframe import Timeframe

from adapters.test_pagination_http import install_market

from .assertions import assert_bounds
from .test_budget import make_tape
from .test_bybit_global import FIRST, RIGHT, quote_rows, stored_starts
from .test_probe_page_bounds import recording_transport
from .wire import candle, ms


def assert_conflict(pool, symbol, key, requested, supplied, calls):
    source = pool.source_data.online_source
    db = pool.source_data.sql_bars_cache.sl3base
    before = db.total_changes, list(db.iterdump())
    exchange = source.exchange
    params = deepcopy(source.exchange_params)
    client = deepcopy((exchange.options, exchange.markets, exchange.timeout))
    session = exchange.session
    adapters = dict(session.adapters)
    with pytest.raises(LTIExceptionBadParameterValue) as failure:
        pool.history_bounds(symbol, '1h')
    message = str(failure.value)
    assert f'{key}={supplied}' in message and f'requested {requested}' in message
    assert not calls
    assert (db.total_changes, list(db.iterdump())) == before
    assert source.exchange_params == params
    assert source.exchange is exchange and exchange.session is session and session.adapters == adapters
    assert (exchange.options, exchange.markets, exchange.timeout) == client


def assert_reserved(pool, symbol, key, argument, calls):
    db = pool.source_data.sql_bars_cache.sl3base
    before = db.total_changes, list(db.iterdump())
    with pytest.raises(LTIExceptionBadParameterValue, match=rf'{key}.*LTI {argument}'):
        pool.history_bounds(symbol, '1h')
    assert not calls and (db.total_changes, list(db.iterdump())) == before


@pytest.mark.parametrize('uta, value, conflict', [
    (True, 'swap', True), (True, 'spot', False),
    (False, '30min', True), (False, '1hour', False),
])
def test_kucoin_type_follows_active_mode(tmp_path, uta, value, conflict):
    symbol = 'BTC/USDT'
    params = {'type': value, 'uta': uta}

    def respond(path, query):
        assert query['symbol'] == 'BTC-USDT'
        if uta:
            assert path == '/api/ua/v1/market/kline'
            assert query['interval'] == '1hour'
            trade_type = 'FUTURES' if value == 'swap' else 'SPOT'
            assert query['tradeType'] == trade_type
            marker = '200' if trade_type == 'FUTURES' else '100'
            row = [query['startAt'], marker, marker, marker, marker, '0', '0']
            return {'code': '200000', 'data': {'tradeType': trade_type, 'symbol': 'BTC-USDT', 'list': [row]}}

        assert path == '/api/v1/market/candles' and query['type'] == '1hour'
        row = [query['startAt'], '100', '100', '100', '100', '0', '0']
        return {'code': '200000', 'data': [row]}

    transport, calls = recording_transport(respond, budget=1)
    pool = lti.Indicators('ccxt.kucoin', FIRST, FIRST, exchange_params=params,
                          quotation_database=str(tmp_path / 'kucoin.sqlite'))
    install_market(pool, symbol, 'BTC-USDT', 'spot', transport)
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if not uta:
            assert_reserved(pool, symbol, 'type', 'timeframe', calls)
        elif conflict:
            assert_conflict(pool, symbol, 'type', 'market type spot', value, calls)
        else:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, FIRST)
            assert len(calls) == 1
            if uta:
                calls.clear()
                source = pool.source_data.online_source
                assert_bounds(source.history_bounds(
                    symbol, lti.Timeframe.t1h, None, np.datetime64(FIRST, 'ms'),
                    observed_at=np.datetime64(RIGHT, 'ms'), series=lti.Timeframe.t1h), 'unknown')
                assert not calls


@pytest.mark.parametrize('kind, params, wire_family, conflict, options, ordinary', [
    pytest.param('spot', {'uta': True, 'type': 'spot', 'tradeType': 'FUTURES'}, 'FUTURES',
                 'tradeType', {}, True, id='spot-native-futures'),
    pytest.param('spot', {'uta': True, 'tradeType': 'FUTURES', 'interval': 'new-period'}, None,
                 'tradeType', {}, False, id='spot-conflict-unknown-period'),
    pytest.param('spot', {'uta': True, 'tradeType': 'FUTURES', 'symbol': False}, None,
                 'tradeType', {}, False, id='spot-conflict-unknown-symbol'),
    pytest.param('linear', {'uta': True, 'type': 'spot'}, 'SPOT',
                 'type', {}, False, id='swap-unified-spot'),
    pytest.param('linear', {'uta': True, 'type': 'swap', 'tradeType': 'SPOT'}, 'SPOT',
                 'tradeType', {}, False, id='swap-native-spot'),
    pytest.param('linear', {'uta': True, 'defaultType': 'margin', 'type': 'swap'}, 'SPOT',
                 'defaultType', {}, False, id='swap-default-priority'),
    pytest.param('spot', {'type': 'swap', 'tradeType': 'SPOT'}, 'SPOT',
                 None, {'uta': True}, False, id='spot-native-overrides-unified'),
    pytest.param('linear', {'uta': True, 'type': 'spot', 'tradeType': 'FUTURES'}, 'FUTURES',
                 None, {}, False, id='swap-native-overrides-unified'),
    pytest.param('spot', {'uta': True, 'defaultType': 'margin', 'type': 'swap'}, 'SPOT',
                 None, {}, False, id='spot-margin'),
    pytest.param('linear', {'price': 'mark', 'type': 'swap'}, 'FUTURES',
                 None, {}, False, id='swap-price-enables-uta'),
    pytest.param('spot', {'uta': True, 'tradeType': 'NEW'}, None,
                 None, {}, False, id='unknown-native-family'),
    pytest.param('spot', {'uta': True, 'type': 'NEW'}, None,
                 None, {}, False, id='unknown-unified-family'),
])
def test_kucoin_uta_effective_family(tmp_path, kind, params, wire_family, conflict, options, ordinary):
    spot = kind == 'spot'
    symbol, native = ('BTC/USDT', 'BTC-USDT') if spot else ('BTC/USDT:USDT', 'XBTUSDTM')
    last = '2024-02-05T08:00'
    marker = '100' if wire_family == 'SPOT' else '200'

    def respond(path, query):
        assert path == '/api/ua/v1/market/kline'
        assert query['tradeType'] == (wire_family or 'NEW') and query['interval'] == '1hour'
        assert query['symbol'] == (native + '-mark-price' if 'price' in params else native)
        opening = int(query['startAt'])
        rows = [[str(t), marker, marker, marker, marker, '0', '0']
                for t in (ms(FIRST) // 1000, ms(last) // 1000) if opening <= t < int(query['endAt'])]
        return {'code': '200000', 'data': {'tradeType': query['tradeType'], 'symbol': native, 'list': rows}}

    transport, calls = recording_transport(respond, budget=3)
    pool = lti.Indicators('ccxt.kucoin', FIRST, last, exchange_params=params,
                          quotation_database=str(tmp_path / 'kucoin.sqlite'))
    install_market(pool, symbol, native, kind, transport)
    exchange = pool.source_data.online_source.exchange
    exchange.options.update(options)
    exchange.enableRateLimit = False
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if 'interval' in params:
            assert_reserved(pool, symbol, 'interval', 'timeframe', calls)
        elif 'symbol' in params:
            assert_reserved(pool, symbol, 'symbol', 'symbol', calls)
        elif conflict:
            requested = 'spot' if spot else 'swap'
            assert_conflict(pool, symbol, conflict, f'market type {requested}', params[conflict], calls)
        elif wire_family is None:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'unknown')
            assert not calls
        else:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, last)
            assert [int(query['startAt']) for _, _, _, query in calls] == [ms(FIRST) // 1000, ms(last) // 1000]
        if ordinary:
            assert pool.OHLCV(symbol, '1h', FIRST, FIRST).close.tolist() == [float(marker)]
            assert calls and all(query['tradeType'] == wire_family for _, _, _, query in calls)


@pytest.mark.parametrize('params, conflict', [
    ({'uta': True, 'tradeType': 'SPOT'}, 'tradeType'),
    ({'uta': True, 'tradeType': 'SPOT', 'interval': 'new-period'}, 'tradeType'),
    ({'uta': True, 'tradeType': 'SPOT', 'symbol': False}, 'tradeType'),
    ({'uta': True, 'type': 'spot'}, 'type'),
    ({'uta': True, 'defaultType': 'margin', 'type': 'swap'}, 'defaultType'),
    ({'uta': True, 'tradeType': 'FUTURES', 'type': 'spot'}, None),
    ({'uta': False, 'type': 'spot'}, None),
])
def test_kucoin_delivery_active_family(tmp_path, params, conflict):
    last = '2024-02-05T09:00'
    native = 'XBTUSDTM240329'
    pool = lti.Indicators('ccxt.kucoin', FIRST, last, exchange_params=params,
                          quotation_database=str(tmp_path / 'kucoin.sqlite'))
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False

    def respond(path, query):
        if path == '/api/v1/contracts/active':
            return {'code': '200000', 'data': [
                dict(symbol=native, baseCurrency='XBT', quoteCurrency='USDT', settleCurrency='USDT',
                     expireDate=ms('2024-03-29T08:00'), status='Open', isInverse=False, tickSize=0.1,
                     lotSize=1, multiplier=0.001, maxPrice=1000000),
            ]}
        assert query['symbol'] == native
        if params['uta']:
            assert path == '/api/ua/v1/market/kline' and query['interval'] == '1hour'
            family = query['tradeType']
            marker = {'FUTURES': '802', 'SPOT': '302'}[family]
            rows = [[str(ms(t) // 1000), *[marker] * 4, '0', '0'] for t in (FIRST, last)
                    if int(query['startAt']) <= ms(t) // 1000 < int(query['endAt'])]
            return {'code': '200000', 'data': {'symbol': native, 'tradeType': family, 'list': rows}}
        assert path == '/api/v1/kline/query' and query['granularity'] == '60'
        return {'code': '200000', 'data': [[ms(t), 802, 802, 802, 802, 0] for t in (FIRST, last)
                                          if int(query['from']) <= ms(t) < int(query['to'])]}

    transport, calls = recording_transport(respond, budget=3)
    exchange.session.mount('https://', transport)
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        markets = exchange.fetch_contract_markets()
        exchange.set_markets(markets)
        market, = markets
        assert market['type'] == 'future' and ('kucoin', 'future') not in HISTORY_CAPABILITIES
        assert len(calls) == 1
        calls.clear()
        if 'interval' in params:
            assert_reserved(pool, market['symbol'], 'interval', 'timeframe', calls)
        elif 'symbol' in params:
            assert_reserved(pool, market['symbol'], 'symbol', 'symbol', calls)
        elif conflict:
            assert_conflict(pool, market['symbol'], conflict, 'market type future', params[conflict], calls)
        else:
            assert_bounds(pool.history_bounds(market['symbol'], '1h'), 'known', FIRST, last)
            assert len(calls) == 2
            if params['uta']:
                assert all(query['tradeType'] == 'FUTURES' for _, _, _, query in calls)


@pytest.mark.parametrize('price, wire_id', [
    ('mark', 'XBTUSDTM-mark-price'),
    ('index', 'XBTUSDTM-index-price'),
    ('premiumIndex', 'XBTUSDTM-premium-index'),
    ('unsupported', None),
    (None, 'XBTUSDTM'),
])
@pytest.mark.parametrize('override', [False, True])
def test_kucoin_uta_price_series(tmp_path, price, wire_id, override):
    symbol, native = 'BTC/USDT:USDT', 'XBTUSDTM'
    last = '2024-02-05T09:00'
    params = {'price': price} if price is not None else {'uta': True}
    if override:
        params['symbol'] = native

    def respond(path, query):
        assert path == '/api/ua/v1/market/kline'
        assert query['tradeType'] == 'FUTURES' and query['interval'] == '1hour'
        assert query['symbol'] == (native if override else wire_id)
        marker = '802' if query['symbol'] == native else '602'
        rows = [[str(ms(t) // 1000), *[marker] * 4, '0', '0'] for t in (FIRST, last)
                if int(query['startAt']) <= ms(t) // 1000 < int(query['endAt'])]
        return {'code': '200000', 'data': {'symbol': query['symbol'], 'tradeType': 'FUTURES', 'list': rows}}

    transport, calls = recording_transport(respond, budget=6)
    pool = lti.Indicators('ccxt.kucoin', FIRST, last, exchange_params=params,
                          quotation_database=str(tmp_path / 'kucoin.sqlite'))
    install_market(pool, symbol, native, 'linear', transport)
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if override:
            assert_reserved(pool, symbol, 'symbol', 'symbol', calls)
            with pytest.raises(LTIExceptionBadParameterValue, match='symbol.*LTI symbol'):
                pool.OHLCV(symbol, '1h', FIRST, FIRST)
            assert not calls
        elif wire_id is None:
            with pytest.raises(ccxt.NotSupported, match='price parameter'):
                pool.history_bounds(symbol, '1h')
            assert not calls
        else:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, last)
            assert [int(query['startAt']) for _, _, _, query in calls] == [ms(FIRST) // 1000, ms(last) // 1000]


@pytest.mark.parametrize('kind, params, conflict', [
    ('delivery', {'price': 'mark', 'kLineType': 'index'}, 'kLineType'),
    ('delivery', {'price': 'mark', 'kLineType': 'mark'}, None),
    ('perpetual', {'price': 'mark', 'kLineType': 'index'}, 'kLineType'),
    ('perpetual', {'price': 'mark', 'kLineType': 'mark'}, None),
    ('delivery', {'uta': True, 'price': 'mark', 'type': 'INDEX'}, 'type'),
    ('delivery', {'uta': True, 'price': 'mark', 'type': 'MARK'}, None),
    pytest.param('delivery', {'price': 'mark', 'productType': 'USDT-FUTURES', 'category': 'USDC-FUTURES'},
                 None, id='classic-active-product'),
    pytest.param('delivery', {'price': 'mark', 'productType': 'USDC-FUTURES', 'category': 'USDT-FUTURES'},
                 'productType', id='classic-conflicting-product'),
    pytest.param('delivery', {'price': 'mark', 'category': 'USDT-FUTURES'}, None, id='classic-category'),
    pytest.param('delivery', {'price': 'mark', 'category': 'USDC-FUTURES'}, 'category',
                 id='classic-conflicting-category'),
    ('stock', {'interval': '30m'}, 'interval'),
    ('stock', {'interval': '1H'}, 'interval'),
    ('stock', {'granularity': 'unused'}, 'granularity'),
])
def test_bitget_candle_type_follows_active_method(tmp_path, monkeypatch, kind, params, conflict):
    monkeypatch.setattr(ccxt.Exchange, 'milliseconds', staticmethod(lambda: ms('2024-02-06T06:30')))
    last = '2024-02-05T08:00'
    pool = lti.Indicators('ccxt.bitget', FIRST, last, exchange_params=params,
                          quotation_database=str(tmp_path / 'bitget.sqlite'))
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False
    raw = dict(baseCoin='ETH', quoteCoin='USDT', symbol='ETHUSDT', symbolType=kind,
               pricePrecision='2', quantityPrecision='3', priceEndStep='1', pricePlace='2',
               volumePlace='3', sizeMultiplier='0.001', supportMarginCoins=['USDT'])
    if kind == 'delivery':
        raw.update(symbol='ETHUSDT_240329', deliveryTime=str(ms('2024-03-29T08:00')))
    market = exchange.parse_market(raw)
    exchange.set_markets([market])

    def respond(path, query):
        uta = kind == 'stock' or params.get('uta')
        assert path == ('/api/v3/market/candles' if uta else '/api/v2/mix/market/candles')
        assert query['symbol'] == market['id']
        if not uta:
            assert query['productType'] == params.get('productType', params.get('category', 'USDT-FUTURES'))
            assert 'category' not in query
        candle_type = query.get('type', 'market') if uta else query['kLineType']
        marker = {'market': '100', 'mark': '200', 'index': '300'}[candle_type.lower()]
        return {'code': '00000', 'data': [[query['startTime'], *[marker] * 4, '0', '0', '0']]}

    transport, calls = recording_transport(respond, budget=2)
    exchange.session.mount('https://', transport)
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if conflict in ('interval', 'granularity'):
            assert_reserved(pool, market['symbol'], conflict, 'timeframe', calls)
        elif conflict:
            expected = 'market product USDT-FUTURES' if conflict in ('productType', 'category') else 'candle type mark'
            assert_conflict(pool, market['symbol'], conflict, expected, params[conflict], calls)
        else:
            assert_bounds(pool.history_bounds(market['symbol'], '1h'), 'known', FIRST, last)
            assert [int(query['startTime']) for _, _, _, query in calls] == [ms(FIRST), ms(last)]
            if kind == 'stock':
                assert all(query['interval'] == '1H' and 'kLineType' not in query for _, _, _, query in calls)


@pytest.mark.parametrize('contract_type, category', [
    (contract_type, category)
    for contract_type in ('LinearPerpetual', 'LinearFutures', None)
    for category in ('linear', 'inverse')
] + [('LinearPerpetual', 'ambiguous-id')])
def test_bybit_category_from_catalog(tmp_path, contract_type, category):
    last = '2024-02-05T08:00'
    pool = lti.Indicators('ccxt.bybit', FIRST, last, exchange_params={
        'category': 'linear' if category == 'ambiguous-id' else category,
    }, quotation_database=str(tmp_path / 'bybit.sqlite'))
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False

    def respond(path, query):
        native_category = query['category']
        if path == '/v5/market/instruments-info':
            entry = dict(symbol='BTCUSDT', baseCoin='BTC', quoteCoin='USDT', status='Trading',
                         settleCoin='USDT' if native_category == 'linear' else 'BTC', deliveryTime='0')
            if native_category == 'inverse':
                entry['contractType'] = 'InversePerpetual'
            elif contract_type:
                entry['contractType'] = contract_type
            data = dict(category=native_category, list=[] if query.get('status') else [entry])
        else:
            assert path == '/v5/market/kline' and query['symbol'] == 'BTCUSDT' and query['interval'] == '60'
            marker = '100' if native_category == 'linear' else '200'
            data = dict(category=native_category, symbol=query['symbol'],
                        list=[[query['start'], *[marker] * 4, '0', '0']])
        return 200, None, dict(retCode=0, retMsg='OK', result=data)

    calls = []
    exchange.session.mount('https://', make_tape(respond, calls.append))
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        markets = exchange.fetch_future_markets({'category': 'linear'})
        if category == 'ambiguous-id':
            markets += exchange.fetch_future_markets({'category': 'inverse'})
        exchange.set_markets(markets)
        linear = markets[0]
        assert linear['linear'] is True and linear['inverse'] is False
        if contract_type is None:
            assert linear['type'] is None and ('bybit', None) not in HISTORY_CAPABILITIES
        calls.clear()
        if category == 'inverse':
            assert_conflict(pool, linear['symbol'], 'category', 'market category linear', category, calls)
        elif category == 'ambiguous-id':
            assert_bounds(pool.history_bounds(linear['id'], '1h'), 'unknown')
            assert not calls
        else:
            assert_bounds(pool.history_bounds(linear['symbol'], '1h'), 'known', FIRST, last)
            assert [int(call['query']['start']) for call in calls] == [ms(FIRST), ms(last)]
            assert all(call['query']['category'] == 'linear' for call in calls)


@pytest.mark.parametrize('params, reserved', [
    ({}, None),
    ({'locale': 'en-US'}, None),
    ({'symbol': False}, ('symbol', 'symbol')),
    ({'product_id': 'ETH-USD'}, ('product_id', 'symbol')),
    ({'product_id': 'SOL-USD'}, ('product_id', 'symbol')),
    ({'symbol': False, 'product_id': 'SOL-USD'}, ('symbol', 'symbol')),
    ({'granularity': 'ONE_HOUR'}, ('granularity', 'timeframe')),
    ({'granularity': 'THIRTY_MINUTE'}, ('granularity', 'timeframe')),
])
def test_coinbase_active_selectors(tmp_path, params, reserved):
    symbol = 'ETH/USD'
    last = '2024-02-05T08:00'

    def respond(path, query):
        product_id = params.get('product_id', 'ETH-USD')
        assert path == f'/api/v3/brokerage/market/products/{product_id}/candles'
        assert query['granularity'] == 'ONE_HOUR'
        assert int(query['start']) in (ms(FIRST) // 1000, ms(last) // 1000)
        price = '100' if product_id == 'ETH-USD' else '200'
        row = dict(start=query['start'], open=price, high=price, low=price, close=price, volume='0')
        return {'candles': [row]}

    transport, calls = recording_transport(respond, budget=2)
    pool = lti.Indicators('ccxt.coinbase', FIRST, last, exchange_params=params,
                          quotation_database=str(tmp_path / 'coinbase.sqlite'))
    install_market(pool, symbol, 'ETH-USD', 'spot', transport)
    exchange = pool.source_data.online_source.exchange
    eth = exchange.market(symbol)
    exchange.set_markets([eth, {**eth, 'id': 'SOL-USD', 'symbol': 'SOL/USD', 'base': 'SOL', 'baseId': 'SOL'}])
    exchange.enableRateLimit = False
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if reserved:
            assert_reserved(pool, symbol, *reserved, calls)
        else:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, last)
            assert len(calls) == 2


@pytest.mark.parametrize('market, price', [
    ('spot', 'mark'), ('spot', 'index'), ('spot', 'premiumIndex'), ('spot', None), ('linear', 'mark'),
])
def test_binance_price_selector_respects_spot(tmp_path, market, price):
    spot = market == 'spot'
    symbol = 'BTC/USDT' if spot else 'BTC/USDT:USDT'
    last = '2024-02-05T08:00'
    derivative_paths = {
        'mark': '/fapi/v1/markPriceKlines', 'index': '/fapi/v1/indexPriceKlines',
        'premiumIndex': '/fapi/v1/premiumIndexKlines',
    }

    def respond(path, query):
        assert path == (derivative_paths[price] if price else '/api/v3/klines')
        assert query['pair' if price == 'index' else 'symbol'] == 'BTCUSDT' and query['interval'] == '1h'
        start = int(query.get('startTime', 0))
        end = int(query.get('endTime', ms(last)))
        openings = [opening for opening in (ms(FIRST), ms(last)) if start <= opening <= end]
        if 'startTime' not in query:
            openings.reverse()
        return [[opening, '100', '101', '99', '100', '0', opening + 3_599_999, '0', 0, '0', '0', '0']
                for opening in openings[:int(query['limit'])]]

    transport, calls = recording_transport(respond, budget=8)
    pool = lti.Indicators('ccxt.binance', FIRST, last, exchange_params={'price': price} if price else {},
                          quotation_database=str(tmp_path / 'binance.sqlite'))
    install_market(pool, symbol, 'BTCUSDT', market, transport)
    exchange = pool.source_data.online_source.exchange
    exchange.enableRateLimit = False
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if spot and price:
            assert_conflict(pool, symbol, 'price', 'market type spot', price, calls)
            assert pool.OHLCV(symbol, '1h', FIRST, FIRST).close.tolist() == [100]
            assert calls and all(path == derivative_paths[price] for _, _, path, _ in calls)
        else:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, last)
            assert len(calls) == 2


@pytest.mark.parametrize('exchange_id, key, value', [
    pytest.param('binance', 'step', '²', id='binance-digit'),
    pytest.param('binance', 'interval', '9' * 4301 + 'h', id='binance-long-duration'),
    pytest.param('bitstamp', 'step', '²', id='bitstamp-digit'),
    pytest.param('bitstamp', 'step', '9' * 4301, id='bitstamp-long-step'),
])
def test_unparseable_numeric_selector(tmp_path, exchange_id, key, value):
    binance = exchange_id == 'binance'
    symbol, native = ('BTC/USDT', 'BTCUSDT') if binance else ('ETH/USD', 'ethusd')
    params = {key: value}
    if binance:
        params['price'] = 'mark'
    pool = lti.Indicators(f'ccxt.{exchange_id}', FIRST, FIRST, exchange_params=params,
                          quotation_database=str(tmp_path / 'step.sqlite'))

    def respond(path, query):
        pytest.fail(f'unexpected candle request: {path}')

    transport, calls = recording_transport(respond, budget=0)
    install_market(pool, symbol, native, 'spot', transport)
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(pool.source_data.online_source.exchange):
        if binance and key == 'step':
            assert_conflict(pool, symbol, 'price', 'market type spot', 'mark', calls)
        else:
            assert_reserved(pool, symbol, key, 'timeframe', calls)


@pytest.mark.parametrize('witness', [
    'same-series', 'invalid', 'other-symbol', 'other-timeframe', 'invalid-first', 'valid-first',
    'disputed', 'earlier-floor',
])
def test_bybit_refutes_floor_before_ordinary_prefix_timeout(ccxt_wire, utc_clock, tmp_path, witness):
    tape = ccxt_wire['bybit']
    old_rows = [candle(FIRST), candle(RIGHT)]
    base_symbol = 'BTC/USDT'
    native_id = 'ETHUSDT' if witness == 'other-symbol' else 'BTCUSDT'
    symbol = 'ETH/USDT' if witness == 'other-symbol' else base_symbol
    timeframe = '2h' if witness == 'other-timeframe' else '1h'
    early = '2022-08-03T12:00' if timeframe == '2h' else '2022-08-03T13:00'
    step = 7_200_000 if timeframe == '2h' else 3_600_000
    floor = '2022-08-02T13:00' if witness == 'earlier-floor' else FIRST
    proof_rows = [candle(floor), candle(RIGHT)]
    row = candle(early, -1 if witness == 'invalid' else 0)
    volumes = {'invalid-first': [-1, 0], 'valid-first': [0, -1], 'disputed': [0, 7]}.get(witness)
    refutes = witness in ('same-series', 'invalid-first', 'valid-first')
    timeout = requests.ConnectTimeout('ordinary prefix unavailable')
    database = str(tmp_path / 'shared.sqlite')
    events = []
    queries = []
    writer_attempts = []
    with ExitStack() as stack:
        def make_pool(**kwargs):
            pool = lti.Indicators('ccxt.bybit', request_trys=1, quotation_database=database, **kwargs)
            stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
            if pool.source_data.online_source is not None:
                stack.enter_context(closing(pool.source_data.online_source.exchange))
            return pool

        reader = make_pool()
        writer = make_pool()
        exchange = reader.source_data.online_source.exchange
        original = exchange.session.get_adapter('https://api.bybit.com')
        database_connection = writer.source_data.sql_bars_cache.sl3base
        database_connection.execute(
            "INSERT INTO quotes_legacy VALUES ('ccxt.bybit', 'unrelated/market', 3600000, 19207, 0, ?,?,?,?,?,?)",
            tuple(bytes([field]) for field in range(6)))
        before = quote_rows(reader)
        assert len(before) == 1
        assert not stored_starts(reader)
        rows = [candle(early, volume) for volume in reversed(volumes)] if volumes else [row]
        expected = [] if refutes else [(ms(floor),)]

        def respond(path, query):
            queries.append(query)
            if len(queries) == 1:
                events.append('reader-page-sent')
                tape.put('spot', 'BTCUSDT', '1h', proof_rows)
                before_write = len(tape.transport_attempts)
                assert_bounds(writer.history_bounds(base_symbol, '1h'), 'known', floor, RIGHT)
                writer_attempts.extend(tape.transport_attempts[before_write:])
                assert stored_starts(reader) == [(ms(floor),)]
                events.append('writer-confirmed')
                tape.put('spot', native_id, timeframe, rows)
                result = original.respond(path, query)
                assert int(result['result']['list'][0][0]) == ms(early)
                if volumes:
                    assert [int(item[5]) for item in result['result']['list']] == volumes
                events.append('reader-page-returned')
                return 200, None, result

            events.append('reader-prefix-sent')
            assert len(queries) == 2 and int(query['end']) == ms(early) - step
            assert stored_starts(reader) == stored_starts(writer) == expected
            raise timeout

        exchange.session.mount('https://', make_tape(respond, lambda event: None))
        with pytest.raises(ccxt.RequestTimeout) as failure:
            reader.OHLCV(symbol, timeframe, early, early)
        assert failure.value.__cause__ is timeout
        assert failure.value.details.reason == 'read_failed'
        observed = None if witness == 'invalid' else np.datetime64(early, 'ms')
        assert failure.value.details.observed_first == failure.value.details.observed_last == observed
        assert events == ['reader-page-sent', 'writer-confirmed', 'reader-page-returned', 'reader-prefix-sent']
        assert writer_attempts and len(queries) == 2
        assert quote_rows(reader) == before
        assert stored_starts(reader) == expected
        local = make_pool(cache_only=True)
        assert_bounds(local.history_bounds(base_symbol, '1h'),
                      *('unknown',) if refutes else ('partial', floor))

        exchange.session.mount('https://', original)
        if witness in ('same-series', 'invalid', 'other-symbol', 'other-timeframe', 'invalid-first', 'valid-first'):
            tape.put('spot', native_id, timeframe, rows)
            control = lti.Indicators('ccxt.bybit', request_trys=1,
                                     quotation_database=str(tmp_path / 'control.sqlite'))
            stack.enter_context(closing(control.source_data.sql_bars_cache.sl3base))
            client = stack.enter_context(closing(control.source_data.online_source.exchange))
            control_tape = client.session.get_adapter('https://api.bybit.com')
            control_queries = []

            def without_writer(path, query):
                control_queries.append(query)
                if len(control_queries) == 2:
                    raise timeout
                assert len(control_queries) == 1
                return 200, None, control_tape.respond(path, query)

            client.session.mount('https://', make_tape(without_writer, lambda event: None))
            with pytest.raises(ccxt.RequestTimeout) as control_failure:
                control.OHLCV(symbol, timeframe, early, early)
            assert control_failure.value.__cause__ is timeout
            assert control_failure.value.details == failure.value.details
            assert control_queries == queries
            assert not quote_rows(control) and not stored_starts(control)

        if refutes:
            tape.put('spot', native_id, timeframe, [row, *old_rows])
            n = len(tape.queries)
            assert_bounds(reader.history_bounds(base_symbol, '1h'), 'known', early, RIGHT)
            recheck = tape.queries[n:]
            assert any(q.start == 0 and q.end == ms(early) - 1 for q in recheck)
            assert recheck[-1].start is None and recheck[-1].end == ms(RIGHT) + 3_599_999
            assert quote_rows(reader) == before


def test_bybit_refutes_concurrent_start_with_successful_prefix(ccxt_wire, utc_clock, tmp_path):
    tape = ccxt_wire['bybit']
    symbol = 'BTC/USDT'
    early, prefix = '2024-02-01T05:00', '2024-02-01T00:00'
    db = str(tmp_path / 'success.sqlite')
    with ExitStack() as stack:
        reader = lti.Indicators('ccxt.bybit', quotation_database=db, request_trys=1)
        writer = lti.Indicators('ccxt.bybit', quotation_database=db, request_trys=1)
        for pool in (reader, writer):
            stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
            stack.enter_context(closing(pool.source_data.online_source.exchange))
        exchange = reader.source_data.online_source.exchange
        original = exchange.session.get_adapter('https://api.bybit.com')
        events = []

        def respond(path, query):
            events.append(query)
            if len(events) == 1:
                tape.put('spot', 'BTCUSDT', '1h', [candle(FIRST), candle(RIGHT)])
                assert_bounds(writer.history_bounds(symbol, '1h'), 'known', FIRST, RIGHT)
                assert stored_starts(reader) == [(ms(FIRST),)]
                tape.put('spot', 'BTCUSDT', '1h', [candle(early, 0)])
            elif len(events) == 2:
                assert stored_starts(reader) == []
                assert int(query['end']) == ms(early) - 3_600_000
                tape.put('spot', 'BTCUSDT', '1h', [candle(prefix), candle(early, 0)])
            return 200, None, original.respond(path, query)

        exchange.session.mount('https://', make_tape(respond, lambda event: None))
        actual = reader.OHLCV(symbol, '1h', early, early)
        assert actual.time.tolist() == [np.datetime64(early, 'ms').item()]
        assert actual.volume.tolist() == [0]
        labels = np.concatenate(tuple(reader._retained_source_labels(symbol, Timeframe.t1h)))
        assert np.count_nonzero(labels == np.datetime64(early, 'ms')) == 1
        assert not stored_starts(reader)
