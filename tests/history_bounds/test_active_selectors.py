"""Regressions for active CCXT selectors and the Bybit prefix read."""

from contextlib import closing

import ccxt
import numpy as np
import pytest
import requests

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

from adapters.test_pagination_http import install_market

from .assertions import assert_bounds
from .test_budget import make_tape
from .test_bybit_global import FIRST, RIGHT
from .test_probe_page_bounds import recording_transport
from .wire import candle, ms


def assert_conflict(pool, symbol, key, requested, supplied, calls):
    source = pool.source_data.online_source
    db = pool.source_data.sql_bars_cache.sl3base
    before = db.total_changes
    floors = dict(source._history_left._entries)
    with pytest.raises(LTIExceptionBadParameterValue) as failure:
        pool.history_bounds(symbol, '1h')
    message = str(failure.value)
    assert f'{key}={supplied}' in message and f'requested {requested}' in message
    assert not calls
    assert db.total_changes == before and source._history_left._entries == floors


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
        if conflict:
            requested = 'market type spot' if uta else 'timeframe 1h'
            assert_conflict(pool, symbol, 'type', requested, value, calls)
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


@pytest.mark.parametrize('params, conflict, ambiguous', [
    ({}, None, False),
    ({'locale': 'en-US'}, None, False),
    ({'product_id': 'ETH-USD'}, None, False),
    ({'product_id': 'SOL-USD'}, ('product_id', 'symbol ETH/USD', 'SOL-USD'), False),
    ({'symbol': False, 'product_id': 'SOL-USD'}, ('product_id', 'symbol ETH/USD', 'SOL-USD'), False),
    ({'granularity': 'ONE_HOUR'}, None, False),
    ({'granularity': 'THIRTY_MINUTE'}, ('granularity', 'timeframe 1h', 'THIRTY_MINUTE'), False),
    ({'granularity': 'ONE_HOUR'}, None, True),
])
def test_coinbase_active_selectors(tmp_path, params, conflict, ambiguous):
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
    if ambiguous:
        exchange.timeframes = {**exchange.timeframes, '30m': 'ONE_HOUR'}
    with closing(pool.source_data.sql_bars_cache.sl3base), closing(exchange):
        if conflict:
            assert_conflict(pool, symbol, *conflict, calls)
        elif ambiguous:
            assert_bounds(pool.history_bounds(symbol, '1h'), 'unknown')
            assert not calls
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


@pytest.mark.parametrize('witness', ['same-series', 'invalid', 'other-symbol', 'other-timeframe'])
def test_bybit_refutes_floor_before_ordinary_prefix_timeout(ccxt_wire, utc_clock, tmp_path, witness):
    tape = ccxt_wire['bybit']
    old_rows = [candle(FIRST), candle(RIGHT)]
    tape.put('spot', 'BTCUSDT', '1h', old_rows)
    base_symbol = 'BTC/USDT'
    symbol = 'ETH/USDT' if witness == 'other-symbol' else base_symbol
    native_id = 'ETHUSDT' if witness == 'other-symbol' else 'BTCUSDT'
    timeframe = '2h' if witness == 'other-timeframe' else '1h'
    early = '2022-01-01T06:00' if timeframe == '2h' else '2022-01-01T07:00'
    step = 7_200_000 if timeframe == '2h' else 3_600_000
    row = candle(early, -1 if witness == 'invalid' else 0)

    traces = []
    for seeded in (False, True):
        tape.put('spot', 'BTCUSDT', '1h', old_rows)
        pool = lti.Indicators('ccxt.bybit', request_trys=1,
                              quotation_database=str(tmp_path / f'{seeded}.sqlite'))
        source = pool.source_data.online_source
        exchange = source.exchange
        entries = source._history_left._entries
        db = pool.source_data.sql_bars_cache.sl3base
        with closing(db), closing(exchange):
            if seeded:
                assert_bounds(pool.history_bounds(base_symbol, '1h'), 'known', FIRST, RIGHT)
                assert entries
            original = exchange.session.get_adapter('https://api.bybit.com')
            tape.put('spot', native_id, timeframe, [row, *old_rows] if symbol == base_symbol and timeframe == '1h'
                     else [row])
            before = list(db.iterdump()), db.total_changes
            queries = []
            at_prefix = []

            def respond(path, query):
                queries.append(query)
                if len(queries) == 2:
                    assert int(query['end']) == ms(early) - step
                    at_prefix.append(bool(entries))
                    raise requests.ConnectTimeout('ordinary prefix unavailable')
                result = original.respond(path, query)
                assert int(result['result']['list'][0][0]) == ms(early)
                return 200, None, result

            exchange.session.mount('https://', make_tape(respond, lambda event: None))
            try:
                with pytest.raises(ccxt.RequestTimeout) as failure:
                    pool.OHLCV(symbol, timeframe, early, early)
            finally:
                exchange.session.mount('https://', original)
            assert str(failure.value.__cause__) == 'ordinary prefix unavailable'
            if witness != 'invalid':
                assert failure.value.details.observed_first == failure.value.details.observed_last \
                    == np.datetime64(early, 'ms')
            else:
                assert failure.value.details.observed_first is failure.value.details.observed_last is None
            assert (list(db.iterdump()), db.total_changes) == before
            assert len(queries) == 2
            traces.append(queries)
            expect_floor = seeded and witness != 'same-series'
            # Check both immediately before the timeout and after propagation.
            assert at_prefix == [expect_floor] and bool(entries) is expect_floor
            if witness == 'same-series':
                n = len(tape.queries)
                assert_bounds(pool.history_bounds(base_symbol, '1h'), 'known', early, RIGHT)
                recheck = tape.queries[n:]
                assert any(q.start == 0 and q.end == ms(early) - 1 for q in recheck)
                assert recheck[-1].start is None and recheck[-1].end == ms(RIGHT) + 3_599_999
                assert (list(db.iterdump()), db.total_changes) == before
    assert traces[0] == traces[1]
