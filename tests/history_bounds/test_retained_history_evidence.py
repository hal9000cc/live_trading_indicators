"""Reconcile history proofs with candles retained by the public quote paths."""

from urllib.error import URLError

import ccxt
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from adapters.test_pagination_http import install_market

from .test_budget import make_tape
from .test_reconciled_observations import FIRST, LATE, NOW, SYMBOL, pool, put, rows
from .wire import candle, ms


def bitstamp_reply(pair, row):
    timestamp, *ohlcv = row
    values = dict(zip(('open', 'high', 'low', 'close', 'volume'), map(str, ohlcv), strict=True))
    return {'data': {'pair': pair, 'ohlc': [{'timestamp': str(timestamp // 1000), **values}]}}


def option_candle(interval, row):
    opening, o, h, low, c, volume = row
    return dict(openTime=opening, closeTime=opening + 3_600_000, open=str(o), high=str(h), low=str(low),
                close=str(c), volume=str(volume), interval=interval, tradeCount=1, takerVolume='0',
                takerAmount='0', amount='0')


EARLY = '2024-02-19T01:00'
LATER = '2024-02-20T03:00'
TAIL = '2024-02-20T11:00'


@pytest.mark.parametrize('mode', ['fixed', 'flex'])
@pytest.mark.parametrize('operation', ['cached-ohlcv', 'local-bounds', 'online-bounds', 'refresh'])
def test_retained_fixed_and_flex_candles_reject_late_start(binance_wire, utc_clock, mode, operation):
    utc_clock.value = NOW
    tape = binance_wire
    dates = (EARLY, EARLY)
    args, call = (dates, ()) if mode == 'fixed' else ((), dates)
    put(tape, EARLY, LATER, TAIL, tf='1h')
    with pool(*args, restore_empty_bars=False) as instance:
        assert instance.OHLCV(SYMBOL, '1h', *call).close[0] == 102
        assert rows(instance, 'SELECT count(*) FROM quotes') == [(0,)]
        put(tape, LATER, TAIL, tf='1h')
        with pool() as peer:
            assert_bounds(peer.history_bounds(SYMBOL, '1h', refresh=True), 'known', LATER, TAIL)
            assert_bounds(peer.history_bounds(SYMBOL, '1h', cache_only=True), 'partial', LATER)
        before = len(tape.transport_attempts)
        if operation == 'cached-ohlcv':
            repeated = instance.OHLCV(SYMBOL, '1h', *call)
            assert (repeated.close[0], repeated.volume[0]) == (102, 7)
        elif operation == 'local-bounds':
            result = instance.history_bounds(SYMBOL, '1h', cache_only=True)
            assert_bounds(result, *('known', EARLY, EARLY) if mode == 'fixed' else ('unknown',))
        else:
            assert_bounds(instance.history_bounds(SYMBOL, '1h', refresh=operation == 'refresh'), 'unknown')
        if operation in ('cached-ohlcv', 'local-bounds'):
            assert len(tape.transport_attempts) == before
        assert not rows(instance, 'SELECT * FROM history_start')

    with pool(cache_only=True) as reopened:
        assert_bounds(reopened.history_bounds(SYMBOL, '1h'), 'unknown')


def test_same_pool_refresh_and_reset(binance_wire, utc_clock):
    utc_clock.value = NOW
    tape = binance_wire
    put(tape, EARLY, LATER, TAIL, tf='1h')
    with pool(restore_empty_bars=False) as instance:
        assert instance.OHLCV(SYMBOL, '1h', EARLY, EARLY).close[0] == 102
        put(tape, LATER, TAIL, tf='1h')
        assert_bounds(instance.history_bounds(SYMBOL, '1h', refresh=True), 'unknown')
        before = len(tape.transport_attempts)
        out = instance.OHLCV(SYMBOL, '1h', EARLY, EARLY)
        assert (out.close[0], out.volume[0]) == (102, 7)
        assert len(tape.transport_attempts) == before

        put(tape, LATER, TAIL, tf='1h', symbol='ETHUSDT')
        assert_bounds(instance.history_bounds('ethusdt', '1h', refresh=True), 'known', LATER, TAIL)
        put(tape, LATE)
        assert_bounds(instance.history_bounds(SYMBOL, '1d', refresh=True), 'known', LATE, LATE)
        instance.reset('1h')
        assert_bounds(instance.history_bounds(SYMBOL, '1h', refresh=True), 'known', LATER, TAIL)
        assert len(rows(instance, 'SELECT * FROM history_start')) == 3


@pytest.mark.parametrize('case', ['pair', 'interval', 'duplicate', 'missing-markers', 'bitget'])
@pytest.mark.parametrize('bad', [False, True])
def test_ccxt_quote_evidence_precedes_normalization(monkeypatch, utc_clock, case, bad):
    utc_clock.value = NOW
    start = FIRST + 'T00:00'
    row = candle(start, 0)
    options = case == 'interval'
    if case in ('pair', 'missing-markers'):
        venue, symbol, market_id, path = 'bitstamp', 'ETH/USD', 'ethusd', '/api/v2/ohlc/ethusd/'
    elif options:
        venue, symbol, market_id, path = (
            'binance', 'ETH/USDT:USDT-261225-3000-C', 'ETH-261225-3000-C', '/eapi/v1/klines')
    elif case == 'bitget':
        venue, symbol, market_id, path = 'bitget', 'ETH/USDT', 'ETHUSDT', '/api/v2/spot/market/history-candles'
    else:
        venue, symbol, market_id, path = 'binance', 'ETH/USDT', 'ETHUSDT', '/api/v3/klines'
    events = []

    def respond(actual_path, params):
        assert len(events) < 30 and actual_path == path
        if venue == 'bitstamp':
            assert params['step'] == '3600'
            reply = bitstamp_reply('SOL/USD' if bad and case == 'pair' else 'ETH/USD', row)
            if bad and case == 'missing-markers':
                reply['data'].pop('pair')
            if int(params['start']) * 1000 > ms(start):
                reply['data']['ohlc'] = []
            return reply
        if case == 'bitget':
            assert params['granularity'] == '1h'
            candles = [] if int(params['endTime']) <= ms(start) else [row]
            if candles and bad:
                candles.append([row[0], 300, 304, 298, 302, 9])
            return {'code': '00000', 'msg': 'success', 'data': [list(map(str, bar)) for bar in candles]}
        assert params['interval'] == '1h' and params['symbol'] == market_id
        if int(params['startTime']) > ms(start):
            return []
        if options:
            return [option_candle('30m' if bad else '1h', row)]
        assert params['limit'] == '1'
        return [row, [row[0], 300, 304, 298, 302, 9]] if bad else [row]

    monkeypatch.setattr(getattr(ccxt, venue), 'enableRateLimit', False)
    source = f'ccxt.{venue}'
    with pool(start, start, src=source, **({'exchange_params': {'limit': 1}} if case == 'duplicate' else {})) as p:
        install_market(p, symbol, market_id, 'linear' if options else 'spot', make_tape(lambda path, args: (200, None, respond(path, args)), events.append))
        exchange = p.source_data.online_source.exchange
        if options:
            exchange.set_markets([{**exchange.market(symbol), 'type': 'option', 'option': True,
                                   'swap': False, 'settle': 'USDT', 'settleId': 'USDT'}])
        if bad and case in ('pair', 'interval'):
            with pytest.raises(ccxt.ExchangeError) as err:
                p.OHLCV(symbol, '1h')
            assert err.value.details.reason == 'read_failed'
            assert len(events) == 1
            assert not rows(p, 'SELECT * FROM quotes')
        else:
            out = p.OHLCV(symbol, '1h')
            assert (out.close[0], out.volume[0]) == (102, 0)
            assert len(events) == (24 if case == 'duplicate' else 2)
        assert bool(rows(p, 'SELECT * FROM quote_origins')) is (not bad)

    before = len(events)
    with pool(start, start, src=source, cache_only=True) as reopened:
        result = reopened.history_bounds(symbol, '1h')
        assert_bounds(result, *('unknown',) if bad else ('known', start, start))
    assert len(events) == before


@pytest.mark.parametrize('duplicate', [False, True])
def test_ccxt_limit_one_reconciles_only_an_unambiguous_opening(ccxt_wire, utc_clock, monkeypatch, duplicate):
    utc_clock.value = NOW
    tape = ccxt_wire['binance']
    first, late = FIRST + 'T23:00', LATE + 'T00:00'
    symbol, source = 'BTC/USDT', 'ccxt.binance'
    put(tape, first, tf='1h')
    with pool(first, first, src=source, exchange_params={'limit': 1}) as reader:
        fetch = ccxt.binance.fetch

        def inject_peer(exchange, url, *args, **kwargs):
            payload = fetch(exchange, url, *args, **kwargs)
            if '/klines?' in url and payload:
                # Another connection publishes after the reader took its snapshot.
                with pool(cache_only=True, src=source) as peer:
                    peer.source_data.sql_bars_cache.sl3base.execute(
                        'INSERT INTO history_start VALUES (?, ?, 3600000, ?, ?)',
                        (source, 'M:["BTC/USDT","BTCUSDT"]', ms(late), ms(NOW)))
                if duplicate:
                    payload.append([ms(first), 300, 304, 298, 302, 9])
            return payload

        monkeypatch.setattr(ccxt.binance, 'fetch', inject_peer)
        assert reader.OHLCV(symbol, '1h').close[0] == 102
        assert rows(reader, 'SELECT first_time FROM history_start') == ([(ms(late),)] if duplicate else [])
        assert bool(rows(reader, 'SELECT * FROM quote_origins')) is (not duplicate)


@pytest.mark.parametrize('fault,initial,replacement,peer', [
    (4, FIRST, LATE, False),
    (3, FIRST, LATE, False),
    (4, FIRST, FIRST, False),
    (4, LATE, FIRST, False),
    (4, FIRST, LATE, True),
])
def test_failed_refresh_retracts_only_refuted_entry(binance_wire, utc_clock, fault, initial, replacement, peer):
    utc_clock.value = NOW
    tape = binance_wire
    put(tape, initial)
    error = URLError('right-edge transport failed')
    with pool() as instance:
        assert_bounds(instance.history_bounds(SYMBOL, '1d'), 'known', initial, initial)
        put(tape, replacement)
        before = len(tape.queries)

        def fail(query, candles):
            if len(tape.queries) - before != fault:
                return
            if peer:
                tape.response_override = None
                with pool() as concurrent:
                    assert_bounds(concurrent.history_bounds(SYMBOL, '1d', refresh=True),
                                  'known', replacement, replacement)
            raise error

        tape.response_override = fail
        try:
            with pytest.raises(URLError) as exc:
                instance.history_bounds(SYMBOL, '1d', refresh=True)
            assert exc.value is error
        finally:
            tape.response_override = None
        assert not rows(instance, 'SELECT * FROM quotes')

    before = len(tape.transport_attempts)
    with pool(cache_only=True) as reopened:
        if peer or fault == 3 or initial == replacement:
            assert_bounds(reopened.history_bounds(SYMBOL, '1d'), 'partial', replacement if peer else initial)
        else:
            assert_bounds(reopened.history_bounds(SYMBOL, '1d'), 'unknown')
        assert rows(reopened, 'PRAGMA integrity_check') == [('ok',)]
    assert len(tape.transport_attempts) == before
    with pool() as instance:
        assert_bounds(instance.history_bounds(SYMBOL, '1d', refresh=True), 'known', replacement, replacement)


@pytest.mark.parametrize('with_incomplete_bar', [False, True])
def test_local_live_edge_uses_retained_raw_opening(binance_wire, utc_clock, with_incomplete_bar):
    utc_clock.value = NOW
    tape = binance_wire
    current = '2024-02-20T12:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(TAIL, 0)])
    with pool(TAIL, with_incomplete_bar=with_incomplete_bar) as instance:
        out = instance.OHLCV(SYMBOL, '1h')
        assert (out.close[0], out.volume[0]) == (102, 0)
        before = len(tape.transport_attempts)
        assert_bounds(instance.history_bounds(SYMBOL, '1h', cache_only=True),
                      *('partial', TAIL) if with_incomplete_bar else ('known', TAIL, TAIL))
        assert not rows(instance, 'SELECT * FROM history_start')
        assert not rows(instance, 'SELECT * FROM quote_origins')
        assert len(tape.transport_attempts) == before
        if with_incomplete_bar:
            tape.put('spot', 'BTCUSDT', '1h', [candle(TAIL, 0), candle(current, 0)])
            instance.OHLCV(SYMBOL, '1h')
            before = len(tape.transport_attempts)
            assert_bounds(instance.history_bounds(SYMBOL, '1h', cache_only=True), 'partial', TAIL)
            assert len(tape.transport_attempts) == before
    with pool(TAIL, cache_only=True, with_incomplete_bar=with_incomplete_bar) as reopened:
        assert_bounds(reopened.history_bounds(SYMBOL, '1h'), 'unknown')
    assert len(tape.transport_attempts) == before


@pytest.mark.parametrize('pool_local', [False, True])
def test_local_live_synthetic_validates_symbol_before_using_evidence(binance_wire, utc_clock, pool_local):
    utc_clock.value = NOW
    before = len(binance_wire.transport_attempts)
    with pool('2024-01-13', cache_only=pool_local) as live:
        for period in ('1h', '1w', '1M'):
            with pytest.raises(lti.LTIExceptionSymbolNotFound, match='oops/btcusdt'):
                live.history_bounds('oops/btcusdt', period, cache_only=not pool_local)
            assert_bounds(live.history_bounds('unknownusdt', period, cache_only=not pool_local), 'unknown')
    assert len(binance_wire.transport_attempts) == before


def test_fixed_local_edges_exclude_restored_prices(binance_wire, utc_clock):
    utc_clock.value = NOW
    begin, restored = '2024-02-20T01:00', '2024-02-20T02:00'
    put(binance_wire, begin, LATER, TAIL, tf='1h')
    with pool(begin, restored) as instance:
        result = instance.OHLCV(SYMBOL, '1h')
        assert (result.close[-1], result.volume[-1]) == (102, 0)
        before = len(binance_wire.transport_attempts)
        assert_bounds(instance.history_bounds(SYMBOL, '1h', cache_only=True), 'partial', begin)
        assert len(binance_wire.transport_attempts) == before


def test_flex_grow_keeps_only_retained_original_openings(binance_wire, utc_clock):
    early, overlap, current = '2024-02-20T01:00', '2024-02-20T04:00', '2024-02-20T12:00'
    utc_clock.value = '2024-02-20T04:15'
    tape = binance_wire
    put(tape, early, overlap, tf='1h')
    with pool(with_incomplete_bar=True) as instance:
        assert instance.OHLCV(SYMBOL, '1h', early, overlap).close[0] == 102
        utc_clock.value = NOW
        put(tape, overlap, current, tf='1h')
        before = len(tape.queries)
        grown = instance.OHLCV(SYMBOL, '1h', early, current)
        assert (grown.close[0], grown.volume[0]) == (102, 7)
        assert tape.queries[before].start == ms(overlap)
        assert not rows(instance, 'SELECT * FROM quote_origins')

        with pool(with_incomplete_bar=True) as peer:
            assert_bounds(peer.history_bounds(SYMBOL, '1h', refresh=True), 'known', overlap, current)
        before = len(tape.transport_attempts)
        assert_bounds(instance.history_bounds(SYMBOL, '1h', cache_only=True), 'partial', None, current)
        assert not rows(instance, 'SELECT * FROM history_start')
        assert len(tape.transport_attempts) == before


@pytest.mark.parametrize('kind', ['restored', 'disputed', 'original', 'new-overlap'])
def test_empty_grow_does_not_promote_old_output_to_provenance(binance_wire, utc_clock, kind):
    overlap, prev = '2024-02-19T23:00', '2024-02-19T22:00'
    utc_clock.value = '2024-02-20T00:15'
    if kind == 'disputed':
        feed = [candle(overlap, 0), [ms(overlap), 303, 306, 302, 304, 0]]
    else:
        feed = [candle(overlap if kind == 'original' else prev, 0)]
    binance_wire.put('spot', 'BTCUSDT', '1h', feed)
    with pool(restore_empty_bars=True) as reader:
        assert reader.OHLCV(SYMBOL, '1h', overlap, overlap).volume.tolist() == [0]
        reread = [candle(overlap, 0)] if kind == 'new-overlap' else []
        binance_wire.put('spot', 'BTCUSDT', '1h', reread)
        start = len(binance_wire.queries)
        reader.OHLCV(SYMBOL, '1h', overlap, '2024-02-20T00:00')
        assert binance_wire.queries[start].start == ms(overlap)
        before = len(binance_wire.transport_attempts)
        expected = ('partial', None, overlap) if kind in ('original', 'new-overlap') else ('unknown',)
        assert_bounds(reader.history_bounds(SYMBOL, '1h', cache_only=True), *expected)
        assert not rows(reader, 'SELECT * FROM quote_origins')
        reader.reset()
        assert_bounds(reader.history_bounds(SYMBOL, '1h', cache_only=True), 'unknown')
        assert len(binance_wire.transport_attempts) == before
