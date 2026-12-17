"""Public validation and UTC candle alignment on local CCXT transports."""

from contextlib import ExitStack, closing
import sqlite3

import numpy as np
import pytest

import live_trading_indicators as lti
from adapters.test_pagination_http import install_market
from history_bounds.assertions import assert_bounds
from history_bounds.test_market_instrument import FIRST, SECOND, HyperliquidTape, hyperliquid_pool
from history_bounds.test_public_candle_selectors import assert_reserved
from history_bounds.test_series_request_identity import (
    DAY, HOUR, SPOT, SWAP, full_day, ms, pool_for, recording_transport, stored_days,
)


@pytest.mark.parametrize('argument, key', [
    (argument, key)
    for argument, keys in (
        ('symbol', 'symbol symbols pair contract instId currency_pair contract_code'),
        ('timeframe', 'timeframe interval granularity period resolution'),
        ('time_begin', 'since startTime start from startAt'),
        ('time_end', 'until endTime end to endAt'),
    )
    for key in keys.split()
])
def test_common_keys_without_market_rules(tmp_path, argument, key):
    # Derive has no entry in the exchange's selector registry. A cold read
    # has neither a loaded catalogue nor an alias in SQLite.
    with ExitStack() as stack:
        for local in (False, True):
            pool = pool_for(stack, tmp_path / 'cold.sqlite', 'derive', {key: None}, local=local)
            assert_reserved(pool, 'UNKNOWN', key, argument, [])


