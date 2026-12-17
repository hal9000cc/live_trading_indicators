"""Persistent CCXT identity, with local catalogues and disposable legacy archives."""

from contextlib import ExitStack, closing
import sqlite3

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from .test_bybit_global import quote_rows, stored_starts
from .wire import candle, ms


SPOT, SWAP, ALIAS = 'BTC/USDT', 'BTC/USDT:USDT', 'BTCUSDT'
START, END = '2024-02-01', '2024-02-02'


def open_pool(stack, database, *dates, **params):
    pool = lti.Indicators('ccxt.binance', *dates, quotation_database=str(database),
                          request_trys=1, **params)
    stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
    if pool.source_data.online_source is not None:
        stack.enter_context(closing(pool.source_data.online_source.exchange))
    return pool


def full_day(day, close):
    return [candle(str(np.datetime64(day, 'h') + np.timedelta64(hour, 'h')), 0)
            if close == 102 else [ms(day) + hour * 3_600_000, close, close, close, close, 0]
            for hour in range(24)]


@pytest.mark.parametrize('first_market', [SPOT, SWAP])
def test_alias_updates_without_mixing_legacy_market_rows(tmp_path, ccxt_wire, first_market, monkeypatch):
    from core.test_sqlite_migrations import fixture_database

    db = tmp_path / 'legacy.sqlite'
    fixture_database(db, 3)
    day = int(np.datetime64(START, 'D').astype(int))
    with closing(sqlite3.connect(db)) as raw, raw:
        for symbol, close in ((ALIAS, 900), (SPOT, 102), (SWAP, 202)):
            columns = list(zip(*full_day(START, close)))
            data = [np.array(columns[0], dtype='datetime64[ms]').tobytes(),
                    *(np.array(field, dtype='float64').tobytes() for field in columns[1:])]
            raw.execute('INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        ('ccxt.binance', symbol.lower(), 3_600_000, day, 0, *data))
        original = raw.execute('SELECT * FROM quotes ORDER BY source, symbol, timeframe, day').fetchall()

    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(END, 104))
    tape.put('linear', ALIAS, '1h', full_day(END, 204))
    prices = {SPOT: (102, 104), SWAP: (202, 204)}
    other = SWAP if first_market == SPOT else SPOT
    catalogues = []
    loader = ccxt.binance.fetch_markets

    def catalogue(exchange, *args, **kwargs):
        catalogues.append(exchange)
        return [market for market in loader(exchange, *args, **kwargs) if market['symbol'] == first_market]

    monkeypatch.setattr(ccxt.binance, 'fetch_markets', catalogue)
    with ExitStack() as stack:
        cold = open_pool(stack, db, START, START, cache_only=True)
        assert quote_rows(cold) == original
        assert_bounds(cold.history_bounds(ALIAS, '1h'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            cold.OHLCV(ALIAS, '1h')
        assert not tape.transport_attempts

        reader = open_pool(stack, db, START, END)
        exchange = reader.source_data.online_source.exchange
        assert not exchange.markets
        assert reader.OHLCV(ALIAS, '1h').close.tolist() == [prices[first_market][0]] * 24 + [prices[first_market][1]] * 24
        assert len(catalogues) == 1
        assert len(tape.queries) == 1
        assert tape.queries[-1].start == ms(END)
        database = reader.source_data.sql_bars_cache.sl3base
        assert database.execute('SELECT alias FROM symbol_aliases ORDER BY alias').fetchall() == [
            (first_market,), (ALIAS,)]
        assert reader.source_data.sql_bars_cache.read_symbol_alias('ccxt.binance', '', ALIAS) == (
            (first_market, ALIAS),)
        assert reader.source_data.sql_bars_cache.read_symbol_alias('ccxt.binance', '', first_market) == (
            (first_market, ALIAS),)

        local = open_pool(stack, db, START, START, cache_only=True)
        assert local.OHLCV(ALIAS, '1h').close.tolist() == [prices[first_market][0]] * 24
        assert local.OHLCV(other, '1h').close.tolist() == [prices[other][0]] * 24
        assert len(tape.queries) == 1

        exchange.set_markets([market for market in loader(exchange) if market['symbol'] == other])
        assert reader.OHLCV(ALIAS, '1h').close.tolist() == [prices[other][0]] * 24 + [prices[other][1]] * 24
        assert len(tape.queries) == 2 and tape.queries[-1].start == ms(END)
        rows = quote_rows(reader)
        for source, symbol, tf, day, *values in original:
            keys = {symbol}
            if symbol in (SPOT.lower(), SWAP.lower()):
                keys.add(f'M:["{symbol.upper()}","{ALIAS}"]')
            assert any(row[:1] == (source,) and row[1] in keys and row[2:] == (tf, day, *values)
                       for row in rows)
        reopened = open_pool(stack, db, START, END, cache_only=True)
        assert reopened.OHLCV(ALIAS, '1h').close.tolist() == [prices[other][0]] * 24 + [prices[other][1]] * 24
        assert len(tape.queries) == 2


def test_catalogue_ambiguity_survives_reopen(tmp_path, ccxt_wire, monkeypatch):
    tape = ccxt_wire['binance']
    path = tmp_path / 'alias.sqlite'
    warnings = []
    monkeypatch.setattr('live_trading_indicators.datasources.history_start.logging.warning', warnings.append)
    with ExitStack() as stack:
        online = open_pool(stack, path, START, START)
        adapter = online.source_data.online_source
        exchange = adapter.exchange
        _, _, swap = exchange.fetch_markets()
        online.source_data.sql_bars_cache.save_symbol_alias('ccxt.binance', '', ALIAS, ((SPOT, ALIAS),))
        other = dict(swap, symbol='BTC/USDT:BTC')
        exchange.set_markets([swap, other])
        before = list(tape.transport_attempts)
        assert_bounds(online.history_bounds('UNKNOWN', '1h', cache_only=True), 'unknown')
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='BTC/USDT:BTC, BTC/USDT:USDT'):
            online.OHLCV(ALIAS, '1h')
        local = open_pool(stack, path, START, START, cache_only=True)
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='Use a canonical symbol'):
            local.OHLCV(ALIAS, '1h')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV('UNKNOWN', '1h')
        assert_bounds(local.history_bounds(ALIAS, '1h'), 'unknown')
        assert len(warnings) == 1 and 'BTC/USDT:BTC, BTC/USDT:USDT' in warnings[0]
        assert tape.transport_attempts == before
        assert not quote_rows(online)


