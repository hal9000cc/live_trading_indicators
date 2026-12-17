import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from .wire import candle, ms


def hours(start, stop):
    return [candle(label) for label in np.arange(
        np.datetime64(start, 'h'), np.datetime64(stop, 'h'))]


@pytest.mark.parametrize('source,symbol', [
    ('binance', 'btcusdt'),
    ('ccxt.binance', 'BTC/USDT'),
    ('ccxt.bybit', 'BTC/USDT'),
])
def test_february_hourly_ends_on_leap_day(
    binance_wire, ccxt_wire, utc_clock, source, symbol,
):
    utc_clock.value = '2024-03-02T12:30'
    tape = binance_wire if source == 'binance' else ccxt_wire[source.split('.')[1]]
    tape.put('spot', 'BTCUSDT', '1h', hours('2024-01-31T22:00', '2024-03-01T03:00'))
    pool = lti.Indicators(source, '2024-02-01', '2024-02-29')
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known',
                  '2024-02-01T00:00', '2024-02-29T23:00')
    assert tape.queries
    assert all(q.market == 'spot' and q.timeframe == '1h' for q in tape.queries)


@pytest.mark.parametrize('fault', ['empty', 'ignored_since', 'capped'])
def test_generic_one_sided_evidence_keeps_public_ohlcv_working(
    ccxt_wire, utc_clock, fault,
):
    first, last = '2024-02-01T01:00', '2024-02-01T05:00'
    tape = ccxt_wire['bitget']
    tape.put('spot', 'BTCUSDT', '1h', hours(first, '2024-02-01T06:00'))

    def partial(query, rows):
        if fault == 'empty':
            return []
        if fault == 'ignored_since':
            return rows[:1]
        # A short page starts inside the window and leaves an unobserved prefix.
        return [rows[-1]]

    pool = lti.Indicators('ccxt.bitget', '2024-02-01T00:00', last,
                          restore_empty_bars=False)
    tape.response_override = partial
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert tape.queries
    tape.response_override = None
    out = pool.OHLCV('BTC/USDT', '1h')
    assert out.time[[1, -1]].tolist() == [
        np.datetime64(first, 'ms').item(), np.datetime64(last, 'ms').item()]
    np.testing.assert_array_equal(out.close, [np.nan, 102, 102, 102, 102, 102])


def test_generic_both_window_endpoints_prove_bounds_with_a_gap(ccxt_wire, utc_clock):
    first, last = '2024-02-01T00:00', '2024-02-01T02:00'
    ccxt_wire['bitget'].put('spot', 'BTCUSDT', '1h', [candle(first, 0), candle(last)])
    pool = lti.Indicators('ccxt.bitget', first, last)
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, last)


def test_bybit_spot_wire_is_reverse_chronological(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    first, last = '2024-02-01T00:00', '2024-02-01T08:00'
    tape.put('spot', 'BTCUSDT', '1h', hours(first, '2024-02-01T09:00'))
    def missing_point(query, rows):
        if query.start == ms(first) and query.limit == 1:
            return []

    tape.response_override = missing_point
    # Both extreme labels exist. An empty exact-left probe requires reaching
    # that witness via multiple reverse pages, without an unverified tail.
    pool = lti.Indicators('ccxt.bybit', first, last,
                          exchange_params={'limit': 2})
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, last)
    pages = [q for q in tape.queries if q.limit == 2]
    assert len(pages) > 1
    assert all(a.end > b.end for a, b in zip(pages, pages[1:]))
    assert all(q.market == 'spot' for q in tape.queries)


