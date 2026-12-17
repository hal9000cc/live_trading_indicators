from contextlib import closing
import hashlib
import json
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.error import URLError

import numpy as np
import pytest

import live_trading_indicators as lti

from .test_bybit_global import seed_start

from .assertions import assert_bounds
from .wire import candle, ms


def test_small_persistent_sqlite_profile(binance_wire, utc_clock, lti_environment):
    first, last = '2024-02-01', '2024-02-02'
    utc_clock.value = '2024-02-03T12:00'
    binance_wire.put('spot', 'BTCUSDT', '1d', [candle(first, 0), candle(last)])
    with TemporaryDirectory(dir=lti_environment.work) as root:
        path = Path(root) / 'quotes.db'
        pool = lti.Indicators('binance', quotation_database=str(path))
        with closing(pool.source_data.sql_bars_cache.sl3base):
            assert_bounds(pool.history_bounds('btcusdt', '1d'), 'known', first, last)
            with closing(sqlite3.connect(path)) as db:
                assert db.execute('SELECT count(*) FROM quotes').fetchone() == (0,)
            out = pool.OHLCV('btcusdt', '1d', first, last)
            np.testing.assert_array_equal(out.volume, [0, 7])

        wire_count = attempts(binance_wire)
        closed_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        utc_clock.value = '2024-02-04T00:00'
        local = lti.Indicators('binance', quotation_database=str(path), cache_only=True)
        with closing(local.source_data.sql_bars_cache.sl3base):
            assert_bounds(local.history_bounds('BTCUSDT', '1d'), 'partial', first, None)
            assert local.OHLCV('btcusdt', '1d', first, last) == out
        assert attempts(binance_wire) == wire_count
        assert hashlib.sha256(path.read_bytes()).hexdigest() == closed_hash

        with closing(sqlite3.connect(path)) as db:
            assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
            assert dict(db.execute('SELECT name, value FROM config')) == {'version': '4', 'revision': '2'}
            assert db.execute(
                'SELECT source, symbol, timeframe, first_time, checked_at '
                'FROM history_start JOIN series USING (series_id)').fetchall() == [
                ('binance', 'btcusdt', 86400000, ms(first), ms('2024-02-03T12:00'))]
        print('TASK113_SMALL ' + json.dumps({
            'root': root, 'sha256': closed_hash,
            'wire_attempts': wire_count, 'reopen_wire_attempts': 0, 'utc_checked_at': ms('2024-02-03T12:00'),
        }))
    assert not Path(root).exists()
    print('TASK113_SMALL_CLEANUP absent')


def attempts(tape):
    return len(tape.transport_attempts)


def test_refresh_error_keeps_proof_but_conflicting_candle_invalidates_it(binance_wire, utc_clock):
    first, last = '2024-02-02T03:00', '2024-02-06T05:00'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1h', [candle(first), candle(last)])
    pool = lti.Indicators('binance')
    peer = lti.Indicators('binance', cache_only=True)
    with closing(pool.source_data.sql_bars_cache.sl3base) as db, closing(peer.source_data.sql_bars_cache.sl3base):
        assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)
        utc_clock.value = '2024-02-07T06:00'

        def outage(query, rows):
            raise URLError('controlled refresh outage')

        tape.response_override = outage
        with pytest.raises(URLError, match='controlled refresh outage'):
            pool.history_bounds('btcusdt', '1h', refresh=True)
        assert_bounds(peer.history_bounds('btcusdt', '1h'), 'partial', first)
        assert db.execute('SELECT checked_at FROM history_start').fetchone() == (ms('2024-02-06T06:30'),)

        earlier = '2024-02-01T04:00'
        tape.put('spot', 'BTCUSDT', '1h', [candle(earlier), candle(first), candle(last)])

        def fail_after_conflict(query, rows):
            if query.start != 0:
                raise URLError('failed after observing earlier candle')

        tape.response_override = fail_after_conflict
        with pytest.raises(URLError, match='failed after'):
            pool.history_bounds('btcusdt', '1h', refresh=True)
        assert_bounds(peer.history_bounds('btcusdt', '1h'), 'unknown')
        assert db.execute('SELECT * FROM history_start').fetchall() == []

        tape.response_override = None
        assert_bounds(pool.history_bounds('btcusdt', '1h', refresh=True), 'known', earlier, last)
        assert_bounds(peer.history_bounds('btcusdt', '1h'), 'partial', earlier)