@pytest.mark.parametrize('venue', ['gate', 'hyperliquid'])
@pytest.mark.parametrize('warm_first', [False, True])
def test_reserved_request_overrides(tmp_path, utc_clock, venue, warm_first):
    path = tmp_path / 'routes.sqlite'
    if venue == 'gate':
        def respond(endpoint, query):
            assert endpoint == '/api/v4/futures/usdt/candlesticks'
            first = {'BTC_USDT': 111, 'ETH_USDT': 888}[query['contract']]
            stride = {'1h': 1, '2h': 2}[query['interval']]
            return [
                dict(t=t // 1000, o=str(first + i), h=str(first + i), l=str(first + i), c=str(first + i), v=1)
                for i, (t, *_) in enumerate(full_day(DAY, first))
                if i % stride == 0 and int(query['from']) <= t // 1000 <= int(query['to'])
            ]

        transport, calls = recording_transport(respond, 10)
        day, symbol, expected = DAY, SWAP, np.arange(111, 135)
        selectors = [
            ('contract', 'symbol', 'BTC_USDT', 'ETH_USDT'),
            ('interval', 'timeframe', '1h', '2h'),
            ('from', 'time_begin', ms(day) // 1000, ms(day) // 1000 + 3600),
            ('to', 'time_end', (ms(day) + 23 * HOUR) // 1000, (ms(day) + 12 * HOUR) // 1000),
            ('until', 'time_end', ms(day) + 23 * HOUR, ms(day) + 12 * HOUR),
        ]

        def open_online(stack):
            pool = pool_for(stack, path, venue, {})
            install_market(pool, symbol, 'BTC_USDT', 'linear', transport)
            pool.source_data.online_source.exchange.markets[symbol]['settleId'] = 'usdt'
            return pool
    else:
        tape = HyperliquidTape()
        day, symbol, expected, calls = FIRST, '@20', np.full(24, 102), tape.candles
        req = dict(coin='@20', interval='1h', startTime=ms(FIRST), endTime=ms(SECOND) - 1)
        selectors = [
            ('req', 'symbol', req, dict(req, coin='@188')),
            ('until', 'time_end', ms(day) + 23 * HOUR, ms(day) + 12 * HOUR),
        ]

        def open_online(stack):
            return hyperliquid_pool(stack, path, tape, day, day)

    def verify(pool):
        np.testing.assert_array_equal(pool.OHLCV(symbol, '1h').close, expected)
        np.testing.assert_array_equal(pool.SMA(symbol, '1h', period=2).sma[1:],
                                      (expected[:-1] + expected[1:]) / 2)
        assert_bounds(pool.history_bounds(symbol, '1h', cache_only=True), 'known', day, day + 'T23:00')

    with ExitStack() as stack:
        pool = open_online(stack)
        params = pool.source_data.online_source.exchange_params
        if warm_first:
            verify(pool)
        for key, argument, *values in selectors:
            for value in values:
                params[key] = value
                assert_reserved(pool, symbol, key, argument, calls)
                with ExitStack() as local_stack:
                    local = pool_for(local_stack, path, venue, params, local=True, day=day)
                    assert_reserved(local, symbol, key, argument, calls)
                params.clear()
        if not warm_first:
            assert not stored_days(path) and not calls
        verify(pool)
    before = len(calls)
    with ExitStack() as stack:
        verify(pool_for(stack, path, venue, {}, local=True, day=day))
    assert len(calls) == before == 1
    assert [(row[3], row[5]) for row in stored_days(path)] == [('{}', 1)]


@pytest.mark.parametrize('zone', [0, '0', 8])
@pytest.mark.parametrize('keys', [('timeZone',), ('defaultTimeZone',), ('timeZone', 'defaultTimeZone')])
def test_candle_zone_parameters_rejected(tmp_path, ccxt_wire, zone, keys):
    tape = ccxt_wire['binance']
    tape.put('spot', 'BTCUSDT', '1h', full_day(DAY, 100))
    path = tmp_path / 'zones.sqlite'
    settings = dict.fromkeys(keys, zone)
    with ExitStack() as stack:
        pool = pool_for(stack, path, 'binance', {})
        params = pool.source_data.online_source.exchange_params
        for warm in (False, True):
            if warm:
                assert pool.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
            variants = [pool, pool_for(stack, path, 'binance', settings, local=True)]
            params.update(settings)
            for variant in variants:
                db = variant.source_data.sql_bars_cache.sl3base
                before = len(tape.queries), db.total_changes, list(db.iterdump())
                for read in (lambda: variant.OHLCV(SPOT, '1h'),
                             lambda: variant.SMA(SPOT, '1h', period=2),
                             lambda: variant.history_bounds(SPOT, '1h'),
                             lambda: variant.history_bounds(SPOT, '1h', cache_only=True)):
                    with pytest.raises(lti.LTIExceptionBadParameterValue,
                                       match=rf'exchange_params {keys[0]}.*UTC.*remove {keys[0]}'):
                        read()
                assert (len(tape.queries), db.total_changes, list(db.iterdump())) == before
            params.clear()
    with ExitStack() as stack:
        reopened = pool_for(stack, path, 'binance', settings, local=True)
        with pytest.raises(lti.LTIExceptionBadParameterValue, match=rf'{keys[0]}.*UTC'):
            reopened.history_bounds(SPOT, '1h')


@pytest.mark.parametrize('venue,option_scope', [('bingx', 'client'), ('bingx', 'fetchOHLCV'), ('okx', 'fetchOHLCV')])
@pytest.mark.parametrize('configured_first', [True, False])
def test_spot_utc_grid(tmp_path, venue, option_scope, configured_first):
    day, next_day = DAY, '2024-01-06'
    midnight = ms(day)
    daily = 24 * HOUR
    path = tmp_path / 'daily.sqlite'

    def respond(endpoint, query):
        if venue == 'bingx':
            assert endpoint == '/openApi/spot/v1/market/kline' and query['interval'] == '1d'
            offset = int(query['timeZone'])
            lower, upper = int(query['startTime']), midnight + 3 * daily
        else:
            assert endpoint in ('/api/v5/market/candles', '/api/v5/market/history-candles')
            offset = {'1Dutc': 0, '1D': 8}[query['bar']]
            lower, upper = int(query['before']), int(query['after'])
        rows = []
        for i in range(-1, 3):
            opening = midnight + i * daily - offset * HOUR
            if lower < opening < upper:
                rows.append((opening, 99 + i, 102 + i, 98 + i, 100 + i, 10 + i))
        rows = rows[:int(query['limit'])]
        if venue == 'bingx':
            return {'code': 0, 'msg': '', 'data': [
                dict(zip(('time', 'open', 'high', 'low', 'close', 'volume'), row)) for row in rows]}
        return {'code': '0', 'data': [[*map(str, row), '0', '0', '1'] for row in reversed(rows)]}

    transport, log = recording_transport(respond, 8)

    def verify(pool):
        result = pool.OHLCV(SPOT, '1d')
        np.testing.assert_array_equal(result.time, np.array([day, next_day], dtype='datetime64[ms]'))
        assert result.open.tolist() == [99, 100]
        assert result.high.tolist() == [102, 103]
        assert result.low.tolist() == [98, 99]
        assert result.close.tolist() == [100, 101]
        assert result.volume.tolist() == [10, 11]
        assert pool.SMA(SPOT, '1d', period=2).sma[-1] == 100.5
        assert_bounds(pool.history_bounds(SPOT, '1d'), 'known', day, next_day)
        assert_bounds(pool.history_bounds(SPOT, '1d', cache_only=True), 'known', day, next_day)

    for configured in (configured_first, not configured_first, None):
        with ExitStack() as stack:
            pool = lti.Indicators(f'ccxt.{venue}', day, next_day, quotation_database=str(path),
                                  cache_only=configured is None, request_trys=1)
            stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
            if configured is not None:
                install_market(pool, SPOT, 'BTC-USDT', 'spot', transport)
                exchange = stack.enter_context(closing(pool.source_data.online_source.exchange))
                if configured:
                    settings = exchange.options['fetchOHLCV']
                    if venue == 'okx':
                        settings.update(timezone='HK')
                    else:
                        if option_scope == 'client':
                            del settings['timeZone']
                            settings = exchange.options
                        settings.update(timeZone=8, defaultTimeZone=8)
            start = len(log)
            verify(pool)
            if configured is not None:
                key, value = ('timeZone', '0') if venue == 'bingx' else ('bar', '1Dutc')
                assert log[start:] and all(query[key] == value for _, _, _, query in log[start:])
                if venue == 'okx':
                    assert all('timeZone' not in query and 'timezone' not in query for _, _, _, query in log)
                    if configured:
                        assert exchange.options['fetchOHLCV']['timezone'] == 'HK'
            else:
                assert len(log) == start
    assert [(row[3], row[5]) for row in stored_days(path)] == [('{}', 1), ('{}', 1)]

    with closing(sqlite3.connect(path)) as db:
        assert db.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []
