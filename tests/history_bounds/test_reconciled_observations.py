from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import ModuleType

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti
from support.source import LocalSource

from .assertions import assert_bounds
from .wire import candle, ms


FIRST, LATE = '2024-02-01', '2024-02-03'
NOW = '2024-02-20T12:15'
SYMBOL = 'btcusdt'


@contextmanager
def pool(*dates, src='binance', **kwargs):
    instance = lti.Indicators(src, *dates, **kwargs)
    with closing(instance.source_data.sql_bars_cache.sl3base):
        yield instance


def rows(instance, sql):
    return instance.source_data.sql_bars_cache.sl3base.execute(sql).fetchall()


def put(tape, *dates, tf='1d', symbol='BTCUSDT'):
    tape.put('spot', symbol, tf, [candle(date) for date in dates])


@pytest.mark.parametrize('refresh', [False, True])
def test_floor_must_agree_with_committed_quotes_outside_window(binance_wire, utc_clock, refresh):
    utc_clock.value = NOW
    tape = binance_wire
    put(tape, FIRST)
    with pool(FIRST, FIRST) as warm:
        assert warm.OHLCV(SYMBOL, '1d').close[0] == 102
    put(tape, LATE)
    put(tape, LATE, symbol='ETHUSDT')
    with pool() as online:
        assert_bounds(online.history_bounds('ethusdt', '1d'), 'known', LATE, LATE)
        if refresh:
            assert_bounds(online.history_bounds(SYMBOL, '1d', refresh=True), 'unknown')
        else:
            db = online.source_data.sql_bars_cache.sl3base
            db.execute("INSERT INTO history_start VALUES ('binance', ?, 86400000, ?, ?)",
                       (SYMBOL, ms(LATE), ms(NOW)))
        expected = rows(online, 'SELECT * FROM quotes')

    before = len(tape.transport_attempts)
    with pool('2024-02-02', '2024-02-02', cache_only=True) as local:
        assert_bounds(local.history_bounds(SYMBOL, '1d'), 'unknown')
        assert rows(local, 'SELECT symbol FROM history_start') == [('ethusdt',)]
        assert rows(local, 'SELECT * FROM quotes') == expected
    assert len(tape.transport_attempts) == before
    put(tape, FIRST, LATE)
    with pool() as online:
        assert_bounds(online.history_bounds(SYMBOL, '1d'), 'known', FIRST, LATE)


@pytest.mark.parametrize('earlier', ['2024-02-19T01:00', '2024-02-20T01:00'])
def test_live_memory_observation_precedes_late_floor(binance_wire, utc_clock, earlier):
    utc_clock.value = NOW
    later = ['2024-02-20T03:00', '2024-02-20T11:00']
    put(binance_wire, earlier, *later, tf='1h')
    with pool(earlier, restore_empty_bars=False) as live:
        original = live.OHLCV(SYMBOL, '1h')
        assert (original.close[0], original.volume[0]) == (102, 7)
        assert not rows(live, 'SELECT * FROM quote_origins')
        put(binance_wire, *later, tf='1h')
        with pool() as peer:
            assert_bounds(peer.history_bounds(SYMBOL, '1h', refresh=True), 'known', *later)
        assert_bounds(live.history_bounds(SYMBOL, '1h', refresh=True), 'unknown')
        assert not rows(live, 'SELECT * FROM history_start')
        with pool() as peer:
            assert_bounds(peer.history_bounds(SYMBOL, '1h', refresh=True), 'known', *later)
        put(binance_wire, earlier, *later, tf='1h')
        repeated = live.OHLCV(SYMBOL, '1h')
        assert (repeated.close[0], repeated.volume[0]) == (102, 7)
        assert not rows(live, 'SELECT * FROM history_start')


