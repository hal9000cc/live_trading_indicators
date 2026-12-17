"""The first candle read and all its local data must select the same CCXT market."""

from contextlib import ExitStack

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.instrument import Instrument

from .assertions import assert_bounds
from .test_bybit_global import quote_rows
from .test_persistent_ccxt_identity import ALIAS, END, SPOT, START, SWAP, full_day, open_pool
from .wire import ms


@pytest.mark.parametrize('previous,current', [
    (SPOT, (SWAP,)), (SWAP, (SPOT,)), (SWAP, (SPOT, SWAP)), (SPOT, (SPOT, SWAP)),
    (SWAP, (SWAP, 'BTC/USDT:BTC')), (SPOT, ('ETH/USDT',)),
])
@pytest.mark.parametrize('new_cache', ['partial', 'full'])
def test_first_miss_rechecks_alias(tmp_path, ccxt_wire, utc_clock, monkeypatch, previous, current, new_cache):
    db = tmp_path / 'series.sqlite'
    tape = ccxt_wire['binance']
    close = {SPOT: 102, SWAP: 302}
    for market, symbol in (('spot', SPOT), ('linear', SWAP)):
        tape.put(market, ALIAS, '1h', full_day(START, close[symbol]) + full_day(END, close[symbol]))
    loader = ccxt.binance.fetch_markets
    available = [previous]

    def catalogue(exchange, *args, **kwargs):
        listed = loader(exchange, *args, **kwargs)
        markets = {market['symbol']: market for market in listed}
        markets['BTC/USDT:BTC'] = dict(markets[SWAP], symbol='BTC/USDT:BTC')
        return [markets[symbol] for symbol in available]

    monkeypatch.setattr(ccxt.binance, 'fetch_markets', catalogue)
    with ExitStack() as stack:
        warm = open_pool(stack, db, START, START)
        assert warm.OHLCV(ALIAS, '1h').close.tolist() == [close[previous]] * 24
        before = list(tape.transport_attempts)
        cached = open_pool(stack, db, START, START)
        assert cached.OHLCV(ALIAS, '1h').close.tolist() == [close[previous]] * 24
        assert tape.transport_attempts == before
        expected = current[0]
        if expected in close and expected != previous:
            available = [expected]
            seeded = open_pool(stack, db, START, END if new_cache == 'full' else START)
            seeded.OHLCV(expected, '1h')
        else:
            new_cache = 'partial'
        original = quote_rows(warm)
        available = current
        reader = open_pool(stack, db, START, END)
        exchange = reader.source_data.online_source.exchange
        assert not exchange.markets
        n = len(tape.queries)
        if 'BTC/USDT:BTC' in current:
            with pytest.raises(lti.LTIExceptionBadParameterValue, match='BTC/USDT:BTC, BTC/USDT:USDT'):
                reader.OHLCV(ALIAS, '1h')
        elif expected not in close:
            with pytest.raises(ccxt.BadSymbol):
                reader.OHLCV(ALIAS, '1h')
        else:
            assert reader.OHLCV(ALIAS, '1h').close.tolist() == [close[expected]] * 48
        reopened = open_pool(stack, db, START, END, cache_only=True)
        queries = tape.queries[n:]
        if 'BTC/USDT:BTC' in current:
            assert not queries
            with pytest.raises(lti.LTIExceptionBadParameterValue, match='Use a canonical symbol'):
                reopened.OHLCV(ALIAS, '1h')
        elif expected not in close:
            assert not queries
            with pytest.raises(lti.LTIExceptionCacheMiss):
                reopened.OHLCV(ALIAS, '1h')
        else:
            assert [(q.market, q.start) for q in queries] == (
                [] if new_cache == 'full' else [('spot' if expected == SPOT else 'linear', ms(END))])
            assert reopened.OHLCV(ALIAS, '1h').close.tolist() == [close[expected]] * 48
        assert set(original) <= set(quote_rows(reader))


