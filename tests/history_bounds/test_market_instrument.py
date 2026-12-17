"""Public quote, provenance and bounds isolation for the selected CCXT market."""

from contextlib import ExitStack, closing
from copy import copy
import json
import sqlite3

import ccxt
import numpy as np
import pytest
from requests import Response
from requests.adapters import BaseAdapter

import live_trading_indicators as lti

from .assertions import assert_bounds
from .test_bybit_global import quote_rows, seed_start
from .test_persistent_ccxt_identity import ALIAS, SPOT, SWAP, full_day, open_pool
from .wire import ms


FIRST, SECOND = '2024-02-01', '2024-02-02'
SYMBOL = 'PUMP/USDC'
MARKERS = {'@20': 102, '@188': 302}
HOUR = 3_600_000


class HyperliquidTape(BaseAdapter):
    def __init__(self):
        self.requests = []
        self.candles = []
        self.markets = ('@20', '@188')
        self.pair = SYMBOL

    def __deepcopy__(self, memo):
        # The bounds probe clones the CCXT session. Observe both transports.
        return copy(self)

    def send(self, request, **kwargs):
        assert request.method == 'POST' and request.url.endswith('/info')
        body = json.loads(request.body)
        self.requests.append(body)
        action = body['type']
        if action == 'metaAndAssetCtxs':
            payload = [{'universe': []}, []]
        elif action == 'perpDexs':
            payload = [None]
        elif action in ('spotMeta', 'spotMetaAndAssetCtxs'):
            # Relevant rows from the owner-approved CCXT 4.5.97 catalogue.
            # The stock parser maps UPUMP to PUMP.
            tokens = [dict(name=name, weiDecimals=8, szDecimals=5, index=index)
                      for name, index in (('USDC', 0), ('PUMP', 26), ('UPUMP', 299), ('UBTC', 300))]
            token_indices = {'@20': 26, '@188': 299} if self.pair == SYMBOL else {'@20': 300}
            universe = [dict(name=market, tokens=[token_indices[market], 0], index=int(market[1:]))
                        for market in self.markets]
            meta = {'tokens': tokens, 'universe': universe}
            payload = meta if action == 'spotMeta' else [meta, []]
        else:
            assert action == 'candleSnapshot', body
            params = body['req']
            coin, begin, end = params['coin'], params['startTime'], params['endTime']
            assert coin in self.markets and params['interval'] == '1h'
            self.candles.append((coin, begin, end))
            price = str(MARKERS[coin])
            payload = [dict(t=opening, T=opening + HOUR - 1, s=coin, i='1h',
                            o=price, h=price, l=price, c=price, v='0', n=1)
                       for opening in range(ms(FIRST), ms(SECOND) + 24 * HOUR, HOUR)
                       if begin <= opening <= end]
        response = Response()
        response.status_code = 200
        response.headers['Content-Type'] = 'application/json'
        response._content = json.dumps(payload).encode()
        response.url, response.request = request.url, request
        return response

    def close(self):
        pass


def hyperliquid_pool(stack, database, tape, *dates, local=False):
    pool = lti.Indicators('ccxt.hyperliquid', *dates, quotation_database=str(database),
                          cache_only=local, request_trys=1, print_log=False)
    stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
    if not local:
        exchange = stack.enter_context(closing(pool.source_data.online_source.exchange))
        exchange.enableRateLimit = False
        exchange.milliseconds = lambda: ms('2024-02-20T12:15')
        exchange.session.mount('https://', tape)
    return pool


def close_prices(pool, symbol, *dates):
    return pool.OHLCV(symbol, '1h', *dates).close.tolist()