def test_window_local_states_and_raw_edges(binance_wire, utc_clock):
    first, last = '2024-02-03T21:00', '2024-02-03T23:00'
    utc_clock.value = '2024-03-01T06:30'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1h', [candle(first, 0), candle(last)])
    online = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base):
        assert_bounds(online.history_bounds('btcusdt', '1h'), 'known', first, last)
        bars = online.OHLCV('btcusdt', '1h', first, last)
        assert bars.close[1] == bars.close[0]  # The public series restores the gap.
    total = attempts(tape)
    for begin, end, expected in (
        (None, None, ('partial', first, None)),
        ('2024-02-01', '2024-02-02', ('empty', None, None)),
        ('2024-02-03T00:00', '2024-02-03T22:00', ('partial', first, None)),
        ('2024-02-03T22:00', last, ('partial', None, last)),
        (first, last, ('known', first, last)),
        (last, last, ('known', last, last)),
        ('2024-02-04', '2024-02-04', ('unknown', None, None)),
    ):
        local = lti.Indicators('binance', begin, end, cache_only=True)
        with closing(local.source_data.sql_bars_cache.sl3base):
            assert_bounds(local.history_bounds('btcusdt', '1h'), *expected)
    assert attempts(tape) == total


def test_ccxt_limit_shares_proof_but_routes_and_custom_parameters_do_not(ccxt_wire, binance_wire, utc_clock):
    tape = ccxt_wire['binance']
    first, last = '2024-02-01T01:00', '2024-02-06T05:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(first), candle(last)])
    online = lti.Indicators('ccxt.binance')
    with closing(online.source_data.sql_bars_cache.sl3base):
        assert_bounds(online.history_bounds('BTC/USDT', '1h'), 'known', first, last)
        before = attempts(tape)
        with pytest.raises(lti.LTIExceptionBadParameterValue, match='cache_only and refresh'):
            online.history_bounds('BTC/USDT', '1h', cache_only=True, refresh=True)
        assert_bounds(online.history_bounds('BTC/USDT', '1h', cache_only=True), 'partial', first)
        assert attempts(tape) == before
        assert_bounds(online.history_bounds('BTC/USDT', '1h'), 'known', first, last)
        assert attempts(tape) > before

    before = sum(map(attempts, [tape, binance_wire, ccxt_wire['bybit']]))
    for source, params, symbol, timeframe, expected in (
        ('ccxt.binance', {'limit': 3}, 'BTC/USDT', '1h', ('partial', first)),
        ('ccxt.binance', {'timeZone': '0'}, 'BTC/USDT', '1h', ('partial', first)),
        ('ccxt.binance', {'timeZone': '1'}, 'BTC/USDT', '1h', ('unknown', None)),
        ('ccxt.binance', {'price': 'mark'}, 'BTC/USDT', '1h', ('unknown', None)),
        ('ccxt.binance', {}, 'btcusdt', '1h', ('unknown', None)),
        ('ccxt.binance', {}, 'ETH/USDT', '1h', ('unknown', None)),
        ('ccxt.binance', {}, 'BTC/USDT:USDT', '1h', ('unknown', None)),
        ('ccxt.binance', {}, 'BTC/USDT', '2h', ('unknown', None)),
        ('ccxt.bybit', {}, 'BTC/USDT', '1h', ('unknown', None)),
        ('binance', {}, 'btcusdt', '1h', ('unknown', None)),
    ):
        local = lti.Indicators(source, exchange_params=params, cache_only=True)
        with closing(local.source_data.sql_bars_cache.sl3base):
            assert_bounds(local.history_bounds(symbol, timeframe), *expected)
    assert sum(map(attempts, [tape, binance_wire, ccxt_wire['bybit']])) == before


def test_ohlcv_budget_and_no_download_before_proof(binance_wire, utc_clock, lti_environment):
    utc_clock.value = '2024-02-20'
    first, last = '2024-02-03T21:00', '2024-02-03T23:00'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1h', [candle(first, 0), candle(last)])
    ordinary = lti.Indicators('binance', quotation_database=str(lti_environment.work / 'unproved.db'))
    with closing(ordinary.source_data.sql_bars_cache.sl3base) as db:
        observed = ordinary.OHLCV('btcusdt', '1h', first, last)
        baseline = attempts(tape)
        assert baseline == 1
        assert db.execute('SELECT * FROM history_start').fetchall() == []

    pool = lti.Indicators('binance')
    with closing(pool.source_data.sql_bars_cache.sl3base) as db:
        assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', first, last)
        cutoff = attempts(tape)
        with pytest.raises(lti.LTIExceptionEmptyBarData) as exc:
            pool.OHLCV('btcusdt', '1h', '2024-02-01', '2024-02-02')
        assert exc.value.details.reason == 'no_data'
        assert exc.value.details.known_start == np.datetime64(first, 'ms')
        assert attempts(tape) == cutoff
        assert pool.OHLCV('btcusdt', '1h', first, last) == observed
        assert attempts(tape) - cutoff == baseline
        assert tape.queries[-1].start == ms(first)
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (1,)
        print(f'TASK113_OHLCV_BUDGET baseline={baseline} confirmed={attempts(tape) - cutoff} before_start=0')


def test_contradictory_cached_rows_are_returned_and_invalidate_floor(binance_wire, utc_clock):
    earlier, later = '2024-02-01T05:00', '2024-02-02T05:00'
    utc_clock.value = '2024-02-20'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1h', [candle(earlier), candle(later)])
    old = lti.Indicators('binance', earlier, earlier)
    with closing(old.source_data.sql_bars_cache.sl3base):
        old_bars = old.OHLCV('btcusdt', '1h')

    local = lti.Indicators('binance', earlier, earlier, cache_only=True)
    before = attempts(tape)
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        seed_start(local, 'binance', 'btcusdt', None, 3600000, ms(later), ms('2024-02-20'))
        assert local.OHLCV('btcusdt', '1h') == old_bars
        assert db.execute('SELECT count(*) FROM history_start').fetchone() == (0,)
        assert_bounds(local.history_bounds('btcusdt', '1h'), 'known', earlier, earlier)
    assert attempts(tape) == before


@pytest.mark.parametrize('begins', ['2024-02-05', '2024-02-07'])
def test_local_week_requires_eligible_daily_endpoints(binance_wire, utc_clock, begins):
    utc_clock.value = '2024-02-27T13:00'
    days = np.arange(np.datetime64(begins, 'D'), np.datetime64('2024-02-20', 'D'))
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1d', [candle(day, 0) for day in days])
    pool = lti.Indicators('binance')
    with closing(pool.source_data.sql_bars_cache.sl3base):
        assert_bounds(pool.history_bounds('btcusdt', '1d'), 'known', begins, '2024-02-19')
    local = lti.Indicators('binance', cache_only=True)
    before = attempts(tape)
    with closing(local.source_data.sql_bars_cache.sl3base):
        assert_bounds(local.history_bounds('btcusdt', '1w'), 'unknown')

    warm = lti.Indicators('binance', begins, '2024-02-18')
    with closing(warm.source_data.sql_bars_cache.sl3base):
        warm.OHLCV('btcusdt', '1d')
    assert attempts(tape) > before
    before = attempts(tape)
    local = lti.Indicators('binance', cache_only=True)
    with closing(local.source_data.sql_bars_cache.sl3base):
        assert_bounds(local.history_bounds('btcusdt', '1w'), 'partial',
                      '2024-02-05' if begins == '2024-02-05' else '2024-02-12')
    assert attempts(tape) == before


def test_crossing_proven_start_keeps_grid_without_creating_earlier_quote_days(binance_wire, utc_clock):
    begin, first, last = '2024-02-01', '2024-02-03', '2024-02-04'
    utc_clock.value = '2024-02-20'
    binance_wire.put('spot', 'BTCUSDT', '1d', [candle(first), candle(last)])
    proof = lti.Indicators('binance')
    with closing(proof.source_data.sql_bars_cache.sl3base):
        assert_bounds(proof.history_bounds('btcusdt', '1d'), 'known', first, last)
    total = attempts(binance_wire)
    writer = lti.Indicators('binance', begin, last)
    with closing(writer.source_data.sql_bars_cache.sl3base) as db:
        data = writer.OHLCV('btcusdt', '1d')
        np.testing.assert_array_equal(data.time, np.arange(np.datetime64(begin, 'D'),
                                                          np.datetime64('2024-02-05', 'D')).astype('datetime64[ms]'))
        np.testing.assert_array_equal(data.close, [np.nan, np.nan, 102, 102])
        assert db.execute('SELECT day FROM quotes ORDER BY day').fetchall() == [
            (ms(first) // 86400000,), (ms(last) // 86400000,)]
    assert attempts(binance_wire) == total + 1
    assert binance_wire.queries[-1].start == ms(first)

    reader = lti.Indicators('binance', begin, last, cache_only=True)
    strict = lti.Indicators('binance', begin, last, cache_only=True, endpoints_required=True)
    with closing(reader.source_data.sql_bars_cache.sl3base), closing(strict.source_data.sql_bars_cache.sl3base):
        assert reader.OHLCV('btcusdt', '1d') == data
        with pytest.raises(lti.LTIExceptionQuotationDataNotFound):
            strict.OHLCV('btcusdt', '1d')
    assert attempts(binance_wire) == total + 1


def test_global_local_bounds_retract_a_conflicting_start(binance_wire, utc_clock):
    first, later = '2024-02-01', '2024-02-03'
    utc_clock.value = '2024-02-20T12:15'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1d', [candle(first, 0), candle(later)])
    warm = lti.Indicators('binance', first, first)
    with closing(warm.source_data.sql_bars_cache.sl3base):
        warm.OHLCV('btcusdt', '1d')

    online = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base) as db:
        seed_start(online, 'binance', 'btcusdt', None, 86400000, ms(later), ms(utc_clock.value))
        tape.put('spot', 'ETHUSDT', '1d', [candle(later)])
        assert_bounds(online.history_bounds('ethusdt', '1d'), 'known', later, later)
    total = attempts(tape)

    local = lti.Indicators('binance', cache_only=True)
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        original_quotes = db.execute('SELECT * FROM quotes').fetchall()
        assert_bounds(local.history_bounds('btcusdt', '1d'), 'unknown')
        assert_bounds(local.history_bounds('btcusdt', '1d'), 'unknown')
        assert_bounds(local.history_bounds('ethusdt', '1d'), 'partial', later)
        assert db.execute('SELECT symbol FROM history_start JOIN series USING (series_id)').fetchall() == [('ethusdt',)]
        assert db.execute('SELECT * FROM quotes').fetchall() == original_quotes
    assert attempts(tape) == total


@pytest.mark.parametrize('confirmed', [True, False])
def test_refresh_reconciles_a_peer_start_written_during_transport(binance_wire, utc_clock, confirmed):
    early, late = '2024-02-01', '2024-02-03'
    utc_clock.value = '2024-02-20T12:15'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1d', [candle(early), candle(late)])
    online = lti.Indicators('binance')
    peer = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base), closing(peer.source_data.sql_bars_cache.sl3base):
        def interleave(query, rows):
            tape.response_override = None
            tape.put('spot', 'BTCUSDT', '1d', [candle(late)])
            assert_bounds(peer.history_bounds('btcusdt', '1d'), 'known', late, late)
            tape.put('spot', 'BTCUSDT', '1d', [candle(early), candle(late)])
            if not confirmed:
                # The first page carries the early witness. The reverse cutoff cannot corroborate it.
                tape.response_override = lambda query, rows: []

        tape.response_override = interleave
        fresh = online.history_bounds('btcusdt', '1d', refresh=True)
        if confirmed:
            assert_bounds(fresh, 'known', early, late)
        else:
            assert_bounds(fresh, 'unknown')
    total = attempts(tape)
    reopened = lti.Indicators('binance', cache_only=True)
    with closing(reopened.source_data.sql_bars_cache.sl3base):
        assert_bounds(reopened.history_bounds('btcusdt', '1d'), 'partial' if confirmed else 'unknown',
                      early if confirmed else None)
    assert attempts(tape) == total


@pytest.mark.parametrize('existing', [False, True])
def test_late_stale_refresh_cannot_overwrite_a_newer_start(binance_wire, utc_clock, existing):
    early, late = '2024-02-01', '2024-02-03'
    tape = binance_wire
    utc_clock.value = '2024-02-20T12:15'
    tape.put('spot', 'BTCUSDT', '1d', [candle(late)])
    online = lti.Indicators('binance')
    peer = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base) as db, closing(peer.source_data.sql_bars_cache.sl3base):
        if existing:
            assert_bounds(online.history_bounds('btcusdt', '1d'), 'known', late, late)
            utc_clock.value = '2024-02-20T13:15'

        def interleave(query, rows):
            tape.response_override = None
            tape.put('spot', 'BTCUSDT', '1d', [candle(early), candle(late)])
            assert_bounds(peer.history_bounds('btcusdt', '1d', refresh=True), 'known', early, late)
            tape.put('spot', 'BTCUSDT', '1d', [candle(late)])

        tape.response_override = interleave
        assert_bounds(online.history_bounds('btcusdt', '1d', refresh=True), 'known', late, late)
        assert db.execute('SELECT first_time FROM history_start').fetchall() == [(ms(early),)]

        utc_clock.value = '2024-02-21T12:15'
        assert_bounds(online.history_bounds('btcusdt', '1d', refresh=True), 'known', late, late)
        assert db.execute('SELECT first_time FROM history_start').fetchall() == [(ms(late),)]