@pytest.mark.parametrize('zone,fail_at', [(zone, fault) for zone in (None, '0') for fault in (None, 1, 2)]
                         + [('1', None), ('1', 1)])
def test_binance_utc_reconciles_source_evidence_on_refresh(tmp_path, ccxt_wire, utc_clock, zone, fail_at):
    tape = ccxt_wire['binance']
    db = tmp_path / 'floor.sqlite'
    early, late = '2024-02-01T00:00', '2024-02-03T00:00'
    tape.put('spot', ALIAS, '1h', [candle(late)])
    params = {} if zone is None else {'timeZone': zone}
    with ExitStack() as stack:
        writer = open_pool(stack, db)
        assert_bounds(writer.history_bounds(SPOT, '1h'), 'known', late, late)
        reader = open_pool(stack, db, early, early, exchange_params=params)
        tape.put('spot', ALIAS, '1h', [candle(early, 0)])
        previous = len(tape.queries)
        unavailable = ccxt.RequestTimeout('right edge offline')

        def respond(query, bars):
            if len(tape.queries) - previous == fail_at:
                raise unavailable

        tape.response_override = respond
        try:
            if fail_at is None:
                assert_bounds(reader.history_bounds(SPOT, '1h', refresh=True), 'known', early, early)
            else:
                with pytest.raises(ccxt.RequestTimeout) as failure:
                    reader.history_bounds(SPOT, '1h', refresh=True)
                assert failure.value is unavailable
        finally:
            tape.response_override = None
        keep = fail_at == 1 or zone == '1'
        assert stored_starts(reader) == ([(ms(late),)] if keep else [])
        assert not quote_rows(reader)
        reopened = open_pool(stack, db, cache_only=True)
        assert_bounds(reopened.history_bounds(SPOT, '1h'), *('partial', late) if keep else ('unknown',))
        if not keep:
            assert reader.OHLCV(SPOT, '1h').volume.tolist() == [0]