@pytest.mark.parametrize('first,second', [('@20', '@188'), ('@188', '@20')])
@pytest.mark.parametrize('preloaded', [False, True])
def test_same_canonical_symbol_uses_distinct_hyperliquid_markets(tmp_path, utc_clock, first, second, preloaded):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'markets.sqlite', HyperliquidTape()
    with ExitStack() as stack:
        pool = hyperliquid_pool(stack, path, tape)
        exchange = pool.source_data.online_source.exchange
        if preloaded:
            exchange.load_markets()
        assert close_prices(pool, first, FIRST, FIRST) == [MARKERS[first]] * 24
        assert [(exchange.market(symbol)['symbol'], exchange.market(symbol)['id']) for symbol in (first, second)] == [
            (SYMBOL, first), (SYMBOL, second)]
        assert exchange.market(SYMBOL)['id'] == '@188'
        assert close_prices(pool, second, FIRST, FIRST) == [MARKERS[second]] * 24
        assert [coin for coin, _, _ in tape.candles] == [first, second]
        before = list(tape.requests)
        assert close_prices(pool, SYMBOL, FIRST, FIRST) == [302] * 24
        assert tape.requests == before
        # The second day is missing from each key independently.
        assert close_prices(pool, first, FIRST, SECOND) == [MARKERS[first]] * 48
        assert close_prices(pool, second, FIRST, SECOND) == [MARKERS[second]] * 48
        assert [(coin, begin) for coin, begin, _ in tape.candles] == [
            (first, ms(FIRST)), (second, ms(FIRST)), (first, ms(SECOND)), (second, ms(SECOND))]
        sql = pool.source_data.sql_bars_cache.sl3base
        keys = [('@188', 2), ('@20', 2)]
        for table in ('quotes', 'quote_origins'):
            rows = sql.execute(f'SELECT market_id, count(*) FROM {table} JOIN series USING (series_id) '
                               'GROUP BY market_id ORDER BY market_id')
            assert rows.fetchall() == keys
        assert sql.execute('SELECT alias, candidates FROM symbol_aliases ORDER BY alias').fetchall() == [
            ('@188', '[["PUMP/USDC", "@188"]]'), ('@20', '[["PUMP/USDC", "@20"]]'),
            ('PUMP/USDC', '[["PUMP/USDC", "@188"]]')]

    before = list(tape.requests)
    with ExitStack() as stack:
        local = hyperliquid_pool(stack, path, tape, FIRST, SECOND, local=True)
        for symbol in (first, second, SYMBOL):
            assert close_prices(local, symbol) == [MARKERS.get(symbol, 302)] * 48
            assert_bounds(local.history_bounds(symbol, '1h'), 'known', FIRST, SECOND + 'T23:00')
        assert tape.requests == before
        assert local.source_data.sql_bars_cache.sl3base.execute('PRAGMA integrity_check').fetchone() == ('ok',)


@pytest.mark.parametrize('preloaded', [False, True])
def test_hyperliquid_alias_with_slash_requires_the_catalogue(tmp_path, utc_clock, preloaded):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'alternate-name.sqlite', HyperliquidTape()
    tape.pair, tape.markets = 'BTC/USDC', ('@20',)
    with ExitStack() as stack:
        online = hyperliquid_pool(stack, path, tape, FIRST, FIRST)
        if preloaded:
            online.source_data.online_source.exchange.load_markets()
            assert close_prices(online, tape.pair) == [102] * 24
        assert close_prices(online, 'UBTC/USDC') == [102] * 24
        assert [coin for coin, _, _ in tape.candles] == ['@20']
        assert close_prices(online, tape.pair) == [102] * 24
        assert len(quote_rows(online)) == 1
    before = list(tape.requests)
    with ExitStack() as stack:
        local = hyperliquid_pool(stack, path, tape, FIRST, FIRST, local=True)
        assert close_prices(local, tape.pair) == close_prices(local, 'UBTC/USDC') == [102] * 24
    assert tape.requests == before


@pytest.mark.parametrize('symbol,hour', [(SPOT, '11:00'), (SPOT, '12:00'), (ALIAS, '12:00')])
def test_binance_live_empty_window_keeps_original_market(tmp_path, ccxt_wire, utc_clock, symbol, hour):
    utc_clock.value = '2024-02-20T12:15'
    previous, day = '2024-02-19', '2024-02-20'
    tape = ccxt_wire['binance']
    for market, price in (('spot', 102), ('linear', 302)):
        tape.put(market, ALIAS, '1h', full_day(previous, price) + full_day(day, price))
    with ExitStack() as stack:
        path = tmp_path / 'live.sqlite'
        writer = open_pool(stack, path, previous)
        writer.source_data.online_source.exchange.options['defaultType'] = 'swap'
        assert close_prices(writer, symbol, f'{day}T{hour}') == ([302] if hour == '11:00' else [])
        assert tape.queries and {q.market for q in tape.queries} == {'linear'}
        assert {row[1] for row in quote_rows(writer)} == {'M:["BTC/USDT:USDT","BTCUSDT"]'}
        before = list(tape.transport_attempts)
        reader = open_pool(stack, path, previous, previous, cache_only=True)
        assert close_prices(reader, SWAP) == [302] * 24
        with pytest.raises(lti.LTIExceptionCacheMiss):
            reader.OHLCV(SPOT, '1h')
        assert tape.transport_attempts == before