def test_wide_pool_rejects_an_early_ohlcv_call_before_loading(binance_wire, utc_clock):
    early, first, last = '2024-02-01', '2024-02-03', '2024-02-04'
    utc_clock.value = '2024-02-20T12:15'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1d', [candle(first), candle(last)])
    wide = lti.Indicators('binance', early, last)
    with closing(wide.source_data.sql_bars_cache.sl3base) as db:
        origin = lti.Indicators('binance')
        with closing(origin.source_data.sql_bars_cache.sl3base):
            assert_bounds(origin.history_bounds('btcusdt', '1d'), 'known', first, last)
        total = attempts(tape)
        with pytest.raises(lti.LTIExceptionEmptyBarData) as exc:
            wide.OHLCV('btcusdt', '1d', early, early)
        assert (exc.value.details.reason, exc.value.details.known_start) == ('no_data', np.datetime64(first, 'ms'))
        assert attempts(tape) == total
        assert db.execute('SELECT count(*) FROM quotes').fetchone() == (0,)
        crossing = wide.OHLCV('btcusdt', '1d', early, first)
        np.testing.assert_array_equal(crossing.close, [np.nan, np.nan, 102])
        assert attempts(tape) == total + 1
        assert tape.queries[-1].start == ms(first) and tape.queries[-1].end >= ms(last)


def test_early_subwindow_keeps_an_actual_conflicting_cached_candle(binance_wire, utc_clock):
    early, late = '2024-02-01', '2024-02-03'
    tape = binance_wire
    utc_clock.value = '2024-02-20T12:15'
    tape.put('spot', 'BTCUSDT', '1d', [candle(early), candle(late)])
    warm = lti.Indicators('binance', early, late)
    with closing(warm.source_data.sql_bars_cache.sl3base):
        expected = warm.OHLCV('btcusdt', '1d', early, early)
    total = attempts(tape)
    wide = lti.Indicators('binance', early, late)
    with closing(wide.source_data.sql_bars_cache.sl3base) as db:
        seed_start(wide, 'binance', 'btcusdt', None, 86400000, ms(late), ms(utc_clock.value))
        assert wide.OHLCV('btcusdt', '1d', early, early) == expected
        assert db.execute('SELECT first_time FROM history_start').fetchall() == []
    assert attempts(tape) == total


def test_fixed_local_week_with_no_possible_complete_period(binance_wire, utc_clock):
    wednesday = '2024-02-07'
    utc_clock.value = '2024-02-27T13:00'
    tape = binance_wire
    tape.put('spot', 'BTCUSDT', '1d', [candle(wednesday)])
    online = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base):
        assert_bounds(online.history_bounds('btcusdt', '1d'), 'known', wednesday, wednesday)
    total = attempts(tape)
    for stop, status in [('2024-02-11', 'empty'), ('2024-02-18', 'unknown')]:
        local = lti.Indicators('binance', '2024-02-05', stop, cache_only=True)
        with closing(local.source_data.sql_bars_cache.sl3base):
            assert_bounds(local.history_bounds('btcusdt', '1w'), status)
    assert attempts(tape) == total


def test_invalid_low_neither_proves_an_edge_nor_retracts_a_start(binance_wire, utc_clock):
    early, late = '2024-02-01', '2024-02-03'
    tape = binance_wire
    utc_clock.value = '2024-02-20T12:15'
    bogus = candle(early)
    bogus[3] = -1
    tape.put('spot', 'BTCUSDT', '1d', [bogus])
    warm = lti.Indicators('binance', early, early)
    with closing(warm.source_data.sql_bars_cache.sl3base):
        assert_bounds(warm.history_bounds('btcusdt', '1d'), 'unknown')
        np.testing.assert_array_equal(warm.OHLCV('btcusdt', '1d').low, [-1])
    local = lti.Indicators('binance', early, early, cache_only=True)
    total = attempts(tape)
    with closing(local.source_data.sql_bars_cache.sl3base):
        assert_bounds(local.history_bounds('btcusdt', '1d'), 'unknown')
        np.testing.assert_array_equal(local.OHLCV('btcusdt', '1d').low, [-1])
    assert attempts(tape) == total

    tape.put('spot', 'BTCUSDT', '1d', [candle(late, 0)])
    online = lti.Indicators('binance')
    with closing(online.source_data.sql_bars_cache.sl3base):
        assert_bounds(online.history_bounds('btcusdt', '1d', refresh=True), 'known', late, late)
        assert_bounds(online.history_bounds('btcusdt', '1d', cache_only=True), 'partial', late)


