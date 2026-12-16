"""The Bybit Spot global start of API-available history (TASK-114).

The approved rule: a valid candle opening T on the requested source timeframe
starts the API-available history when one correct successful survey of the
whole scale from the beginning of timestamps strictly up to T returns an
empty list. The binary search runs on the source timeframe inside the
formula budget, never on coarse monthly buckets; an empty single point inside
a trading gap excludes nothing, and the right edge is confirmed separately.
Boundaries belong to the candles reachable through the API at check time: a
correctly empty survey cannot distinguish absent from unreleased quotes.
"""

import numpy as np
import pytest

import ccxt
import live_trading_indicators as lti

from live_trading_indicators.timeframe import Timeframe

from .assertions import assert_bounds
from .wire import candle, ms

FIRST = '2024-02-05T06:00'
MIDDLE = '2024-02-05T07:00'
RIGHT = '2024-02-06T05:00'
OBSERVED = '2024-02-06T06:30'


def rows_with_earlier(earlier=None):
    rows = [candle(FIRST), candle(MIDDLE), candle(RIGHT)]
    if earlier is not None:
        rows = [candle(earlier)] + rows
    return rows


def bybit_global_pool(ccxt_wire, utc_clock, rows=None):
    utc_clock.value = OBSERVED
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', list(rows if rows is not None else rows_with_earlier()))
    return lti.Indicators('ccxt.bybit'), tape


def test_bybit_global_first_bar_inside_month_is_known(ccxt_wire, utc_clock):
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    # The proof surveyed the whole scale strictly below T once, on the hourly
    # source timeframe, and never consulted a monthly bucket.
    assert any(q.start == 0 and q.end == ms(FIRST) - 1 and q.timeframe == '1h'
               for q in tape.queries), tape.queries
    assert all(q.timeframe == '1h' for q in tape.queries), tape.queries
    # The right edge went through its own observation beyond the prefix proof.
    assert any(q.start is None and q.end is not None for q in tape.queries), tape.queries


def test_bybit_global_earlier_candle_in_gap_wins(ccxt_wire, utc_clock):
    # An empty single point inside the trading gap does not exclude the past:
    # the binary search keeps any range whose survey returned a candle.
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock,
                                   rows_with_earlier('2022-01-01T07:00'))
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', '2022-01-01T07:00', RIGHT)
    assert any(q.start == 0 and q.end == ms('2022-01-01T07:00') - 1 for q in tape.queries)


def test_bybit_global_truncated_retention_proves_the_visible_start(ccxt_wire, utc_clock):
    # Re-evaluated on purpose (TASK-114): an API whose candles start at a
    # retention edge answers every query honestly for what it can serve. One
    # correct empty survey of the whole scale below the visible candle starts
    # the API-available history there; a boundary cannot distinguish absent
    # from unreleased quotes. The search never consults a monthly bucket.
    tape = ccxt_wire['bybit']
    earlier = candle('2022-01-01T07:00')
    right = candle(RIGHT)
    tape.put('spot', 'BTCUSDT', '1h', [earlier, candle(FIRST), candle(MIDDLE), right])
    tape.put('spot', 'BTCUSDT', '1M', [candle('2022-01-01'), candle('2024-02-01')])

    def retention_cap(query, rows):
        # Only candles from the retention edge on exist on the wire.
        lower = max(ms('2024-02-01'), query.start or 0)
        return [row for row in rows if lower <= row[0]
                and (query.end is None or row[0] <= query.end)][::-1][:query.limit]

    tape.response_override = retention_cap
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    assert all(q.timeframe == '1h' for q in tape.queries), tape.queries
    # The empty full-scale survey below the visible opening was on the wire.
    assert any(q.start == 0 and q.end == ms(FIRST) - 1 for q in tape.queries), tape.queries


def test_bybit_global_empty_full_scale_has_no_candidate(ccxt_wire, utc_clock):
    # The Bybit start rule needs a candle as well as an empty preceding interval.
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock,
                                   [candle('2024-03-01T00:00'), candle('2024-03-01T01:00')])
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert pool.source_data.online_source._history_left._entries == {}