WRITER = """
from pathlib import Path
import sys
sys.path[:0] = [str(Path.cwd() / 'src'), str(Path.cwd() / 'tests')]
from support.network import NetworkGuard
NetworkGuard().install()
import pytest
import live_trading_indicators as lti
from history_bounds.conftest import binance_wire, utc_clock
from history_bounds.test_reconciled_observations import FIRST, LATE, NOW, SYMBOL, pool, put, rows, assert_bounds

assert Path(lti.__file__).resolve().is_relative_to(Path.cwd() / 'src')
path, mode = sys.argv[1:]
with pytest.MonkeyPatch.context() as patch:
    utc_clock.__wrapped__(patch).value = NOW
    tape = binance_wire.__wrapped__(patch)
    if mode.startswith('floor'):
        put(tape, LATE)
        with pool(quotation_database=path) as writer:
            assert_bounds(writer.history_bounds(SYMBOL, '1d', refresh=True), 'known', LATE, LATE)
            assert len(rows(writer, 'SELECT first_time FROM history_start')) == 1
            if mode == 'floor-with-winner':
                import numpy as np
                from live_trading_indicators.datasources.instrument import Instrument
                from live_trading_indicators.indicator_data import OHLCV_day
                cache = writer.source_data.sql_bars_cache
                day = np.datetime64(FIRST, 'D')
                empty = OHLCV_day.empty_day(SYMBOL, lti.Timeframe.t1d, 'binance', day, False)
                cache.save_day(Instrument('binance', SYMBOL), lti.Timeframe.t1d, day, empty)
    else:
        put(tape, FIRST)
        with pool(FIRST, FIRST, quotation_database=path) as writer:
            assert writer.OHLCV(SYMBOL, '1d').close[0] == 102
            assert len(rows(writer, 'SELECT day FROM quote_origins')) == 1
    with pool(cache_only=True, quotation_database=path) as local:
        assert rows(local, 'PRAGMA integrity_check') == [('ok',)]
"""


@pytest.mark.parametrize('peer_writes', ['floor', 'floor-with-winner', 'quotes'])
def test_floor_and_quote_commit_reconcile_in_both_process_orders(
        binance_wire, utc_clock, tmp_path, monkeypatch, peer_writes):
    utc_clock.value = NOW
    tape = binance_wire
    path = str(tmp_path / 'race.db')
    wins = peer_writes == 'floor-with-winner'
    put(tape, LATE if peer_writes == 'quotes' else FIRST)
    args = [sys.executable, '-I', '-B', '-u', '-c', WRITER, path, peer_writes]

    def interleave(query, bars):
        tape.response_override = None
        worker = subprocess.run(args, cwd=Path(__file__).resolve().parents[2],
                                capture_output=True, text=True, timeout=20)
        print(f'TASK113_PEER argv={args!r} exit={worker.returncode}\n{worker.stdout}{worker.stderr}')
        assert worker.returncode == 0

    with pool(quotation_database=path) as online:
        tape.response_override = interleave
        if peer_writes != 'quotes':
            cache = online.source_data.sql_bars_cache
            save = cache.save_day
            commits = []

            def read_committed(*args, **kwargs):
                result = save(*args, **kwargs)
                with closing(sqlite3.connect(path)) as reader:
                    commits.append(reader.execute('SELECT first_time FROM history_start').fetchall())
                    assert (reader.execute('SELECT day FROM quote_origins').fetchone() is None) is wins
                return result

            monkeypatch.setattr(cache, 'save_day', read_committed)
            assert online.OHLCV(SYMBOL, '1d', FIRST, FIRST).close[0] == 102
            assert commits == [[]]
        else:
            assert_bounds(online.history_bounds(SYMBOL, '1d', refresh=True), 'unknown')
        assert not rows(online, 'SELECT first_time FROM history_start')

    before = len(tape.transport_attempts)
    with pool('2024-02-02', '2024-02-02', cache_only=True, quotation_database=path) as local:
        assert_bounds(local.history_bounds(SYMBOL, '1d'), 'unknown')
    assert len(tape.transport_attempts) == before
    with pool(FIRST, FIRST, cache_only=True, quotation_database=path) as local:
        if wins:
            assert rows(local, 'SELECT length(time) FROM quotes') == [(0,)]
            assert_bounds(local.history_bounds(SYMBOL, '1d'), 'unknown')
        else:
            assert local.OHLCV(SYMBOL, '1d').close[0] == 102


@pytest.mark.parametrize('change', [None, ('symbol', 'SOLUSDT'), ('category', 'linear'), 'duplicate'])
def test_bybit_observation_uses_original_page(ccxt_wire, utc_clock, monkeypatch, change):
    utc_clock.value = NOW
    tape = ccxt_wire['bybit']
    first = FIRST + 'T00:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(first, 0)])
    fetch = ccxt.bybit.fetch

    def observe(self, url, *args, **kwargs):
        response = fetch(self, url, *args, **kwargs)
        if '/market/kline' in url and change is not None:
            result = response['result']
            if change == 'duplicate':
                result['list'] *= 2
            else:
                key, value = change
                result[key] = value
        return response

    monkeypatch.setattr(ccxt.bybit, 'fetch', observe)
    symbol = 'BTC/USDT'
    foreign = isinstance(change, tuple)
    with pool(first, first, src='ccxt.bybit') as online:
        if foreign:
            with pytest.raises(ccxt.ExchangeError):
                online.OHLCV(symbol, '1h')
            assert not rows(online, 'SELECT * FROM quotes')
        else:
            output = online.OHLCV(symbol, '1h')
            assert (output.close[0], output.volume[0]) == (102, 0)
        assert bool(rows(online, 'SELECT * FROM quote_origins')) is (change is None)
    before = len(tape.transport_attempts)
    with pool(first, first, src='ccxt.bybit', cache_only=True) as local:
        assert_bounds(local.history_bounds(symbol, '1h'), *(
            ('known', first, first) if change is None else ('unknown',)))
    assert len(tape.transport_attempts) == before


