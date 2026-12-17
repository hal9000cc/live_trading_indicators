"""Public series identity against independent local candle tapes and SQLite files."""

from contextlib import ExitStack

import live_trading_indicators as lti
import numpy as np
import pytest

from history_bounds.conftest import ccxt_wire, utc_clock
from history_bounds.test_persistent_ccxt_identity import ALIAS, SWAP, full_day, open_pool


FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')
STARTS = ('2024-01-01', '2024-01-05')
ENDS = ('2024-01-10', '2024-01-15')
PRICES = {'trade': 100, 'mark': 200, 'index': 300}


@pytest.mark.parametrize('kinds', [('trade', 'mark'), ('mark', 'trade'), ('mark', 'index'), ('index', 'mark')])
def test_overlapping_price_series(tmp_path, ccxt_wire, utc_clock, kinds):
    utc_clock.value = '2024-02-20T12:15'
    tape = ccxt_wire['binance']
    for kind in kinds:
        tape.put('linear', ALIAS, '1h',
                 [row for day in range(1, 16) for row in full_day(f'2024-01-{day:02d}', PRICES[kind])],
                 series=kind)

    def read(path, slot, *, local=False, start=None):
        kind = kinds[slot]
        params = {} if kind == 'trade' else {'price': kind}
        with ExitStack() as stack:
            pool = open_pool(stack, path, start or STARTS[slot], ENDS[slot],
                             cache_only=local, exchange_params=params)
            return pool.OHLCV(SWAP, '1h')

    expected = [read(tmp_path / f'{kind}.db', slot) for slot, kind in enumerate(kinds)]
    path = tmp_path / 'shared.db'
    actual = [read(path, slot) for slot in range(2)]
    assert len(actual[1].close) == 264
    assert np.count_nonzero(actual[0].time >= actual[1].time[0]) == 144
    for slot, kind in enumerate(kinds):
        np.testing.assert_array_equal(actual[slot].close, np.full((slot + 10) * 24, PRICES[kind]))
        for field in FIELDS:
            np.testing.assert_array_equal(getattr(actual[slot], field), getattr(expected[slot], field))

    before = len(tape.transport_attempts)
    for slot, reference in enumerate(expected):
        for start, skip in ((None, 0), (str(np.datetime64(STARTS[slot]) + np.timedelta64(1, 'D')), 24)):
            local = read(path, slot, local=True, start=start)
            for field in FIELDS:
                np.testing.assert_array_equal(getattr(local, field), getattr(reference, field)[skip:])
    assert len(tape.transport_attempts) == before


