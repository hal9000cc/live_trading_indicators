"""Public CCXT regressions for the owner's TASK-117 decisions."""

from contextlib import ExitStack, closing

import numpy as np
import pytest

import live_trading_indicators as lti
from adapters.test_pagination_http import bitget_spot, install_market
from history_bounds.assertions import assert_bounds
from history_bounds.conftest import ccxt_wire, utc_clock
from history_bounds.test_series_request_identity import (
    ALIAS, DAY, HOUR, SPOT, SWAP, full_day, ms, pool_for, recording_transport, stored_days,
)


def assert_reserved(pool, symbol, key, argument, calls):
    db = pool.source_data.sql_bars_cache.sl3base
    before = len(calls), db.total_changes, list(db.iterdump())
    for read in (lambda: pool.OHLCV(symbol, '1h'),
                 lambda: pool.SMA(symbol, '1h', period=2),
                 lambda: pool.history_bounds(symbol, '1h'),
                 lambda: pool.history_bounds(symbol, '1h', cache_only=True)):
        with pytest.raises(lti.LTIExceptionBadParameterValue, match=rf'exchange_params {key}.*LTI {argument}'):
            read()
    assert (len(calls), db.total_changes, list(db.iterdump())) == before


@pytest.mark.parametrize('venue', ['bingx', 'bitget'])
@pytest.mark.parametrize('key, argument, hour', [
    ('startTime', 'time_begin', 0), ('until', 'time_end', 12), ('endTime', 'time_end', 12),
])
def test_native_window_rejected_before_publication(tmp_path, utc_clock, venue, key, argument, hour):
    rows = full_day(DAY, 100)
    for i, row in enumerate(rows):
        row[1:5] = [100 + i] * 4

    def bingx(path, query):
        assert path == '/openApi/spot/v1/market/kline'
        end = int(query.get('endTime', ms(DAY) + 24 * HOUR))
        return {'code': 0, 'msg': '', 'data': [
            dict(time=t, open=o, high=h, low=l, close=c, volume=v)
            for t, o, h, l, c, v in rows
            if int(query['startTime']) <= t <= end][:int(query['limit'])]}

    transport, log = recording_transport(bitget_spot(rows) if venue == 'bitget' else bingx, 6)
    path = tmp_path / 'window.sqlite'
    params = {key: ms(DAY) + hour * HOUR}
    with ExitStack() as stack:
        pool = pool_for(stack, path, venue, params)
        install_market(pool, SPOT, ALIAS if venue == 'bitget' else 'BTC-USDT', 'spot', transport)
        settings = pool.source_data.online_source.exchange_params
        assert_reserved(pool, SPOT, key, argument, log)
        assert not stored_days(path) and not log
        settings.clear()
        np.testing.assert_array_equal(pool.OHLCV(SPOT, '1h').close, np.arange(100, 124))
        sent = len(log)
        baseline = stored_days(path)
        assert len(baseline) == 1 and baseline[0][-1] == 1
        settings.update(params)
        assert_reserved(pool, SPOT, key, argument, log)
        local_bad = pool_for(stack, path, venue, params, local=True)
        assert_reserved(local_bad, SPOT, key, argument, log)
        local = pool_for(stack, path, venue, {}, local=True)
        np.testing.assert_array_equal(local.OHLCV(SPOT, '1h').close, np.arange(100, 124))
        assert_bounds(local.history_bounds(SPOT, '1h'), 'known', DAY, DAY + 'T23:00')
        assert len(log) == sent and stored_days(path) == baseline


@pytest.mark.parametrize('key, argument, value', [
    ('interval', 'timeframe', '2h'), ('interval', 'timeframe', '1h'),
    ('symbol', 'symbol', 'ETHUSDT'), ('symbol', 'symbol', ALIAS),
])
def test_binance_refuses_native_selectors_and_can_grow(tmp_path, ccxt_wire, key, argument, value):
    tape = ccxt_wire['binance']
    last = '2024-01-06'
    tape.put('spot', ALIAS, '1h', full_day(DAY, 100) + full_day(last, 120))
    path = tmp_path / 'flex.sqlite'
    with ExitStack() as stack:
        pool = lti.Indicators('ccxt.binance', quotation_database=str(path),
                              exchange_params={key: value}, request_trys=1)
        db = stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
        adapter = pool.source_data.online_source
        stack.enter_context(closing(adapter.exchange))
        before = list(db.iterdump())
        with pytest.raises(lti.LTIExceptionBadParameterValue, match=rf'{key}.*LTI {argument}'):
            pool.OHLCV(SPOT, '1h', DAY, DAY)
        assert not tape.queries and list(db.iterdump()) == before

        adapter.exchange_params.clear()
        assert pool.OHLCV(SPOT, '1h', DAY, DAY).close.tolist() == [100] * 24
        assert pool.SMA(SPOT, '1h', DAY, DAY, period=2).sma[-1] == 100
        expected = [100] * 24 + [120] * 24
        assert pool.OHLCV(SPOT, '1h', DAY, last).close.tolist() == expected
        assert pool.SMA(SPOT, '1h', DAY, last, period=2).sma[1:].tolist() == (
            [100] * 23 + [110] + [120] * 23)
        assert all(query.symbol == ALIAS and query.timeframe == '1h' for query in tape.queries)

        local_bad = pool_for(stack, path, 'binance', {key: value}, local=True)
        assert_reserved(local_bad, SPOT, key, argument, tape.queries)