def test_bybit_global_pin_needs_the_candidate_candle(ccxt_wire, utc_clock):
    # If the survey of the exact candidate slot comes back empty, the
    # convergence proves nothing and no unconfirmed date is stored.
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())

    def pin_empty(query, data):
        if query.start == ms(FIRST) == query.end:
            return []

    tape.response_override = pin_empty
    utc_clock.value = OBSERVED
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert pool.source_data.online_source._history_left._entries == {}


def test_bybit_global_malformed_prefix_never_stores_a_date(ccxt_wire, utc_clock):
    # A prefix answer that is not a valid candle list (here: a broken OHLC
    # invariant) must not settle the start, now or on the next call.
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())

    def broken_prefix(query, data):
        if query.start == 0 and query.end == ms(FIRST) - 1:
            bad = candle('2023-01-01T00:00')
            bad[2] = 90  # high below open breaks the OHLC invariant
            return [bad]

    tape.response_override = broken_prefix
    utc_clock.value = OBSERVED
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert pool.source_data.online_source._history_left._entries == {}
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')


def test_bybit_global_exchange_error_is_visible(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())

    def broken(query, data):
        if query.end is not None and query.end < ms(FIRST):
            raise ccxt.ExchangeError('controlled bybit prefix failure')

    tape.response_override = broken
    utc_clock.value = OBSERVED
    pool = lti.Indicators('ccxt.bybit', request_trys=1)
    with pytest.raises(ccxt.ExchangeError, match='controlled bybit prefix failure'):
        pool.history_bounds('BTC/USDT', '1h')


def test_bybit_global_timeout_is_visible(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())

    def timeout(query, data):
        if query.end is not None and query.end < ms(FIRST):
            raise ccxt.RequestTimeout('controlled bybit prefix timeout')

    tape.response_override = timeout
    utc_clock.value = OBSERVED
    pool = lti.Indicators('ccxt.bybit', request_trys=1)
    with pytest.raises(ccxt.RequestTimeout, match='controlled bybit prefix timeout'):
        pool.history_bounds('BTC/USDT', '1h')


def test_bybit_global_right_edge_stays_separate(ccxt_wire, utc_clock):
    # The prefix proof succeeded but the rightmost survey and every suffix
    # page answer empty: the start alone must not produce a known range.
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', [candle(FIRST)])

    def no_tail(query, data):
        if query.start is None or (query.start is not None and query.start > ms(FIRST)):
            return []

    tape.response_override = no_tail
    utc_clock.value = OBSERVED
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')


def test_bybit_earlier_discovery_replaces_the_cached_floor(ccxt_wire, utc_clock):
    # After the proof, the exchange opens a 2022 candle and extends the right
    # edge to the next completed hour. Once the one-hour TTL releases the
    # entry, the repeat search re-proves the start from scratch.
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    cold = len(tape.queries)

    tape.queries.clear()
    utc_clock.value = '2024-02-06T06:55'
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    warm = len(tape.queries)
    assert 0 < warm < cold, (cold, warm)  # cached left edge, fresh right edge

    extended = rows_with_earlier('2022-01-01T07:00') + [candle('2024-02-06T06:00'),
                                                        candle('2024-02-06T07:00')]
    tape.put('spot', 'BTCUSDT', '1h', extended)
    utc_clock.value = '2024-02-06T08:05'
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', '2022-01-01T07:00',
                  '2024-02-06T07:00')


def test_bybit_bounded_query_refutes_the_seeded_floor(ccxt_wire, utc_clock):
    # A bounded window reaching behind a still-fresh cached start proves an
    # earlier candle; the find alone does not install a new first label, so
    # the search removes the disproved entry and answers without a false date.
    utc_clock.value = '2024-03-01T00:00'
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h',
             [candle('2022-01-01T07:00'), candle('2024-02-05T06:00')])
    pool = lti.Indicators('ccxt.bybit', '2022-01-01', '2024-02-29')
    source = pool.source_data.online_source
    key = ('bybit', 'spot', 'BTCUSDT', Timeframe.t1h, '60', Timeframe.t1h)
    source._history_left.put(key, np.datetime64('2024-03-01T00:00', 'ms'),
                             np.datetime64(FIRST, 'ms'))

    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert source._history_left._entries == {}
    assert any(q.start == ms('2022-01-01') and q.end == ms(FIRST) - 1
               for q in tape.queries), tape.queries

    result = source.history_bounds('BTC/USDT', Timeframe.t1h, None,
                                   np.datetime64(FIRST, 'ms'),
                                   observed_at=np.datetime64('2024-03-01T00:00', 'ms'),
                                   series=Timeframe.t1h)
    assert_bounds(result, 'known', '2022-01-01T07:00', FIRST)
    assert any(q.start == 0 and q.end == ms('2022-01-01T07:00') - 1 for q in tape.queries)


