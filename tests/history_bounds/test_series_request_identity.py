"""CCXT wire selectors and the quotation identity they can safely reuse."""

from contextlib import ExitStack, closing
import sqlite3

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti
from adapters.test_pagination_http import install_market
from .assertions import assert_bounds
from .test_persistent_ccxt_identity import ALIAS, SPOT, SWAP, full_day, open_pool
from .test_probe_page_bounds import recording_transport
from .wire import ms


DAY = '2024-01-05'
HOUR = 3_600_000


def pool_for(stack, path, venue, params, *, local=False, day=DAY):
    pool = lti.Indicators(f'ccxt.{venue}', day, day, quotation_database=str(path),
                          exchange_params=params, cache_only=local, request_trys=1)
    stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
    if not local:
        stack.enter_context(closing(pool.source_data.online_source.exchange))
    return pool


def stored_days(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("""
            SELECT symbol, market_id, timeframe, series_params, day, o.series_id IS NOT NULL
            FROM quotes JOIN series USING (series_id)
            LEFT JOIN quote_origins o USING (series_id, day)
            ORDER BY series.series_id, day
            """).fetchall()


@pytest.mark.parametrize('venue,override,aligned,foreign_price', [
    ('bybit', {'category': 'linear'}, {'category': 'spot', 'interval': '60'}, 800),
    ('binance', {'interval': '2h'}, {'interval': '1h'}, 600),
    ('binance', {'symbol': 'ETHUSDT'}, {'symbol': ALIAS}, 700),
])
@pytest.mark.parametrize('warm', [False, True])
def test_native_override_isolates_quote_and_derived_outputs(tmp_path, ccxt_wire, venue, override, aligned,
                                                           foreign_price, warm):
    tape = ccxt_wire[venue]
    tape.put('spot', ALIAS, '1h', full_day(DAY, 100))
    tape.put('linear', ALIAS, '1h', full_day(DAY, 800))
    tape.put('spot', ALIAS, '2h', full_day(DAY, 600)[::2])
    tape.put('spot', 'ETHUSDT', '1h', full_day(DAY, 700))
    path = tmp_path / 'series.db'
    with ExitStack() as stack:
        # Keep the same memory caches while exercising both request orders.
        pool = pool_for(stack, path, venue, {})
        settings = pool.source_data.online_source.exchange_params
        if warm:
            assert pool.SMA(SPOT, '1h', period=2).sma[-1] == 100
        expected = stored_days(path)
        settings.update(override)
        assert pool.SMA(SPOT, '1h', period=2).sma[-1] == foreign_price
        query = tape.queries[-1]
        assert (query.market, query.symbol, query.timeframe) == (
            override.get('category', 'spot'), override.get('symbol', ALIAS), override.get('interval', '1h'))
        assert stored_days(path) == expected
        assert_bounds(pool.history_bounds(SPOT, '1h', cache_only=True), 'unknown')
        local = pool_for(stack, path, venue, override, local=True)
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV(SPOT, '1h')
        settings.clear()
        assert pool.SMA(SPOT, '1h', period=2).sma[-1] == 100

    before = len(tape.queries)
    with ExitStack() as stack:
        for local in (False, True):
            matching = pool_for(stack, path, venue, aligned, local=local)
            assert matching.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
            assert_bounds(matching.history_bounds(SPOT, '1h', cache_only=True), 'known', DAY, DAY + 'T23:00')
    assert len(tape.queries) == before == 2 + int('interval' in override)
    assert stored_days(path) == [(SPOT, ALIAS, HOUR, '{}', ms(DAY) // (24 * HOUR), 1)]


def test_inactive_native_name_still_reuses_binance_spot_series(tmp_path, ccxt_wire):
    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(DAY, 100))
    path = tmp_path / 'series.db'
    extra = {'instId': 'inactive', 'unrelated': 'fixture-only'}
    with ExitStack() as stack:
        for settings, local in ((extra, False), ({}, False), (extra, True)):
            pool = open_pool(stack, path, DAY, DAY, exchange_params=settings, cache_only=local)
            assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
    assert len(tape.queries) == 1
    assert 'instId=inactive' in tape.transport_attempts[-1]
    assert len(stored_days(path)) == 1
    assert b'fixture-only' not in path.read_bytes()


@pytest.mark.parametrize('warm', (False, True))
@pytest.mark.parametrize('venue', ['kucoin', 'interactivebrokers'])
def test_native_id_can_override_price_or_market(tmp_path, monkeypatch, venue, warm):
    path = tmp_path / 'series.db'
    events = []
    if venue == 'kucoin':
        symbol, market_id, key = SWAP, 'XBTUSDTM', 'symbol'
        normal, aligned, foreign = {'price': 'mark'}, 'XBTUSDTM-mark-price', 'XBTUSDTM'

        def respond(path, request):
            assert request['tradeType'] == 'FUTURES' and request['interval'] == '1hour'
            native = request[key]
            events.append(native)
            price = {aligned: 200, foreign: 100}[native]
            return {'code': '200000', 'data': {'tradeType': 'FUTURES', 'symbol': native, 'list': [
                [str(t // 1000), *([str(price)] * 4), '0', '0'] for t, *_ in full_day(DAY, price)]}}

        transport, _ = recording_transport(respond, 3)
    else:
        symbol, market_id, key = 'AAA/USD', '101', 'conid'
        normal, aligned, foreign = {}, '101', '202'
        markets = [{'id': identifier, 'symbol': base + '/USD', 'type': 'stock', 'stock': True, 'spot': False,
                    'base': base, 'quote': 'USD', 'baseId': base, 'quoteId': 'USD'}
                   for identifier, base in ((aligned, 'AAA'), (foreign, 'BBB'))]

        def respond(exchange, path, api, method, request, **kwargs):
            assert path == 'v1/api/iserver/marketdata/history' and request['bar'] == '1h'
            native = request[key]
            events.append(native)
            price = {aligned: 200, foreign: 100}[native]
            return {'data': [dict(zip(('t', 'o', 'h', 'l', 'c', 'v'), row)) for row in full_day(DAY, price)]}

        monkeypatch.setattr(ccxt.interactivebrokers, 'authenticate', lambda *args: None)
        monkeypatch.setattr(ccxt.interactivebrokers, 'load_markets', ccxt.Exchange.load_markets)
        monkeypatch.setattr(ccxt.interactivebrokers, 'fetch_markets', lambda *args, **kwargs: markets)
        monkeypatch.setattr(ccxt.interactivebrokers, 'request', respond)

    def read(settings, local=False):
        with ExitStack() as stack:
            pool = pool_for(stack, path, venue, settings, local=local)
            if venue == 'kucoin' and not local:
                install_market(pool, symbol, market_id, 'linear', transport)
            return pool.OHLCV(symbol, '1h').close.tolist()

    if warm:
        assert read(normal) == [200] * 24
    assert read(normal | {key: foreign}) == [100] * 24
    assert len(stored_days(path)) == int(warm)
    if not warm:
        assert read(normal) == [200] * 24
    with pytest.raises(lti.LTIExceptionCacheMiss):
        read(normal | {key: foreign}, local=True)
    for local in (False, True):
        assert read(normal | {key: aligned}, local=local) == [200] * 24
    assert events == ([aligned, foreign] if warm else [foreign, aligned])
    days = stored_days(path)
    assert len(days) == 1 and days[0][:3] == (symbol, market_id, HOUR) and days[0][-1] == 1


@pytest.mark.parametrize('venue,market_id,params,prices,json_keys', [
    ('bingx', 'BTC-USDT', ({'timeZone': 8}, {'timeZone': 0}), (800, 100), ('{"timeZone":480}', '{}')),
    ('htx', 'BTC-USDT', ({'priceType': 'Mark'}, {'priceType': 'mark'}), (100, 200),
     ('{"price":"Mark"}', '{"price":"mark"}')),
    ('krakenfutures', 'PF_XBTUSD', ({'price': 'spot'}, {'price': 'index'}), (300, 300),
     ('{"price":"index"}',)),
    ('mexc', 'BTC_USDT', ({'price': 'default'}, {}), (100, 100), ('{}',)),
])
@pytest.mark.parametrize('reverse', (False, True))
def test_effective_properties_round_trip(tmp_path, utc_clock, monkeypatch, venue, market_id, params, prices,
                                         json_keys, reverse):
    symbol, kind = (SPOT, 'spot') if venue == 'bingx' else (SWAP, 'linear')
    monkeypatch.setattr(ccxt.Exchange, 'seconds', staticmethod(lambda: ms(utc_clock.value) // 1000))

    def respond(path, query):
        if venue == 'bingx':
            price = {0: 100, 8: 800}[int(query['timeZone'])]
            return {'code': 0, 'msg': '', 'data': [
                dict(time=t, open=o, high=h, low=l, close=c, volume=v) for t, o, h, l, c, v in full_day(DAY, price)]}
        if venue == 'htx':
            price = 200 if 'mark_price' in path else 100
            return {'status': 'ok', 'data': [
                dict(id=t // 1000, open=o, high=h, low=l, close=c, vol=v) for t, o, h, l, c, v in full_day(DAY, price)]}
        if venue == 'krakenfutures':
            assert '/spot/' in path
            return {'candles': [
                dict(time=t, open=o, high=h, low=l, close=c, volume=v) for t, o, h, l, c, v in full_day(DAY, 300)]}
        assert 'kline/' in path
        return {'success': True, 'code': 0, 'data': {
            'time': [t // 1000 for t, *_ in full_day(DAY, 100)],
            **{name: [100] * 24 for name in ('open', 'high', 'low', 'close', 'vol', 'amount')}}}

    transport, log = recording_transport(respond, 2)
    path = tmp_path / 'series.db'

    def read(settings, price, local):
        with ExitStack() as stack:
            pool = pool_for(stack, path, venue, settings, local=local)
            if not local:
                install_market(pool, symbol, market_id, kind, transport)
            assert pool.OHLCV(symbol, '1h').close.tolist() == [price] * 24
            identity = pool.source_data.market_read(symbol, local=local).instrument
            series_id = pool.source_data.sql_bars_cache._series_id(identity, HOUR)
            return identity, series_id

    order = (1, 0) if reverse else (0, 1)
    online = {i: read(params[i], prices[i], False) for i in order}
    reopened = {i: read(params[i], prices[i], True) for i in reversed(order)}
    assert online == reopened
    if venue == 'bingx':
        assert read({}, 100, True) == online[1]
    assert (online[0] == online[1]) == (len(json_keys) == 1)
    assert len(log) == len(json_keys)
    assert [row[3] for row in stored_days(path)] == list(reversed(json_keys) if reverse else json_keys)


@pytest.mark.parametrize('right', ['until', 'endTime'])
def test_native_left_and_right_do_not_publish_a_truncated_day(tmp_path, ccxt_wire, right):
    tape = ccxt_wire['binance']
    rows = full_day(DAY, 100)
    for i, row in enumerate(rows):
        row[1:5] = [100 + i] * 4
    tape.put('spot', ALIAS, '1h', rows)
    path = tmp_path / 'series.db'
    with ExitStack() as stack:
        pool = open_pool(stack, path, DAY, DAY, exchange_params={'startTime': ms(DAY), right: ms(DAY) + 12 * HOUR})
        assert pool.OHLCV(SPOT, '1h', time_end=DAY + 'T12:00').close.tolist() == list(range(100, 113))
        assert not stored_days(path)
        assert_bounds(pool.history_bounds(SPOT, '1h', cache_only=True), 'unknown')
        # Check both memory and the shared database after the clipped read.
        pool.source_data.online_source.exchange_params.clear()
        np.testing.assert_array_equal(pool.OHLCV(SPOT, '1h').close, np.arange(100, 124))
        reopened = open_pool(stack, path, DAY, DAY, cache_only=True)
        np.testing.assert_array_equal(reopened.OHLCV(SPOT, '1h').close, np.arange(100, 124))
        assert len(tape.queries) >= 2