@pytest.mark.parametrize('venue', ['kucoin', 'kucoinfutures'])
@pytest.mark.parametrize('mark_first', [False, True])
def test_kucoin_uta_resolves_price_before_cache_lookup(tmp_path, venue, mark_first):
    native = 'XBTUSDTM'
    mark = native + '-mark-price'

    def respond(endpoint, query):
        assert endpoint == '/api/ua/v1/market/kline'
        assert query['tradeType'] == 'FUTURES' and query['interval'] == '1hour'
        code = query['symbol']
        price = {native: '100', mark: '200'}[code]
        rows = [[str(t // 1000), *([price] * 4), '0', '0'] for t, *_ in full_day(DAY, float(price))]
        return {'code': '200000', 'data': {'tradeType': 'FUTURES', 'symbol': code, 'list': rows}}

    transport, log = recording_transport(respond, 6)
    path = tmp_path / 'kucoin.sqlite'

    def read(params, expected, local=False):
        with ExitStack() as stack:
            pool = pool_for(stack, path, venue, params, local=local)
            if not local:
                install_market(pool, SWAP, native, 'linear', transport)
            assert pool.OHLCV(SWAP, '1h').close.tolist() == [expected] * 24
            assert pool.SMA(SWAP, '1h', period=2).sma[1:].tolist() == [expected] * 23
            assert_bounds(pool.history_bounds(SWAP, '1h', cache_only=True), 'known', DAY, DAY + 'T23:00')

    expected = [({'uta': True, 'defaultPrice': 'mark'}, 200), ({'uta': True}, 100)]
    if not mark_first:
        expected.reverse()
    for params, price in expected:
        read(params, price)
    read({'price': 'mark'}, 200)
    for params, price in [*reversed(expected), ({'price': 'mark'}, 200)]:
        read(params, price, local=True)
    assert [query['symbol'] for _, _, _, query in log] == ([mark, native] if mark_first else [native, mark])
    assert sorted((row[3], row[-1]) for row in stored_days(path)) == [('{"price":"mark"}', 1), ('{}', 1)]

    with ExitStack() as stack:
        pool = pool_for(stack, path, venue, {'price': 'mark', 'symbol': native}, local=True)
        assert_reserved(pool, SWAP, 'symbol', 'symbol', log)


def test_bitget_settlement_validates_against_reopened_market(tmp_path):
    def respond(endpoint, query):
        price = {'USDT-FUTURES': 100, 'COIN-FUTURES': 800}[query['productType']]
        return {'code': '00000', 'data': [
            [*map(str, row), '0', '0'] for row in full_day(DAY, price)]}

    transport, log = recording_transport(respond, 8)
    path = tmp_path / 'settle.sqlite'
    with ExitStack() as stack:
        online = pool_for(stack, path, 'bitget', {})
        install_market(online, SWAP, ALIAS, 'linear', transport)
        assert online.OHLCV(SWAP, '1h').close.tolist() == [100] * 24
    sent = len(log)
    for local in (True, False):
        with ExitStack() as stack:
            ok = pool_for(stack, path, 'bitget', {'productType': 'USDT-FUTURES'}, local=local)
            assert ok.OHLCV(SWAP, '1h').close.tolist() == [100] * 24
            assert ok.SMA(SWAP, '1h', period=2).sma[-1] == 100
            assert_bounds(ok.history_bounds(SWAP, '1h', cache_only=True), 'known', DAY, DAY + 'T23:00')
            bad = pool_for(stack, path, 'bitget', {'productType': 'COIN-FUTURES'}, local=local)
            db = bad.source_data.sql_bars_cache.sl3base
            before = list(db.iterdump()), db.total_changes
            for read in (lambda: bad.OHLCV(SWAP, '1h'), lambda: bad.SMA(SWAP, '1h', period=2),
                         lambda: bad.history_bounds(SWAP, '1h', cache_only=True)):
                with pytest.raises(lti.LTIExceptionBadParameterValue, match='productType=COIN-FUTURES.*USDT-FUTURES'):
                    read()
            assert (list(db.iterdump()), db.total_changes) == before
    assert len(log) == sent == 1


def test_bitget_mode_change_does_not_reuse_prior_candles(tmp_path):
    day = '2026-12-15'

    def respond(endpoint, query):
        marker = 600 if endpoint.startswith('/api/v3/') else 100
        assert query['symbol'] == ALIAS
        return {'code': '00000', 'data': [[*map(str, row), '0', '0'] for row in full_day(day, marker)]}

    transport, log = recording_transport(respond, 8)
    path = tmp_path / 'mode.sqlite'
    with ExitStack() as stack:
        pool = pool_for(stack, path, 'bitget', {}, day=day)
        install_market(pool, SPOT, ALIAS, 'spot', transport)
        adapter = pool.source_data.online_source
        options = adapter.exchange.options['fetchOHLCV']
        assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
        assert pool.SMA(SPOT, '1h', period=2).sma[-1] == 100
        options['uta'] = True
        assert pool.OHLCV(SPOT, '1h').close.tolist() == [600] * 24
        assert pool.SMA(SPOT, '1h', period=2).sma[-1] == 600
        assert_bounds(pool.history_bounds(SPOT, '1h', cache_only=True), 'unknown')
        adapter.exchange_params['interval'] = '1H'
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='interval.*LTI timeframe'):
            pool.OHLCV(SPOT, '1h')
        adapter.exchange_params.clear()
        options['uta'] = False
        for native in (ALIAS, 'ETHUSDT'):
            adapter.exchange_params['symbol'] = native
            assert_reserved(pool, SPOT, 'symbol', 'symbol', log)
        adapter.exchange_params.clear()
        assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
        assert pool.SMA(SPOT, '1h', period=2).sma[-1] == 100
    assert [endpoint for _, _, endpoint, _ in log] == ['/api/v2/spot/market/candles', '/api/v3/market/candles']
    assert len(stored_days(path)) == 1

@pytest.mark.parametrize('category_first', [False, True])
def test_bitget_classic_spot_category_preserves_shared_cache(tmp_path, category_first):
    day = '2026-12-15'

    def respond(endpoint, query):
        assert endpoint == '/api/v2/spot/market/candles'
        assert 'productType' not in query and 'category' not in query
        return {'code': '00000', 'data': [[*map(str, row), '0', '0'] for row in full_day(day, 100)]}

    transport, log = recording_transport(respond, 3)
    path = tmp_path / 'category.sqlite'
    category = {'category': 'USDT-FUTURES'}
    order = (category, {}) if category_first else ({}, category)
    for params, local in ((order[0], False), (order[1], True), (order[1], False)):
        with ExitStack() as stack:
            pool = pool_for(stack, path, 'bitget', params, local=local, day=day)
            if not local:
                install_market(pool, SPOT, ALIAS, 'spot', transport)
            assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
            assert_bounds(pool.history_bounds(SPOT, '1h', cache_only=True), 'known', day, day + 'T23:00')
    assert len(log) == 1 and len(stored_days(path)) == 1


def test_bitget_stock_uses_uta_period_role_after_reopen(tmp_path):
    day = '2026-12-15'

    def respond(endpoint, query):
        assert endpoint == '/api/v3/market/candles' and query['interval'] == '1H'
        return {'code': '00000', 'data': [[*map(str, row), '0', '0'] for row in full_day(day, 100)]}

    transport, log = recording_transport(respond, 2)
    path = tmp_path / 'stock.sqlite'
    with ExitStack() as stack:
        pool = pool_for(stack, path, 'bitget', {}, day=day)
        install_market(pool, SPOT, ALIAS, 'spot', transport)
        pool.source_data.online_source.exchange.market(SPOT)['stock'] = True
        assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24

    with ExitStack() as stack:
        bad = pool_for(stack, path, 'bitget', {'interval': '1H'}, local=True, day=day)
        assert_reserved(bad, SPOT, 'interval', 'timeframe', log)
        allowed = pool_for(stack, path, 'bitget', {'granularity': 'unused'}, local=True, day=day)
        assert allowed.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
    assert len(log) == 1