@pytest.mark.parametrize('fault', ['empty_middle', 'stall', 'wide_cap', 'budget'])
def test_bybit_incomplete_reverse_search_is_unknown(ccxt_wire, utc_clock, fault):
    tape = ccxt_wire['bybit']
    start, stop = ms('2024-01-01T00:00'), ms('2024-02-02T00:00')
    data = hours('2024-01-01T03:00', '2024-02-02T00:00')
    tape.put('spot', 'BTCUSDT', '1h', data)
    newest = data[-1]

    def broken(query, rows):
        # Exact left-side probes are empty. That response alone proves neither
        # a globally empty interval nor a complete prefix.
        if query.end is not None and query.end < start + 3 * 3_600_000:
            return []
        if fault == 'stall':
            return [newest]
        if fault == 'wide_cap':
            if query.start is None or query.end is None or query.end - query.start > 3_600_000:
                return [newest]
        if fault == 'empty_middle' and query.end is not None and query.end < newest[0]:
            return []
        eligible = [row for row in rows if (query.start is None or row[0] >= query.start)
                    and (query.end is None or row[0] <= query.end)]
        return eligible[-1:]

    tape.response_override = broken
    pool = lti.Indicators('ccxt.bybit', '2024-01-01', '2024-02-01')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert 2 <= len(tape.queries) <= 16
    assert tape.queries[-1].end is None or tape.queries[-1].end < stop
    if fault == 'budget':
        # Every page advances by one hour with hundreds of hours still
        # unexamined, so only the documented fetch budget stops the search:
        # the market lookup and the candle pages share the same 16 units.
        assert len(tape.metadata_queries) == 1, tape.metadata_queries
        assert len(tape.queries) == 15
        assert tape.queries[-1].end > ms('2024-02-01T00:00')


@pytest.mark.parametrize('source,symbol', [('binance', 'btcusdt'), ('ccxt.binance', 'BTC/USDT')])
def test_binance_global_left_reused_right_is_live_and_left_refreshes(
    binance_wire, ccxt_wire, utc_clock, source, symbol,
):
    tape = binance_wire if source == 'binance' else ccxt_wire['binance']
    first, old_right = '2024-02-04T09:00', '2024-02-06T05:00'
    new_right = '2024-02-06T06:00'
    rows = [candle(first), candle(old_right)]
    tape.put('spot', 'BTCUSDT', '1h', rows)
    pool = lti.Indicators(source)
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', first, old_right)
    cold = len(tape.queries)
    assert cold >= 2

    rows.append(candle(new_right))
    utc_clock.value = '2024-02-06T07:15'
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', first, new_right)
    warm = len(tape.queries) - cold
    assert 0 < warm < cold

    fresh_first, fresh_right = '2024-02-05T07:00', '2026-02-06T06:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(fresh_first), candle(fresh_right)])
    utc_clock.value = '2026-02-06T07:15'
    before = len(tape.queries)
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', first, fresh_right)
    assert 0 < len(tape.queries) - before <= warm

    before = len(tape.queries)
    assert_bounds(pool.history_bounds(symbol, '1h', refresh=True), 'known', fresh_first, fresh_right)
    assert len(tape.queries) - before > warm


@pytest.mark.parametrize('source,symbol,derivative', [
    ('binance', 'btcusdt', 'um/btcusdt'),
    ('ccxt.binance', 'BTC/USDT', 'BTC/USDT:USDT'),
])
def test_verified_global_left_is_isolated_by_instrument_market_and_timeframe(
    binance_wire, ccxt_wire, utc_clock, source, symbol, derivative,
):
    tape = binance_wire if source == 'binance' else ccxt_wire['binance']
    tape.put('spot', 'BTCUSDT', '1h', [candle('2024-02-01T03:00'), candle('2024-02-06T05:00')])
    tape.put('spot', 'ETHUSDT', '1h', [candle('2024-02-03T07:00'), candle('2024-02-06T05:00')])
    tape.put('spot', 'BTCUSDT', '2h', [candle('2024-02-02T08:00'), candle('2024-02-06T04:00')])
    tape.put('linear', 'BTCUSDT', '1h', [candle('2024-02-04T05:00'), candle('2024-02-06T05:00')])
    pool = lti.Indicators(source)
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known',
                  '2024-02-01T03:00', '2024-02-06T05:00')
    second_symbol = 'ethusdt' if source == 'binance' else 'ETH/USDT'
    assert_bounds(pool.history_bounds(second_symbol, '1h'), 'known',
                  '2024-02-03T07:00', '2024-02-06T05:00')
    assert_bounds(pool.history_bounds(symbol, '2h'), 'known',
                  '2024-02-02T08:00', '2024-02-06T04:00')
    assert_bounds(pool.history_bounds(derivative, '1h'), 'unknown')

    fixed = lti.Indicators(source, '2024-02-04T05:00', '2024-02-06T05:00')
    assert_bounds(fixed.history_bounds(derivative, '1h'), 'known',
                  '2024-02-04T05:00', '2024-02-06T05:00')
    assert {q.market for q in tape.queries} == {'spot', 'linear'}