def test_alias_params_and_bounds_reuse_only_the_effective_series(tmp_path, ccxt_wire, utc_clock, monkeypatch):
    import live_trading_indicators as lti
    from history_bounds.assertions import assert_bounds
    import ccxt

    load_markets = ccxt.binance.fetch_markets
    monkeypatch.setattr(ccxt.binance, 'fetch_markets', lambda exchange, *args, **kwargs: [
        market for market in load_markets(exchange, *args, **kwargs) if market['swap']])
    utc_clock.value = '2024-02-20T12:15'
    day, next_day = '2024-01-05', '2024-01-06'
    tape = ccxt_wire['binance']
    for kind in ('trade', 'mark'):
        tape.put('linear', ALIAS, '1h', full_day(day, PRICES[kind]) + full_day(next_day, PRICES[kind]), kind)
    path = tmp_path / 'alias.db'
    with ExitStack() as stack:
        trade = open_pool(stack, path, day, day, exchange_params={})
        assert trade.OHLCV(ALIAS, '1h').close.tolist() == [100] * 24
        before = len(tape.transport_attempts)
        assert trade.OHLCV(SWAP, '1h').close.tolist() == [100] * 24
        assert len(tape.transport_attempts) == before

        missing = open_pool(stack, path, day, day, cache_only=True,
                            exchange_params={'price': 'mark'})
        with pytest.raises(lti.LTIExceptionCacheMiss):
            missing.OHLCV(ALIAS, '1h')
        assert_bounds(missing.history_bounds(ALIAS, '1h'), 'unknown')
        assert len(tape.transport_attempts) == before

        mark = open_pool(stack, path, day, day, exchange_params={'price': 'mark', 'limit': 5})
        assert mark.SMA(ALIAS, '1h', period=2).sma[-1] == 200
        assert_bounds(mark.history_bounds(ALIAS, '1h', cache_only=True), 'known', day, day + 'T23:00')
        assert all(query.series == 'mark' and query.limit <= 5 for query in tape.queries[1:])

        statements = []
        partial = open_pool(stack, path, day, next_day,
                            exchange_params={'unrelated': 'private-fixture-key', 'price': 'mark'})
        db = partial.source_data.sql_bars_cache.sl3base
        db.set_trace_callback(statements.append)
        calls = len(tape.queries)
        assert partial.OHLCV(ALIAS, '1h').close.tolist() == [200] * 48
        assert len(tape.queries) == calls + 1 and tape.queries[-1].series == 'mark'
        assert 'unrelated=private-fixture-key' in tape.transport_attempts[-1]
        assert sum(q.startswith('SELECT series_id FROM series\n') for q in statements) == 1
        assert db.execute('SELECT symbol, market_id, timeframe, series_params FROM series ORDER BY series_id'
                          ).fetchall() == [(SWAP, ALIAS, 3600000, '{}'), (SWAP, ALIAS, 3600000, '{"price":"mark"}')]
        assert b'private-fixture-key' not in path.read_bytes()
        assert db.execute('PRAGMA foreign_key_check').fetchall() == []

    before = len(tape.transport_attempts)
    with ExitStack() as stack:
        for params, close in (({'price': 'trade'}, 100), ({'price': 'mark'}, 200)):
            reopened = open_pool(stack, path, day, day, cache_only=True, exchange_params=params)
            assert reopened.SMA(ALIAS, '1h', period=2).sma[-1] == close
            assert_bounds(reopened.history_bounds(ALIAS, '1h'), 'known', day, day + 'T23:00')
    assert len(tape.transport_attempts) == before


def test_known_shifted_spot_series_stays_isolated(tmp_path, ccxt_wire, utc_clock):
    from history_bounds.assertions import assert_bounds
    from history_bounds.test_persistent_ccxt_identity import SPOT

    utc_clock.value = '2024-02-20T12:15'
    day = '2024-01-05'
    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(day, 400))
    path = tmp_path / 'zones.db'
    with ExitStack() as stack:
        shifted = open_pool(stack, path, day, day)
        assert shifted.OHLCV(SPOT, '1h').close.tolist() == [400] * 24
        db = shifted.source_data.sql_bars_cache.sl3base
        # A previous build stored the offset, in minutes, in the series key.
        db.execute("""UPDATE series SET series_params = '{"timeZone":60}'""")
        db.commit()
        archived = {name: db.execute(f'SELECT * FROM {name}').fetchall()
                    for name in ('series', 'quotes', 'quote_origins')}

    before = len(tape.queries)
    with ExitStack() as stack:
        local = open_pool(stack, path, day, day, cache_only=True)
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV(SPOT, '1h')
        assert_bounds(local.history_bounds(SPOT, '1h'), 'unknown')
    assert len(tape.queries) == before

    tape.put('spot', ALIAS, '1h', full_day(day, 100))
    with ExitStack() as stack:
        utc = open_pool(stack, path, day, day)
        assert utc.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
        db = utc.source_data.sql_bars_cache.sl3base
        assert db.execute('SELECT series_params FROM series ORDER BY series_id').fetchall() == [
            ('{"timeZone":60}',), ('{}',)]
        shifted_id = archived['series'][0][0]
        for name, rows in archived.items():
            assert db.execute(f'SELECT * FROM {name} WHERE series_id=?', (shifted_id,)).fetchall() == rows
    with ExitStack() as stack:
        local = open_pool(stack, path, day, day, cache_only=True)
        assert local.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
        assert_bounds(local.history_bounds(SPOT, '1h'), 'known', day, day + 'T23:00')
    assert len(tape.queries) == before + 1