@pytest.mark.parametrize('loaded', [True, False])
def test_binance_default_swap_uses_contract_key(tmp_path, ccxt_wire, utc_clock, loaded):
    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(START, 102))
    tape.put('linear', ALIAS, '1h', full_day(START, 302))
    db = tmp_path / 'series.sqlite'
    with ExitStack() as stack:
        reader = open_pool(stack, db, START, START)
        exchange = reader.source_data.online_source.exchange
        exchange.options['defaultType'] = 'swap'
        if loaded:
            exchange.load_markets()
        assert reader.OHLCV(SPOT, '1h').close.tolist() == [302] * 24
        assert [q.market for q in tape.queries] == ['linear']
        assert all(key[1] == Instrument('ccxt.binance', SWAP, ALIAS) for key in reader.cache)
        assert {row[1] for row in quote_rows(reader)} == {'M:["BTC/USDT:USDT","BTCUSDT"]'}
        conn = reader.source_data.sql_bars_cache.sl3base
        assert conn.execute('SELECT DISTINCT symbol FROM quote_origins JOIN series USING (series_id)').fetchall() == [
            ('BTC/USDT:USDT',)]
        local = open_pool(stack, db, START, START, cache_only=True)
        before = list(tape.transport_attempts)
        assert_bounds(local.history_bounds(SPOT, '1h'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV(SPOT, '1h')
        assert local.OHLCV(SWAP, '1h').close.tolist() == [302] * 24
        assert tape.transport_attempts == before
        spot = open_pool(stack, db, START, START)
        assert spot.OHLCV(SPOT, '1h').close.tolist() == [102] * 24


def test_alias_preflight_and_local_window(tmp_path, ccxt_wire, utc_clock):
    tape = ccxt_wire['binance']
    with ExitStack() as stack:
        reader = open_pool(stack, tmp_path / 'series.sqlite')
        with pytest.raises(lti.LTIExceptionBadTimeParameter) as error:
            reader.OHLCV(ALIAS, '1h', 20010101, 20011231)
        assert error.value.details.reason == 'before_source_limit'
        assert not tape.transport_attempts

        reader = open_pool(stack, tmp_path / 'indicator.sqlite')
        for indicator in (reader.SMA, reader.EMA):
            with pytest.raises(lti.LTIExceptionBadParameterValue):
                indicator(ALIAS, '1h', 20240201, 20240201, period=0)
            assert not tape.transport_attempts

        local = open_pool(stack, tmp_path / 'local.sqlite', START, START, cache_only=True)
        with pytest.raises(lti.LTIExceptionCacheMiss) as error:
            local.OHLCV(ALIAS, '1h')
        details = error.value.details
        assert details.reason == 'cache_miss'
        assert details.requested_start == np.datetime64(START, 'ms')
        assert details.requested_end == np.datetime64(START + 'T23:59:59.999', 'ms')
        assert not tape.transport_attempts


@pytest.mark.parametrize('day,end,timeframe', [
    ('2001-01-01', '2001-12-31', '1h'),
    (START, START, '10m'),
])
@pytest.mark.parametrize('warm', [False, True], ids=['cold', 'public-warm'])
@pytest.mark.parametrize('spot_only_swap', [False, True], ids=['missing', 'spot-only-swap'])
def test_ohlcv_validation_precedes_unknown_market(tmp_path, ccxt_wire, utc_clock, monkeypatch,
                                                  day, end, timeframe, warm, spot_only_swap):
    utc_clock.value = '2024-02-20T12:15'
    monkeypatch.setattr(ccxt.Exchange, 'milliseconds', staticmethod(lambda: ms(utc_clock.value)))
    tape = ccxt_wire['binance']
    tape.put('spot', ALIAS, '1h', full_day(START, 102))
    if spot_only_swap:
        fetch_markets = ccxt.binance.fetch_markets

        def spot_catalogue(exchange, *args, **kwargs):
            return [market for market in fetch_markets(exchange, *args, **kwargs) if market['spot']]

        monkeypatch.setattr(ccxt.binance, 'fetch_markets', spot_catalogue)

    with ExitStack() as stack:
        pool = open_pool(stack, tmp_path / 'series.sqlite', print_log=False)
        exchange = pool.source_data.online_source.exchange
        if spot_only_swap:
            exchange.options['defaultType'] = 'swap'
        if warm:
            assert pool.OHLCV(ALIAS, '1h', START, START).close.tolist() == [102] * 24
            assert [query.market for query in tape.queries] == ['spot']
        assert bool(exchange.markets) == warm

        symbol = SPOT if spot_only_swap else 'MISSING/USDT'
        before = list(tape.transport_attempts), list(tape.queries)
        for _ in range(2):
            if timeframe == '1h':
                with pytest.raises(lti.LTIExceptionBadTimeParameter) as error:
                    pool.OHLCV(symbol, timeframe, day, end)
                assert error.type is lti.LTIExceptionBadTimeParameter
                assert error.value.details == lti.OHLCVErrorDetails(
                    'before_source_limit', 'left', np.datetime64(day, 'ms'),
                    np.datetime64(end + 'T23:59:59.999', 'ms'), 'source_limit',
                    np.datetime64('2010-01-01', 'ms'), None, None, None)
            else:
                with pytest.raises(lti.LTIExceptionBadParameterValue) as error:
                    pool.OHLCV(symbol, timeframe, day, end)
                assert error.type is lti.LTIExceptionBadParameterValue
                assert getattr(error.value, 'details', None) is None
            assert (tape.transport_attempts, tape.queries) == before


@pytest.mark.parametrize('mode', ['nested', 'aggregate', 'grow', 'live'])
def test_alias_replans_the_first_missing_source_period(tmp_path, ccxt_wire, utc_clock, monkeypatch, mode):
    db = tmp_path / 'grow.sqlite'
    tape = ccxt_wire['binance']
    loader = ccxt.binance.fetch_markets
    exclusively_swap = True

    def catalogue(exchange, *args, **kwargs):
        listed = loader(exchange, *args, **kwargs)
        return [market for market in listed if not exclusively_swap or market['symbol'] == SWAP]

    monkeypatch.setattr(ccxt.binance, 'fetch_markets', catalogue)
    timeframe = '1d' if mode == 'aggregate' else '1h'
    dates = ['2024-01-29', '2024-01-30', '2024-01-31', START, END, '2024-02-03', '2024-02-04']
    start, stop = (dates[0], dates[-1]) if mode == 'aggregate' else (START, END)
    for market, price in (('spot', 102), ('linear', 302)):
        rows = ([[ms(day), price, price, price, price, 0] for day in dates] if mode == 'aggregate'
                else full_day(START, price) + full_day(END, price))
        tape.put(market, ALIAS, timeframe, rows)
    with ExitStack() as stack:
        seed = open_pool(stack, db, start, start)
        seed.OHLCV(ALIAS, timeframe)
        exclusively_swap = False
        seed_spot = open_pool(stack, db, start, start)
        seed_spot.OHLCV(SPOT, timeframe)
        if mode == 'live':
            utc_clock.value = END + 'T02:15'
        pool_dates = {'grow': (), 'live': (start,)}.get(mode, (start, stop))
        reader = open_pool(stack, db, *pool_dates)
        exchange = reader.source_data.online_source.exchange
        assert exchange.markets is None
        if mode == 'grow':
            assert reader.OHLCV(ALIAS, timeframe, start, start).close.tolist() == [302] * 24
            assert exchange.markets is None
        n = len(tape.queries)
        if mode == 'nested':
            out = reader.SMA(ALIAS, timeframe, period=2)
            expected = reader.SMA(SPOT, timeframe, period=2)
            assert out == expected
        elif mode == 'aggregate':
            out = reader.OHLCV(ALIAS, '1w')
            assert out.close.tolist() == [102]
        elif mode == 'grow':
            out = reader.OHLCV(ALIAS, timeframe, start, stop)
            assert out.close.tolist() == [102] * 48
        else:
            out = reader.OHLCV(ALIAS, timeframe)
            assert out.close.tolist() == [102] * 26
            assert {instrument for (instrument, _), (days, _) in reader._live_days.items() if days} == {
                Instrument('ccxt.binance', SPOT, ALIAS)}
        assert tape.queries[n:] and {q.market for q in tape.queries[n:]} == {'spot'}
        assert {q.timeframe for q in tape.queries[n:]} == {timeframe}
        assert Instrument('ccxt.binance', SPOT, ALIAS) in {key[1] for key in reader.cache} or mode == 'live'


def test_alias_prestart_and_utc_proof_stay_in_the_selected_market(tmp_path, ccxt_wire, utc_clock):
    tape = ccxt_wire['binance']
    db = tmp_path / 'boundary.sqlite'
    bound = '2024-02-02T00:00'
    tape.put('spot', ALIAS, '1h', full_day(END, 102))
    tape.put('linear', ALIAS, '1h', full_day(START, 302))
    with ExitStack() as stack:
        spot = open_pool(stack, db)
        assert_bounds(spot.history_bounds(ALIAS, '1h'), 'known', bound, END + 'T23:00')
        before = list(tape.transport_attempts)
        with pytest.raises(lti.LTIExceptionEmptyBarData) as error:
            spot.OHLCV(ALIAS, '1h', START, START)
        assert error.value.details.reason == 'no_data'
        assert error.value.details.known_start == np.datetime64(bound, 'ms')
        assert tape.transport_attempts == before

        reader = open_pool(stack, db, START + 'T00:00', START + 'T00:00')
        exchange = reader.source_data.online_source.exchange
        assert exchange.markets is None
        with pytest.raises(lti.LTIExceptionEmptyBarData) as error:
            reader.OHLCV(ALIAS, '1h')
        assert error.value.details.reason == 'no_data'
        assert tape.transport_attempts == before
        assert not quote_rows(reader)

        exchange.options['defaultType'] = 'swap'
        assert_bounds(reader.history_bounds(SPOT, '1h', refresh=True),
                      'known', START + 'T00:00', START + 'T00:00')
        assert tape.queries[-1].market == 'linear'
        assert reader.OHLCV(SPOT, '1h').close.tolist() == [302]
        local = open_pool(stack, db, cache_only=True)
        assert_bounds(local.history_bounds(SPOT, '1h'), 'partial', bound)
        assert_bounds(local.history_bounds(SWAP, '1h'), 'unknown')
        conn = local.source_data.sql_bars_cache.sl3base
        stored = conn.execute('SELECT symbol, first_time FROM history_start JOIN series USING (series_id)')
        assert stored.fetchall() == [
            ('BTC/USDT', ms(bound))]