def test_direct_and_ccxt_sources_do_not_share_global_left(binance_wire, ccxt_wire, utc_clock):
    right = '2024-02-06T05:00'
    direct_first = '2024-02-01T01:00'
    ccxt_first = '2024-02-02T02:00'
    binance_wire.put('spot', 'BTCUSDT', '1h', [candle(direct_first), candle(right)])
    ccxt_wire['binance'].put('spot', 'BTCUSDT', '1h', [candle(ccxt_first), candle(right)])
    a = lti.Indicators('binance')
    b = lti.Indicators('ccxt.binance')
    assert_bounds(a.history_bounds('btcusdt', '1h'), 'known', direct_first, right)
    assert_bounds(b.history_bounds('BTC/USDT', '1h'), 'known', ccxt_first, right)


def test_ccxt_market_and_transport_errors_remain_visible(ccxt_wire):
    pool = lti.Indicators('ccxt.binance', request_trys=1)
    with pytest.raises(ccxt.BadSymbol, match='MISSING/USDT'):
        pool.history_bounds('MISSING/USDT', '1h')

    def outage(query, rows):
        raise ccxt.RequestTimeout('controlled CCXT timeout')

    tape = ccxt_wire['binance']
    tape.response_override = outage
    with pytest.raises(ccxt.RequestTimeout, match='controlled CCXT timeout'):
        pool.history_bounds('BTC/USDT', '1h')
    assert len(tape.queries) == 1


def test_generic_nan_row_cannot_prove_left_edge(ccxt_wire, utc_clock):
    first, last = '2024-02-01T00:00', '2024-02-01T02:00'
    phantom = candle(first, 0)
    phantom[1:5] = ['NaN'] * 4
    ccxt_wire['bitget'].put('spot', 'BTCUSDT', '1h', [
        phantom, candle('2024-02-01T01:00'), candle(last),
    ])
    pool = lti.Indicators('ccxt.bitget', first, last)
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')


def test_ccxt_trade_and_mark_candles_are_distinct(ccxt_wire, utc_clock):
    tape = ccxt_wire['binance']
    first, last = '2024-02-01T00:00', '2024-02-01T04:00'
    tape.put('linear', 'BTCUSDT', '1h', [candle(first), candle(last)])
    tape.put('linear', 'BTCUSDT', '1h', [candle(last)], series='mark')
    trade = lti.Indicators('ccxt.binance', first, last)
    mark = lti.Indicators('ccxt.binance', first, last, exchange_params={'price': 'mark'})
    assert_bounds(trade.history_bounds('BTC/USDT:USDT', '1h'), 'known', first, last)
    assert_bounds(mark.history_bounds('BTC/USDT:USDT', '1h'), 'unknown')
    assert {q.series for q in tape.queries} == {'trade', 'mark'}