def test_bybit_live_rejects_foreign_page_after_retry(ccxt_wire, utc_clock, monkeypatch):
    from live_trading_indicators.datasources import ccxt as adapter

    utc_clock.value = NOW
    tape = ccxt_wire['bybit']
    first, second = '2024-02-20T01:00', '2024-02-20T02:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(first), candle(second)])
    calls = []
    fetch = ccxt.bybit.fetch

    def read(self, url, *args, **kwargs):
        if '/market/kline' not in url:
            return fetch(self, url, *args, **kwargs)
        calls.append(url)
        response = fetch(self, url, *args, **kwargs)
        if len(calls) == 2:
            raise ccxt.NetworkError('transient candle transport failure')
        if len(calls) == 3:
            response['result']['symbol'] = 'ETHUSDT'
            response['result']['list'][0][0] = str(ms('2024-02-20T00:00'))
            response['result']['list'][0][4] = '103'
        return response

    monkeypatch.setattr(ccxt.bybit, 'fetch', read)
    monkeypatch.setattr(adapter.time, 'sleep', lambda delay: None)
    symbol = 'BTC/USDT'
    with pool(first, src='ccxt.bybit', exchange_params={'limit': 1}, request_trys=3) as live:
        live.source_data.sql_bars_cache.sl3base.execute(
            "INSERT INTO history_start VALUES ('ccxt.bybit', ?, 3600000, ?, ?)",
            ('M:["BTC/USDT","BTCUSDT"]', ms(first), ms(NOW)))
        with pytest.raises(ccxt.ExchangeError, match='does not match the requested series'):
            live.OHLCV(symbol, '1h')
        assert len(calls) == 3 and calls[1] == calls[2]
        assert len(tape.metadata_queries) == 1
        assert not rows(live, 'SELECT * FROM quotes')
        assert not rows(live, 'SELECT * FROM quote_origins')
        assert rows(live, 'SELECT first_time FROM history_start') == [(ms(first),)]
        recovered = live.OHLCV(symbol, '1h')
        assert recovered.close[:2].tolist() == [102, 102]


def test_binance_duplicate_before_day_repair_is_not_evidence(binance_wire, utc_clock):
    utc_clock.value = NOW
    first = FIRST + 'T00:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [candle(first), [ms(first), 201, 204, 199, 202, 9]])
    with pool(first, first) as online:
        online.OHLCV(SYMBOL, '1h')
        assert not rows(online, 'SELECT * FROM quote_origins')
    with pool(first, first, cache_only=True) as local:
        assert_bounds(local.history_bounds(SYMBOL, '1h'), 'unknown')