@pytest.mark.parametrize('period,start,begin,now,last,closed', [
    ('1w', '2024-02-05', '2024-02-07', '2024-02-20T12:15', '2024-02-20', [49, 49]),
    ('1M', '2024-02-01', '2024-02-07', '2024-04-03T12:15', '2024-04-03', [203, 217]),
])
@pytest.mark.parametrize('include_current', [False, True])
def test_warm_live_aggregate_uses_whole_first_period(
        binance_wire, utc_clock, period, start, begin, now, last, closed, include_current):
    tape = binance_wire
    days = np.arange(np.datetime64(start, 'D'), np.datetime64(last, 'D') + np.timedelta64(1, 'D'))
    rows = [candle(day) for day in days]
    for i, row in enumerate(rows):
        row[1:5] = [100 + i, 104 + i, 98 + i, 102 + i]
    tape.put('spot', 'BTCUSDT', '1d', rows)

    utc_clock.value = now
    online = lti.Indicators('binance', begin, with_incomplete_bar=include_current)
    with closing(online.source_data.sql_bars_cache.sl3base):
        ordinary = online.OHLCV('btcusdt', period)
        np.testing.assert_array_equal(ordinary.volume[:2], closed)

    if include_current:
        # A live current day normally has no SQLite row. Warm the same day after it closes.
        utc_clock.value = '2024-04-15T12:15'
        writer = lti.Indicators('binance', last, last)
        with closing(writer.source_data.sql_bars_cache.sl3base):
            writer.OHLCV('btcusdt', '1d')
        utc_clock.value = now

    total = attempts(tape)
    local = lti.Indicators('binance', begin, cache_only=True, with_incomplete_bar=include_current)
    with closing(local.source_data.sql_bars_cache.sl3base) as db:
        out = local.OHLCV('btcusdt', period)
        for field in ('time', 'open', 'high', 'low', 'close', 'volume'):
            np.testing.assert_array_equal(out.data[field], ordinary.data[field])

        day = ms(start) // 86400000
        db.execute('DELETE FROM quote_origins WHERE day = ?', (day,))
        db.execute('DELETE FROM quotes WHERE day = ?', (day,))
    partial = lti.Indicators('binance', begin, cache_only=True, with_incomplete_bar=include_current)
    with closing(partial.source_data.sql_bars_cache.sl3base):
        with pytest.raises(lti.LTIExceptionCacheMiss) as exc:
            partial.OHLCV('btcusdt', period)
        assert exc.value.details.reason == 'cache_miss'
    assert attempts(tape) == total


def test_parameterized_module_does_not_read_or_write_shared_series(utc_clock, lti_environment):
    from types import ModuleType
    from support.source import LocalSource

    now, day = '2024-02-20T12:15', '2024-02-01'
    utc_clock.value = now
    tape = LocalSource([{('asset', '1d'): [candle(day)]}, {('asset', '1d'): []}])
    source = ModuleType('vendor.adapter')
    initializations = []

    def get_source(config, name, params):
        market = (params or {}).get('market')
        initializations.append(market)
        tape.select(int(market == 'B'))
        return tape

    source.get_source = get_source
    db_path = lti_environment.work / 'module.db'
    for params in ({'market': 'A', 'secret': 'private-fixture-key'}, None):
        pool = lti.Indicators(source, day, day, exchange_params=params, quotation_database=str(db_path))
        with closing(pool.source_data.sql_bars_cache.sl3base) as db:
            np.testing.assert_array_equal(pool.OHLCV('asset', '1d').close, [102])
            assert db.execute('SELECT source, symbol FROM quotes JOIN series USING (series_id)').fetchall() == (
                [] if params else [('vendor.adapter', 'asset')])
    assert b'private-fixture-key' not in db_path.read_bytes()
    assert initializations == ['A', None] and len(tape.requests) == 2

    local = lti.Indicators(source, day, day, exchange_params={'market': 'B'}, cache_only=True,
                           quotation_database=str(db_path))
    with closing(local.source_data.sql_bars_cache.sl3base):
        assert_bounds(local.history_bounds('asset', '1d'), 'unknown')
        with pytest.raises(lti.LTIExceptionCacheMiss):
            local.OHLCV('asset', '1d')
    assert initializations == ['A', None] and len(tape.requests) == 2