@pytest.mark.parametrize('fault', ['empty', 'past_end'])
def test_binance_unverified_empty_or_out_of_window_response_is_unknown(
    binance_wire, utc_clock, fault,
):
    begin, end = '2024-02-01T00:00', '2024-02-01T06:00'
    first, later = candle('2024-02-01T01:00'), candle('2024-02-01T08:00')
    binance_wire.put('spot', 'BTCUSDT', '1h', [first, later])

    def broken(query, rows):
        if fault == 'empty':
            return []
        if query.end is None:
            return [first]
        return [later]  # The wire endTime is demonstrably ignored.

    binance_wire.response_override = broken
    pool = lti.Indicators('binance', begin, end)
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'unknown')
    assert binance_wire.queries


def test_bybit_global_epoch_witness_is_verified_and_cached(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    # The first observed hourly candle touches the Unix-time lower bound.
    # A later monthly bucket alone could never prove this first hourly label.
    first, old_last, new_last = '1970-01-01T00:00', '1970-05-01T07:00', '1970-05-01T08:00'
    utc_clock.value = '1970-05-01T08:55'
    hourly = [candle(first), candle('1970-01-01T01:00', 0), candle(old_last)]
    tape.put('spot', 'BTCUSDT', '1h', hourly)
    tape.put('spot', 'BTCUSDT', '1M', [candle(day) for day in (
        '1970-01-01', '1970-02-01', '1970-03-01', '1970-04-01', '1970-05-01',
    )])
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, old_last)
    first_probe = list(tape.queries)
    assert any(q.timeframe == '1h' and q.start == 0 for q in first_probe)

    hourly.append(candle(new_last))
    utc_clock.value = '1970-05-01T09:10'
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, new_last)
    repeat = tape.queries[len(first_probe):]
    assert 0 < len(repeat) < len(first_probe)
    assert all(q.timeframe == '1h' for q in repeat)


def test_bybit_declared_window_cap_cannot_prove_the_global_prefix(ccxt_wire, utc_clock, monkeypatch):
    from live_trading_indicators.datasources.ccxt_capabilities import (
        HISTORY_CAPABILITIES, HistoryCapabilities, SelectionOrder,
    )

    utc_clock.value = '2024-02-06T06:30'
    tape = ccxt_wire['bybit']
    first, last = '2024-02-05T06:00', '2024-02-06T05:00'
    tape.put('spot', 'BTCUSDT', '1h', [candle(first), candle(last)])
    monkeypatch.setitem(HISTORY_CAPABILITIES, ('bybit', 'spot'), HistoryCapabilities(False, SelectionOrder.BACKWARD))
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert tape.queries == []
    assert pool.source_data.sql_bars_cache.sl3base.execute('SELECT * FROM history_start').fetchall() == []

    monkeypatch.setitem(HISTORY_CAPABILITIES, ('bybit', 'spot'), HistoryCapabilities(True, SelectionOrder.BACKWARD))
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, last)
    assert any(q.start == 0 and q.end == ms(first) - 1 for q in tape.queries)


@pytest.mark.parametrize('source,symbol', [('binance', 'btcusdt'), ('ccxt.binance', 'BTC/USDT')])
@pytest.mark.parametrize('case,end,status', [
    ('prelisting', '2024-02-02T23:00', 'empty'),
    ('overlap', '2024-02-06T05:00', 'known'),
])
def test_warm_binance_spot_rechecks_the_right_edge_only(binance_wire, ccxt_wire, utc_clock, source,
                                                        symbol, case, end, status):
    first = '2024-02-04T09:00'
    tape = binance_wire if source == 'binance' else ccxt_wire['binance']
    tape.put('spot', 'BTCUSDT', '1h', [candle(first), candle('2024-02-06T05:00')])
    pool = lti.Indicators(source, '2024-02-01T00:00', end)
    expected = (first, end) if case == 'overlap' else ()
    assert_bounds(pool.history_bounds(symbol, '1h'), status, *expected)
    tape.queries.clear()
    assert_bounds(pool.history_bounds(symbol, '1h'), status, *expected)
    assert [(query.start, query.end) for query in tape.queries] == [(None, ms(end))]