def test_external_parameters_are_classified_before_initializer_pop(utc_clock):
    utc_clock.value = NOW
    module = ModuleType('vendor.adapter')
    tapes = {market: LocalSource([{('asset', '1d'): [row]}]) for market, row in (
        ('A', candle(FIRST)), ('B', [ms(FIRST), 300, 304, 298, 302, 7]))}
    opened = []

    def init(config, name, params):
        market = (params or {}).pop('market', 'B')
        opened.append(market)
        return tapes[market]

    module.get_source = init
    for market, price in [('A', 102), ('B', 302)]:
        with pool(FIRST, FIRST, src=module, exchange_params={'market': market}) as online:
            assert online.OHLCV('asset', '1d').close[0] == price
            assert not rows(online, 'SELECT * FROM quotes')
    with pool(FIRST, FIRST, src=module, cache_only=True) as local:
        assert_bounds(local.history_bounds('asset', '1d'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV('asset', '1d')
    assert opened == ['A', 'B']
    assert all(len(tape.requests) == 1 for tape in tapes.values())


def test_external_exact_symbol_in_same_pool_and_on_reopen(utc_clock):
    utc_clock.value = NOW
    module = ModuleType('vendor.adapter')
    tape = LocalSource([{('asset', '1d'): [candle(FIRST)],
                         ('ASSET', '1d'): [[ms(FIRST), 300, 304, 298, 302, 7]]}])
    module.get_source = lambda *args: tape
    with pool(FIRST, FIRST, src=module) as online:
        assert online.OHLCV('asset', '1d').close[0] == 102
        assert online.OHLCV('ASSET', '1d').close[0] == 302
        db = online.source_data.sql_bars_cache.sl3base
        # A legacy producer could have used this folded key for any variant.
        db.execute("INSERT INTO quotes SELECT source, 'asset', timeframe, day, compression_type,"
                   " time, open, high, low, close, volume FROM quotes WHERE symbol = 'X:asset'")
        db.execute("INSERT INTO quote_origins SELECT source, 'asset', timeframe, day"
                   " FROM quote_origins WHERE symbol = 'X:asset'")
    with pool(FIRST, FIRST, src=module, cache_only=True) as local:
        assert local.OHLCV('asset', '1d').close[0] == 102
        assert local.OHLCV('ASSET', '1d').close[0] == 302
        assert_bounds(local.history_bounds('asset', '1d'), 'known', FIRST, FIRST)
        assert_bounds(local.history_bounds('Asset', '1d'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV('Asset', '1d')
        assert ('asset',) in rows(local, 'SELECT symbol FROM quotes')


def test_floor_respects_window_and_source_limit(binance_wire, utc_clock):
    utc_clock.value = NOW
    put(binance_wire, LATE, '2024-02-04')
    with pool(LATE, '2024-02-04') as fixed:
        fixed.OHLCV(SYMBOL, '1d')
        with pool() as prover:
            assert_bounds(prover.history_bounds(SYMBOL, '1d'), 'known', LATE, '2024-02-04')
        before = len(binance_wire.transport_attempts)
        with pytest.raises(lti.LTIExceptionOutOfThePeriod) as exc:
            fixed.OHLCV(SYMBOL, '1d', '2001-01-01', '2001-01-01')
        details = exc.value.details
        assert (details.reason, details.side, details.known_start, details.known_end) == (
            'outside_work_period', 'left', np.datetime64(LATE, 'ms'), np.datetime64('2024-02-04T23:59:59.999'))
    with pool('2001-01-01', '2001-01-02') as old:
        with pytest.raises(lti.LTIExceptionBadTimeParameter) as exc:
            old.OHLCV(SYMBOL, '1d')
        assert (exc.value.details.reason, exc.value.details.side, exc.value.details.known_start) == (
            'before_source_limit', 'left', np.datetime64('2017-01-01', 'ms'))
    assert len(binance_wire.transport_attempts) == before


def test_one_live_week_with_only_interior_observations(binance_wire, utc_clock):
    utc_clock.value = NOW
    put(binance_wire, *(f'2024-02-{day}' for day in range(14, 19)))
    with pool('2024-02-13') as online:
        expected = online.OHLCV(SYMBOL, '1w')
        np.testing.assert_array_equal(expected.volume, [35])
    before = len(binance_wire.transport_attempts)
    with pool('2024-02-13', cache_only=True) as local:
        assert local.OHLCV(SYMBOL, '1w') == expected
        assert_bounds(local.history_bounds(SYMBOL, '1w'), 'known', '2024-02-12', '2024-02-12')
    assert len(binance_wire.transport_attempts) == before


@pytest.mark.parametrize('period,label,deposit,begin', [
    ('1w', '2024-02-12', '2024-02-14', '2024-02-13'),
    ('1M', '2024-02-01', '2024-02-14', '2024-02-07'),
])
def test_live_aggregate_respects_cutoff_and_does_not_skip_unproven_period(
        binance_wire, utc_clock, period, label, deposit, begin):
    utc_clock.value = '2024-03-20T12:15'
    put(binance_wire, deposit)
    with pool(deposit, deposit) as writer:
        writer.OHLCV(SYMBOL, '1d')
    before = len(binance_wire.transport_attempts)
    for now, expected in [('2024-02-13T23:59', ('unknown',)),
                          ('2024-02-14T12:00', ('known', label, label)),
                          ('2024-03-05T12:00', ('partial', label))]:
        utc_clock.value = now
        with pool(begin, cache_only=True, with_incomplete_bar=True) as local:
            assert_bounds(local.history_bounds(SYMBOL, period), *expected)
    assert len(binance_wire.transport_attempts) == before