@pytest.mark.parametrize('both', [False, True])
def test_binance_preserves_an_accepted_native_argument(tmp_path, ccxt_wire, utc_clock, monkeypatch, both):
    utc_clock.value = '2024-02-20T12:15'
    tape = ccxt_wire['binance']
    for market, price in (('spot', 102), ('linear', 302)):
        tape.put(market, ALIAS, '1h', full_day(FIRST, price))
    loader = ccxt.binance.fetch_markets

    def catalogue(exchange, *args, **kwargs):
        return [market for market in loader(exchange, *args, **kwargs) if both or market['spot']]

    monkeypatch.setattr(ccxt.binance, 'fetch_markets', catalogue)
    with ExitStack() as stack:
        pool = open_pool(stack, tmp_path / 'native.sqlite', FIRST, FIRST)
        exchange = pool.source_data.online_source.exchange
        exchange.options['defaultType'] = 'swap'
        assert close_prices(pool, ALIAS) == [302 if both else 102] * 24
        assert [q.market for q in tape.queries] == ['linear' if both else 'spot']
        assert exchange.market(ALIAS)['id'] == ALIAS
        if not both:
            with pytest.raises(ccxt.BadSymbol):
                exchange.market(SPOT)
            assert_bounds(pool.history_bounds(ALIAS, '1h'), 'known', FIRST, FIRST + 'T23:00')