@pytest.mark.parametrize('raw_fault', ['wrong-symbol', 'missing-list', 'filtered-row', 'wrong-category'])
def test_bybit_invalid_prefix_response_cannot_prove_empty(ccxt_wire, utc_clock, monkeypatch, raw_fault):
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)
    exchange = pool.source_data.online_source.exchange
    request = exchange.publicGetV5MarketKline

    def prefix(args):
        response = request(args)
        if args.get('start') != 0 or args.get('end') != ms(FIRST) - 1:
            return response
        result = response['result']
        assert result['list'] == []
        if raw_fault == 'wrong-symbol':
            result['symbol'] = 'ETHUSDT'
        elif raw_fault == 'wrong-category':
            result['category'] = 'linear'
        elif raw_fault == 'missing-list':
            del result['list']
        else:
            result['list'] = [candle(FIRST)]
        return response

    monkeypatch.setattr(exchange, 'publicGetV5MarketKline', prefix)
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert any(q.start == 0 and q.end == ms(FIRST) - 1 for q in tape.queries)
    assert pool.source_data.online_source._history_left._entries == {}


def test_bybit_prefix_and_existing_right_witness_cannot_skip_native_right(ccxt_wire, utc_clock):
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)

    def inconsistent(query, rows):
        if query.start is None:  # Initial wide page sees RIGHT; the native right page does not.
            return []

    tape.response_override = inconsistent
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert pool.source_data.online_source._history_left._entries == {}
    assert any(q.start is None for q in tape.queries)


@pytest.mark.parametrize('redirect', ['keep', 'clip', 'duplicate', 'unobserved'])
def test_bybit_prefix_is_bound_to_the_effective_request(ccxt_wire, utc_clock, redirect):
    from urllib.parse import urlencode

    from .test_budget import make_tape

    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)
    exchange = pool.source_data.online_source.exchange
    events = []
    original = exchange.session.get_adapter('https://api.bybit.com')
    original_hooks = exchange.session.hooks['response']
    raw = exchange.publicGetV5MarketKline

    def missing_observation(params):
        if params.get('start') == 0 and params.get('end') == ms(FIRST) - 1:
            return {'retCode': 0, 'result': {'category': 'spot', 'symbol': 'BTCUSDT', 'list': []}}
        return raw(params)

    def respond(path, query):
        if (path == '/v5/market/kline' and query.get('end') == str(ms(FIRST) - 1)
                and query.get('start') == '0' and not any(event['status'] == 302 for event in events)):
            if redirect == 'duplicate':
                target = path + '?' + urlencode(query) + '&start=1'
            else:
                changed = {**query, 'start': ms('2024-01-01')} if redirect == 'clip' else query
                target = path + '?' + urlencode(list(reversed(list(changed.items()))))
            return 302, target, {}
        return 200, None, original.respond(path, query)

    if redirect == 'unobserved':
        exchange.publicGetV5MarketKline = missing_observation
    else:
        exchange.session.mount('https://', make_tape(respond, events.append))
    result = pool.history_bounds('BTC/USDT', '1h')
    cache = pool.source_data.online_source._history_left._entries
    if redirect == 'keep':
        assert_bounds(result, 'known', FIRST, RIGHT)
        assert cache
        prefix, effective, right = events[-3:]
        assert [event['status'] for event in (prefix, effective, right)] == [302, 200, 200]
        assert effective['query'] == prefix['query']
        assert 'start' not in right['query'] and right['query']['end'] == str(ms(RIGHT) + 3_599_999)
    else:
        assert_bounds(result, 'unknown')
        assert not cache
        assert not any(q.start is None for q in tape.queries)
    assert exchange.session.hooks['response'] is original_hooks