@pytest.mark.parametrize('exchange, market, params, expected', [
    ('alpaca', 'spot', {'loc': 'us'}, '{}'),
    ('alpaca', 'spot', {'loc': 'eu'}, '{"loc":"eu"}'),
    ('interactivebrokers', 'stock', {'outsideRth': 'false', 'source': 'Last'}, '{}'),
    ('interactivebrokers', 'stock', {'source': 'Midpoint', 'outsideRth': 'true'},
     '{"outsideRth":true,"source":"Midpoint"}'),
    ('interactivebrokers', 'stock', {'outsideRth': True, 'source': 'Midpoint'},
     '{"outsideRth":true,"source":"Midpoint"}'),
    ('htx', 'swap', {'priceType': 'mark', 'price': 'index'}, '{"price":"mark"}'),
    ('htx', 'spot', {'priceType': 'mark'}, '{}'),
    ('hyperliquid', 'spot', {'loc': 'eu', 'source': 'unknown', 'price': 'index'}, '{}'),
])
def test_applicable_series_properties(exchange, market, params, expected):
    from live_trading_indicators.datasources.ccxt_capabilities import series_params
    from live_trading_indicators.datasources.instrument import Instrument
    from live_trading_indicators.datasources.series import series_columns

    instrument = Instrument('ccxt.' + exchange, 'PAIR', 'native', series_params(exchange, market, params))
    assert series_columns(instrument, 3600000)[-1] == expected


def test_live_grow_and_range_bars_keep_the_selected_price(tmp_path, ccxt_wire, utc_clock):
    from history_bounds.wire import ms

    tape = ccxt_wire['binance']
    day = '2024-01-05'
    for kind in ('trade', 'mark'):
        price = PRICES[kind]
        tape.put('linear', ALIAS, '1h',
                 [[ms(day) + i * 3600000, price + i, price + i + 2, price + i - 2, price + i + 1, 7]
                  for i in range(24)], kind)
    utc_clock.value = day + 'T09:15'
    path = tmp_path / 'live.db'
    with ExitStack() as stack:
        live = open_pool(stack, path, day)
        ranges = live.range_bars(SWAP, 1, '1h')
        assert live.OHLCV(SWAP, '1h').close.max() < 150
        assert ranges.OHLCV().close.max() < 150
        assert live.SMA(SWAP, '1h', period=2).sma[-1] < 150

        live.source_data.online_source.exchange_params['price'] = 'mark'
        assert live.OHLCV(SWAP, '1h').close.min() > 150
        assert ranges.OHLCV().close.min() > 150
        assert live.SMA(SWAP, '1h', period=2).sma[-1] > 150

        utc_clock.value = day + 'T12:15'
        assert live.OHLCV(SWAP, '1h').close[-1] == 212
        assert ranges.OHLCV().close.min() > 150
        live.source_data.online_source.exchange_params.clear()
        assert live.OHLCV(SWAP, '1h').close[-1] == 112
        assert ranges.OHLCV().close.max() < 150


@pytest.mark.parametrize('exchange_name, symbol, market_type, variants', [
    ('alpaca', 'BTC/USD', 'spot', [({}, 100), ({'loc': 'eu'}, 200), ({'loc': 'us'}, 100)]),
    ('interactivebrokers', 'SPY/USD', 'stock', [
        ({}, 100), ({'outsideRth': True}, 200), ({'source': 'Midpoint'}, 300),
        ({'source': 'Last', 'outsideRth': False}, 100),
    ]),
])
def test_provider_and_session_series_reopen(tmp_path, utc_clock, monkeypatch, exchange_name, symbol, market_type,
                                            variants):
    from contextlib import closing
    import ccxt
    import live_trading_indicators as lti

    utc_clock.value = '2024-02-20T12:15'
    day = '2024-01-05'
    client = getattr(ccxt, exchange_name)
    base, quote = symbol.split('/')
    market = {'id': 'native', 'symbol': symbol, 'type': market_type, 'base': base, 'quote': quote,
              'spot': market_type == 'spot', 'stock': market_type == 'stock'}
    monkeypatch.setattr(client, 'fetch_markets', lambda *args, **kwargs: [market])
    if exchange_name == 'interactivebrokers':
        monkeypatch.setattr(client, 'load_markets', ccxt.Exchange.load_markets)
    calls = []

    def candles(self, argument, timeframe, since, limit, params):
        calls.append((argument, params))
        effective = next(prices for selectors, prices in reversed(variants)
                         if all(params.get(k) == v for k, v in selectors.items()))
        return [row for row in full_day(day, effective) if row[0] >= since][:limit]

    monkeypatch.setattr(client, 'fetch_ohlcv', candles)
    path = tmp_path / 'properties.db'
    for local in (False, True):
        for params, close in variants:
            pool = lti.Indicators('ccxt.' + exchange_name, day, day, cache_only=local,
                                  quotation_database=str(path), exchange_params=params)
            with ExitStack() as stack:
                stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
                if not local:
                    stack.enter_context(closing(pool.source_data.online_source.exchange))
                assert pool.OHLCV(symbol, '1h').close.tolist() == [close] * 24
    assert len(calls) == len(variants) - 1