def insert_old_day(db, source, symbol, close):
    arrays = list(zip(*full_day(FIRST, close), strict=True))
    blobs = [np.asarray(col, dtype='datetime64[ms]' if i == 0 else 'float64').tobytes()
             for i, col in enumerate(arrays)]
    db.execute('INSERT INTO quotes VALUES (?,?,?,?,?, ?,?,?,?,?,?)',
               (source, symbol.lower(), HOUR, ms(FIRST) // (24 * HOUR), 0, *blobs))


@pytest.mark.parametrize('first,second', [('@20', '@188'), ('@188', '@20')])
def test_legacy_hyperliquid_day_is_only_for_the_canonical_selection(tmp_path, utc_clock, first, second):
    from core.test_sqlite_migrations import fixture_database

    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'old-markets.sqlite', HyperliquidTape()
    fixture_database(path, 3)
    with closing(sqlite3.connect(path)) as db, db:
        insert_old_day(db, 'ccxt.hyperliquid', SYMBOL, 401)

    with ExitStack() as stack:
        pool = hyperliquid_pool(stack, path, tape, FIRST, FIRST)
        exchange = pool.source_data.online_source.exchange
        exchange.load_markets()
        assert exchange.market(SYMBOL)['id'] == '@188'
        prices = {'@20': 102, '@188': 401}
        assert close_prices(pool, first) == [prices[first]] * 24
        assert close_prices(pool, second) == [prices[second]] * 24
        assert close_prices(pool, SYMBOL) == [401] * 24
        assert [coin for coin, _, _ in tape.candles] == ['@20']
        assert_bounds(pool.history_bounds('@188', '1h', cache_only=True), 'unknown')
        assert_bounds(pool.history_bounds('@20', '1h', cache_only=True), 'known', FIRST, FIRST + 'T23:00')

    before = list(tape.requests)
    with ExitStack() as stack:
        local = hyperliquid_pool(stack, path, tape, FIRST, FIRST, local=True)
        assert close_prices(local, '@188') == [401] * 24
        assert close_prices(local, '@20') == [102] * 24
        assert close_prices(local, SYMBOL) == [401] * 24
    assert tape.requests == before


def test_v3_binance_archive_policy_with_no_catalogue(tmp_path, utc_clock, ccxt_wire):
    from core.test_sqlite_migrations import fixture_database

    utc_clock.value = '2024-02-20T12:15'
    path = tmp_path / 'v3.sqlite'
    fixture_database(path, 3)
    with closing(sqlite3.connect(path)) as db, db:
        for spelling, price in ((SPOT, 401), (SWAP, 302), (ALIAS, 900)):
            insert_old_day(db, 'ccxt.binance', spelling, price)
        previous = db.execute('SELECT * FROM quotes ORDER BY 1, 2, 3, 4').fetchall()

    with ExitStack() as stack:
        reader = open_pool(stack, path, FIRST, FIRST, cache_only=True)
        assert close_prices(reader, SPOT) == [401] * 24
        assert close_prices(reader, SWAP) == [302] * 24
        assert_bounds(reader.history_bounds(SPOT, '1h'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            reader.OHLCV(ALIAS, '1h')
        assert quote_rows(reader) == previous
        db = reader.source_data.sql_bars_cache.sl3base
        for table in ('symbol_aliases', 'quote_origins', 'history_start'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone() == (0,)
        assert not ccxt_wire['binance'].transport_attempts

        online = open_pool(stack, path, FIRST, FIRST)
        exchange = online.source_data.online_source.exchange
        exchange.options['defaultType'] = 'swap'
        assert close_prices(online, SPOT) == [302] * 24
        assert not ccxt_wire['binance'].queries
        assert close_prices(reader, SPOT) == [401] * 24
        assert set(quote_rows(online)) == {
            (source, 'M:["BTC/USDT:USDT","BTCUSDT"]' if source == 'ccxt.binance' and symbol == SWAP.lower()
             else symbol, *fields) for source, symbol, *fields in previous
        }


@pytest.mark.parametrize('warm', [False, True])
def test_unconfirmed_spot_spelling_does_not_use_warm_spot_cache(tmp_path, utc_clock, ccxt_wire, warm):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'warm.sqlite', ccxt_wire['binance']
    for market, price in (('spot', 102), ('linear', 302)):
        tape.put(market, ALIAS, '1h', full_day(FIRST, price))
    with ExitStack() as stack:
        writer = open_pool(stack, path, FIRST, FIRST)
        assert close_prices(writer, SPOT) == [102] * 24
        peer = open_pool(stack, path, FIRST, FIRST)
        exchange = peer.source_data.online_source.exchange
        exchange.options['defaultType'] = 'swap'
        exchange.set_markets([market for market in exchange.fetch_markets() if market['spot']])
        assert_bounds(peer.history_bounds(ALIAS, '1h'), 'known', FIRST, FIRST + 'T23:00')

        reader = open_pool(stack, path, FIRST, FIRST)
        exchange = reader.source_data.online_source.exchange
        exchange.options['defaultType'] = 'swap'
        if warm:
            assert close_prices(reader, ALIAS) == [102] * 24
        assert exchange.markets is None
        before = len(tape.queries)
        assert close_prices(reader, SPOT) == [302] * 24
        assert [query.market for query in tape.queries[before:]] == ['linear']


def test_range_bars_and_pivots_reselect_the_original_horizon(tmp_path, utc_clock, ccxt_wire):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'ranges.sqlite', ccxt_wire['binance']
    for market, price in (('spot', 102), ('linear', 302)):
        tape.put(market, ALIAS, '1h', [[ms(FIRST) + offset * HOUR, price - 2, price + 2, price - 4, price, 7]
                                     for offset in range(48)])
    with ExitStack() as stack:
        writer = open_pool(stack, path, FIRST, FIRST)
        exchange = writer.source_data.online_source.exchange
        exchange.set_markets([market for market in exchange.fetch_markets() if market['symbol'] == SWAP])
        assert close_prices(writer, ALIAS) == [302] * 24
        original = quote_rows(writer)

        pool = open_pool(stack, path)
        view = pool.range_bars(ALIAS, 1, '1h', start=FIRST)
        old = view.OHLCV(time_end=FIRST)
        old_pivots = view.PivotPoints(time_end=FIRST, pivot_timeframe='2h')
        assert old.close.min() > 200
        assert np.nanmin(old_pivots.p) > 200
        assert pool.source_data.online_source.exchange.markets is None

        extended = view.OHLCV(time_end=SECOND)
        assert extended.close.max() < 200
        before = list(tape.transport_attempts)
        revisited = view.OHLCV(time_end=FIRST)
        pivots = view.PivotPoints(time_end=FIRST, pivot_timeframe='2h')
        new_view = pool.range_bars(ALIAS, 1, '1h', start=FIRST)
        np.testing.assert_array_equal(revisited.close, extended.close[:len(revisited)])
        np.testing.assert_array_equal(revisited.close, new_view.OHLCV(time_end=FIRST).close)
        np.testing.assert_array_equal(pivots.p, new_view.PivotPoints(time_end=FIRST, pivot_timeframe='2h').p)
        assert np.nanmax(pivots.p) < 200
        assert tape.transport_attempts == before
        assert set(original) <= set(quote_rows(pool))


def test_binance_fixed_empty_slice_can_load_only_the_selected_market(tmp_path, ccxt_wire, utc_clock):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'fixed.sqlite', ccxt_wire['binance']
    tape.put('linear', ALIAS, '1h', full_day(FIRST, 302))
    with ExitStack() as stack:
        writer = open_pool(stack, path, FIRST, FIRST)
        writer.source_data.online_source.exchange.options['defaultType'] = 'swap'
        with pytest.raises(lti.LTIExceptionEmptyBarData):
            writer.OHLCV(SPOT, '1h', SECOND)
        assert [q.market for q in tape.queries] == ['linear']
        assert {row[1] for row in quote_rows(writer)} == {'M:["BTC/USDT:USDT","BTCUSDT"]'}
        before = list(tape.transport_attempts)
        local = open_pool(stack, path, FIRST, FIRST, cache_only=True)
        assert close_prices(local, SWAP) == [302] * 24
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV(SPOT, '1h')
        assert tape.transport_attempts == before


def test_legacy_ccxt_day_does_not_follow_a_changed_canonical_binding(tmp_path, utc_clock):
    from core.test_sqlite_migrations import fixture_database

    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'changed-market.sqlite', HyperliquidTape()
    fixture_database(path, 3)
    with closing(sqlite3.connect(path)) as db, db:
        insert_old_day(db, 'ccxt.hyperliquid', SYMBOL, 401)

    with ExitStack() as stack:
        first = hyperliquid_pool(stack, path, tape, FIRST, FIRST)
        assert close_prices(first, '@188') == [401] * 24
        assert close_prices(first, SYMBOL) == [401] * 24
        assert not tape.candles
        tape.markets = ('@20',)
        changed = hyperliquid_pool(stack, path, tape, FIRST, FIRST)
        changed.source_data.online_source.exchange.load_markets()
        assert close_prices(changed, SYMBOL) == [102] * 24
        assert [coin for coin, _, _ in tape.candles] == ['@20']
        assert changed.source_data.online_source.exchange.market(SYMBOL)['id'] == '@20'

    before = list(tape.requests)
    with ExitStack() as stack:
        local = hyperliquid_pool(stack, path, tape, FIRST, FIRST, local=True)
        assert close_prices(local, SYMBOL) == [102] * 24
        assert close_prices(local, '@188') == [401] * 24
    assert tape.requests == before


def test_history_refresh_revokes_only_the_selected_market_id(tmp_path, utc_clock):
    utc_clock.value = '2024-02-20T12:15'
    path, tape = tmp_path / 'bounds-market.sqlite', HyperliquidTape()
    first_time = ms(SECOND)
    with ExitStack() as stack:
        pool = hyperliquid_pool(stack, path, tape, FIRST, FIRST + 'T00:00')
        db = pool.source_data.sql_bars_cache.sl3base
        for market_id in ('@20', '@188'):
            seed_start(pool, 'ccxt.hyperliquid', SYMBOL, market_id, HOUR, first_time, first_time)
        assert_bounds(pool.history_bounds('@20', '1h', refresh=True), 'known', FIRST, FIRST)
        assert {coin for coin, _, _ in tape.candles} == {'@20'}
        stored = db.execute('SELECT market_id, first_time FROM history_start JOIN series USING (series_id)')
        assert stored.fetchall() == [
            ('@188', first_time)]
        assert not quote_rows(pool)