@pytest.mark.parametrize('failure', [False, True])
def test_plain_ohlcv_refutes_only_its_bybit_source_floor(ccxt_wire, utc_clock, tmp_path, failure):
    from adapters.test_pagination_http import FIELDS, assert_rows

    early = '2022-01-01T07:00'
    early_row = candle(early, 0)
    symbol = 'BTC/USDT'
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())
    pool = lti.Indicators('ccxt.bybit', quotation_database=str(tmp_path / 'with-floor.sqlite'))
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, RIGHT)
    source = pool.source_data.online_source
    cache = source._history_left._entries

    if not failure:
        tape.put('spot', 'ETHUSDT', '1h', [early_row])
        assert_rows(tuple(getattr(pool.OHLCV('ETH/USDT', '1h', early, early), name) for name in FIELDS),
                    [early_row])
        assert cache
        early_2h = '2022-01-01T06:00'
        tape.put('spot', 'BTCUSDT', '2h', [candle(early_2h)])
        out = pool.OHLCV(symbol, '2h', early_2h, early_2h)
        assert out.time.tolist() == [np.datetime64(early_2h, 'ms').item()]
        assert cache

    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier() + [early_row])
    if failure:
        def fail_after_row(query, rows):
            if query.start is not None and ms(early) < query.start < ms('2022-01-02T00:00'):
                raise ccxt.RequestTimeout('later OHLCV page')
            return None

        tape.response_override = fail_after_row
        with pytest.raises(ccxt.RequestTimeout, match='later OHLCV page'):
            pool.OHLCV(symbol, '1h', early, early)
        tape.response_override = None
    else:
        baseline = lti.Indicators('ccxt.bybit', quotation_database=str(tmp_path / 'baseline.sqlite'))
        n = len(tape.queries)
        expected = baseline.OHLCV(symbol, '1h', early, early)
        wire = tape.queries[n:]
        n = len(tape.queries)
        actual = pool.OHLCV(symbol, '1h', early, early)
        assert_rows(tuple(getattr(actual, name) for name in FIELDS), [early_row])
        assert actual == expected
        assert tape.queries[n:] == wire

    assert not cache
    n = len(tape.queries)
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', early, RIGHT)
    assert any(q.start == 0 and q.end == ms(early) - 1 for q in tape.queries[n:])
    assert tape.queries[-1].start is None and tape.queries[-1].end == ms(RIGHT) + 3_599_999

@pytest.mark.parametrize('bad_row', [False, True])
def test_synthetic_ohlcv_opening_is_not_a_bybit_source_witness(ccxt_wire, utc_clock, tmp_path, bad_row):
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', rows_with_earlier())
    pool = lti.Indicators('ccxt.bybit', quotation_database=str(tmp_path / 'filled.sqlite'))
    symbol = 'BTC/USDT'
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, RIGHT)

    previous = '2024-02-05T05:00'
    if bad_row:
        tape.put('spot', 'BTCUSDT', '1h', [candle(previous, -1), *rows_with_earlier()])
    out = pool.OHLCV(symbol, '1h', previous, FIRST)
    assert out.time[0] == np.datetime64(previous, 'ms')
    assert np.isnan(out.close[0]) and out.volume[0] == 0 and out.close[1] == 102
    tape.queries.clear()
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known', FIRST, RIGHT)
    assert len(tape.queries) == 1 and tape.queries[0].start is None


def test_bybit_spot_native_id_keeps_the_direct_prefix_after_catalog_lookup(ccxt_wire, utc_clock):
    pool, tape = bybit_global_pool(ccxt_wire, utc_clock)
    exchange = pool.source_data.online_source.exchange
    exchange.options['defaultType'] = 'spot'
    assert exchange.markets is None
    assert_bounds(pool.history_bounds('BTCUSDT', '1h'), 'known', FIRST, RIGHT)
    assert tape.metadata_queries == ['bybit']
    assert any(q.start == 0 and q.end == ms(FIRST) - 1 for q in tape.queries)
    assert tape.queries[-1].start is None and tape.queries[-1].end == ms(RIGHT) + 3_599_999
    assert exchange.markets is None