def test_native_right_window_rejected_without_storing_a_day(tmp_path, ccxt_wire, utc_clock):
    from history_bounds.wire import ms

    utc_clock.value = '2024-02-20T12:15'
    day = '2024-01-05'
    tape = ccxt_wire['binance']
    tape.put('linear', ALIAS, '1h', full_day(day, 100))
    path = tmp_path / 'window.db'
    with ExitStack() as stack:
        clipped = open_pool(stack, path, day, day, exchange_params={'until': ms(day + 'T12:00')})
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='until.*LTI time_end'):
            clipped.OHLCV(SWAP, '1h', time_end=day + 'T12:00')
        assert not tape.queries
        assert not clipped.source_data.sql_bars_cache.sl3base.execute('SELECT day FROM quotes').fetchall()

        full = open_pool(stack, path, day, day)
        assert full.OHLCV(SWAP, '1h').close.tolist() == [100] * 24
        assert tape.queries[-1].end > ms(day + 'T12:00')


def test_catalogue_confirmation_replans_same_instrument_with_legacy_day(tmp_path, ccxt_wire, utc_clock):
    from contextlib import closing
    import sqlite3
    from core.test_sqlite_migrations import supported_database
    from history_bounds.assertions import assert_bounds
    from history_bounds.test_market_instrument import FIRST, insert_old_day
    from history_bounds.test_persistent_ccxt_identity import SPOT

    utc_clock.value = '2024-02-20T12:15'
    path = tmp_path / 'old-bound.db'
    supported_database(path, 4)
    with closing(sqlite3.connect(path)) as db, db:
        insert_old_day(db, 'ccxt.binance', SPOT, 401)
        db.execute("INSERT INTO quote_origins SELECT source, symbol, timeframe, day FROM quotes "
                   "WHERE source = 'ccxt.binance' AND symbol = 'btc/usdt'")
        db.execute("""INSERT INTO symbol_aliases VALUES ('ccxt.binance', '', ?, ?, NULL)""",
                   (ALIAS, '[["BTC/USDT","BTCUSDT"]]'))
    with ExitStack() as stack:
        pool = open_pool(stack, path, FIRST, FIRST)
        assert pool.OHLCV(ALIAS, '1h').close.tolist() == [401] * 24
        assert ccxt_wire['binance'].metadata_queries == ['binance']
        assert not ccxt_wire['binance'].queries
        db = pool.source_data.sql_bars_cache.sl3base
        assert db.execute('SELECT symbol, market_id, migrated FROM quotes JOIN series USING (series_id)'
                          ).fetchall() == [(SPOT, ALIAS, 2)]
        assert db.execute('SELECT count(*) FROM quote_origins').fetchone() == (1,)
        assert_bounds(pool.history_bounds(ALIAS, '1h', cache_only=True), 'unknown')


def test_native_symbol_rejected_before_fetching_another_market(tmp_path, ccxt_wire, utc_clock):
    from history_bounds.test_persistent_ccxt_identity import SPOT

    utc_clock.value = '2024-02-20T12:15'
    day = '2024-01-05'
    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(day, 100))
    tape.put('spot', 'ETHUSDT', '1h', full_day(day, 400))
    path = tmp_path / 'override.db'
    with ExitStack() as stack:
        overridden = open_pool(stack, path, day, day, exchange_params={'symbol': 'ETHUSDT'})
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='symbol.*LTI symbol'):
            overridden.OHLCV(SPOT, '1h')
        assert not tape.queries
        ordinary = open_pool(stack, path, day, day)
        assert ordinary.OHLCV(SPOT, '1h').close.tolist() == [100] * 24
        assert tape.queries[-1].symbol == ALIAS
        repeated = open_pool(stack, path, day, day, exchange_params={'symbol': 'ETHUSDT'})
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='symbol.*LTI symbol'):
            repeated.OHLCV(SPOT, '1h')
        assert len(tape.queries) == 1
