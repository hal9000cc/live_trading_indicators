"""Generic history-bound point probes against real CCXT and local wire models.

TASK-114 replaced the route-modelled probe: an unambiguous request trusts the
normalized ``fetch_ohlcv`` result of any CCXT exchange with the method, so the
wire window belongs to CCXT itself, built from since, limit and the caller's
own params. LTI no longer writes fabricated edges, allowlists routes or
re-checks raw bodies; the candle rules in ``Probe`` decide every witness.
Insufficient, shifted or out-of-window answers must stay unknown, hidden
market discovery must count against the exchange.fetch budget, and the
specialized Binance/Bybit spot strategies must keep their own routes.
"""

import copy
from contextlib import closing
from pathlib import Path
import sqlite3

import ccxt
import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.instrument import Instrument

from adapters.test_pagination_http import (
    CandleHTTP, HOUR, PAST_DAY, bitget_spot, candle_rows, install_market,
    kraken_ohlc, midnight_ms, recent_day,
)

from .assertions import assert_bounds
from .wire import candle, ms

BITGET_CANDLES = '/api/v2/spot/market/candles'
BITGET_HISTORY = '/api/v2/spot/market/history-candles'


def recording_transport(respond, budget):
    # Local stand-in for the exchange HTTP boundary, modelled after the
    # pagination suite's CandleHTTP. The transcript is kept in a closure so
    # the generic bounds path, which deep-copies the mounted session into its
    # own transport, still reports every request it sends from its clone.
    log = []

    class Recording(CandleHTTP):
        def send(self, request, **kwargs):
            response = super().send(request, **kwargs)
            log.append((id(self), *self.calls[-1]))
            return response

    return Recording(respond, budget=budget), log


def candle_probes(log):
    return [(path, query, sender) for sender, _host, path, query in log
            if path in (BITGET_CANDLES, BITGET_HISTORY)]


def bitget_pool(day, first_hour, last_hour, params=None):
    day_text = str(np.datetime64(day, 'D'))
    return lti.Indicators('ccxt.bitget', f'{day_text}T{first_hour:002d}:00',
                          f'{day_text}T{last_hour:002d}:00', exchange_params=params)


def assert_ccxt_windows(probes, openings):
    # CCXT anchors the Bitget reply itself: startTime is the probe opening and
    # the recent endpoint carries the derived inclusive endTime. The exact
    # value is CCXT's own derivation, not a window LTI fabricated.
    assert [(path, int(query['limit'])) for path, query, _ in probes] == \
        [(BITGET_CANDLES, 1)] * len(openings), probes
    assert [int(query['startTime']) for _, query, _ in probes] == openings, probes
    for (_, query, _), opening in zip(probes, openings, strict=True):
        assert opening < int(query['endTime']) <= opening + HOUR, query


def test_bitget_two_markers_prove_bounds_on_ccxt_wire_window(monkeypatch, utc_clock):
    # Bitget spot, one small market, two hourly candles opened 00:00 and
    # 02:00 eight days before the fixed clock. The request window [00:00, 02:00] asks for the
    # openings exactly at both interval edges. Each probe carries CCXT's own
    # derived window, so no LTI route model or fabricated bound takes part.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    utc_clock.value = '2026-12-16T15:00:00'
    monkeypatch.setattr(ccxt.Exchange, 'milliseconds', staticmethod(lambda: ms(utc_clock.value)))
    day = np.datetime64('2026-12-08', 'D')
    raw = candle_rows(day, (0, 2))
    transport, log = recording_transport(bitget_spot(raw), budget=10)
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    session = source.exchange.session
    options_before = copy.deepcopy(source.exchange.options)

    cache = pool.source_data.sql_bars_cache
    assert cache.sl3base.execute('SELECT count(*) FROM quotes').fetchone() == (0,)
    instrument = Instrument('ccxt.bitget', 'ETH/USDT', 'ETHUSDT')
    bounds = pool.history_bounds('ETH/USDT', '1h')
    assert cache.sl3base.execute('SELECT count(*) FROM quotes').fetchone() == (0,)
    assert cache.sl3base.execute('SELECT count(*) FROM history_start').fetchone() == (0,)
    assert cache.read_symbol_alias(instrument.source, '', instrument.symbol) == (
        (instrument.symbol, instrument.market_id),)
    probes = candle_probes(log)
    assert_bounds(bounds, 'known', f'{day}T00:00', f'{day}T02:00')
    assert_ccxt_windows(probes, [midnight_ms(day), midnight_ms(day) + 2 * HOUR])

    # The probe ran entirely on a transport cloned from the mounted session:
    # the shared transcript shows a second adapter instance while the
    # original session object stays mounted and unclosed.
    original_id = id(transport)
    assert len(log) == len(probes), log
    assert {sender for _p, _q, sender in probes} != {original_id}
    assert source.exchange.session is session
    assert source.exchange.options == options_before

    # Ordinary loading of the same window over the same raw rows must agree
    # with the proven bounds, and it runs on the original transport. The 01:00
    # gap inside the window is restored empty by the OHLCV rules, so only the
    # proven edges have candles.
    day_text = str(np.datetime64(day, 'D'))
    out = pool.OHLCV('ETH/USDT', '1h', f'{day_text}T00:00', f'{day_text}T02:00')
    stamps = out.time.astype('datetime64[ms]').astype('int64')
    window = np.flatnonzero((stamps >= midnight_ms(day))
                            & (stamps <= midnight_ms(day) + 2 * HOUR))
    assert stamps[window][0] == raw[0][0] and stamps[window][-1] == raw[-1][0]
    assert out.close[window[0]] == float(raw[0][4]) and out.close[window[-1]] == float(raw[-1][4])
    assert int(bounds.first_available_time.astype('datetime64[ms]').astype('int64')) == \
        stamps[window][0]
    assert int(bounds.last_available_time.astype('datetime64[ms]').astype('int64')) == \
        stamps[window][-1]
    ordinary = candle_probes(log[len(probes):])
    assert ordinary and {sender for _p, _q, sender in ordinary} == {original_id}, log

    database = Path(cache.database_file).resolve()
    with closing(sqlite3.connect(f'{database.as_uri()}?mode=ro', uri=True)) as reader:
        assert reader.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        stored = reader.execute('SELECT source, symbol, market_id, day FROM quotes JOIN series USING (series_id)')
        assert stored.fetchall() == [
            ('ccxt.bitget', 'ETH/USDT', 'ETHUSDT', int(day.astype('int64'))),
        ]
    readback = cache.load_day(instrument, lti.Timeframe.t1h, day)
    slots = np.searchsorted(readback.time, bounds.first_available_time), np.searchsorted(
        readback.time, bounds.last_available_time)
    assert list(readback.close[list(slots)]) == [float(raw[0][4]), float(raw[-1][4])]
    assert len(log) == len(probes) + len(ordinary)
    print(f'Bitget known {bounds.first_available_time} through {bounds.last_available_time}; '
          f'fetch bounds={len(probes)}, OHLCV={len(ordinary)}, SQLite readback=2')


def test_bitget_right_aligned_neighbour_never_fakes_known(monkeypatch):
    # begin == end on a dense series: CCXT's derived window reaches the next
    # opening and the endpoint answers that neighbour. The candle rule rejects
    # the out-of-window row, so a dense right-aligned route stays honestly
    # unknown instead of confirming the requested opening.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(4))
    transport, log = recording_transport(bitget_spot(raw), budget=8)
    pool = bitget_pool(day, 1, 1)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    bounds = pool.history_bounds('ETH/USDT', '1h')
    assert_bounds(bounds, 'unknown')
    probes = candle_probes(log)
    assert len(probes) == 1 and int(probes[0][1]['startTime']) == midnight_ms(day) + HOUR


def test_single_opening_window_proves_itself_on_a_first_n_route(monkeypatch):
    # Kraken's first-N route anchors the page at since, so the exact opening
    # is proven even with neighbours on both sides of the window.
    monkeypatch.setattr(ccxt.kraken, 'enableRateLimit', False)
    raw = candle_rows(PAST_DAY, range(4))
    transport, log = recording_transport(kraken_ohlc('XETHZUSD', raw), budget=8)
    pool = lti.Indicators('ccxt.kraken', '2024-01-01T01:00', '2024-01-01T01:00')
    install_market(pool, 'ETH/USD', 'XETHZUSD', 'spot', transport)
    bounds = pool.history_bounds('ETH/USD', '1h')
    assert_bounds(bounds, 'known', '2024-01-01T01:00', '2024-01-01T01:00')
    assert len([1 for _s, _h, path, _q in log if path == '/0/public/OHLC']) == 1


def test_bitget_history_point_probes_agree_with_ordinary_loading(monkeypatch):
    # The exclusive history endpoint over old candle labels. The same raw
    # rows and window serve both the probes and an ordinary walk.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    raw = candle_rows(PAST_DAY, range(4))
    transport, log = recording_transport(bitget_spot(raw), budget=8)
    pool = bitget_pool(PAST_DAY, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    bounds = pool.history_bounds('ETH/USDT', '1h')
    assert_bounds(bounds, 'known', '2024-01-01T00:00', '2024-01-01T02:00')

    probes = candle_probes(log)
    assert [(path, int(query['limit'])) for path, query, _ in probes] == \
        [(BITGET_HISTORY, 1)] * len(probes), probes
    for (_, query, _), opening in zip(probes,
                                      [midnight_ms(PAST_DAY), midnight_ms(PAST_DAY) + 2 * HOUR],
                                      strict=True):
        # CCXT still derives the inclusive-looking endTime itself; the history
        # endpoint serves only openings strictly before it.
        assert opening < int(query['endTime']) <= opening + HOUR, query

    out = pool.OHLCV('ETH/USDT', '1h', '2024-01-01T00:00', '2024-01-01T02:00')
    stamps = out.time.astype('datetime64[ms]').astype('int64')
    window = np.flatnonzero((stamps >= midnight_ms(PAST_DAY))
                            & (stamps <= midnight_ms(PAST_DAY) + 2 * HOUR))
    assert list(stamps[window]) == [row[0] for row in raw[:3]]


@pytest.mark.parametrize('fault', [
    # The right edge of the window has no opening, although the left one does.
    'right_missing',
    # The left edge of the window has no opening.
    'left_missing',
    # The whole window is beyond every available opening: an empty page must
    # not become an empty proof.
    'far_window',
    # The server answers with the opening right of the requested edge.
    'shifted_reply',
])
def test_bitget_recent_unproven_edges_stay_unknown(monkeypatch, fault):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    if fault == 'right_missing':
        raw, first_hour, last_hour = candle_rows(day, range(3)), 0, 3
    elif fault == 'left_missing':
        raw, first_hour, last_hour = candle_rows(day, range(1, 4)), 0, 2
    elif fault == 'far_window':
        raw, first_hour, last_hour = candle_rows(day, range(4)), 10, 12
    else:
        raw, first_hour, last_hour = candle_rows(day, range(4)), 0, 2

    respond = bitget_spot(raw)
    if fault == 'shifted_reply':
        def respond(path, query):
            if path == BITGET_CANDLES:
                later = [row for row in raw if row[0] > int(query['endTime'])][:1]
                if later:
                    return {'code': '00000', 'msg': 'success', 'requestTime': int(query['endTime']),
                            'data': [[*map(str, later[0]), '17000', '17000']]}
            return bitget_spot(raw)(path, query)

    transport, log = recording_transport(respond, budget=8)
    pool = bitget_pool(day, first_hour, last_hour)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    result = pool.history_bounds('ETH/USDT', '1h')
    assert result.status == 'unknown', result
    probes = candle_probes(log)
    assert 0 < len(probes) <= 2, probes


def test_bitget_missing_market_symbol_is_visible_and_sends_no_probe(monkeypatch):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    transport, log = recording_transport(bitget_spot(candle_rows(day, range(4))), budget=8)
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    session = source.exchange.session
    with pytest.raises(ccxt.BadSymbol):
        pool.history_bounds('MISSING/USDT', '1h')
    assert candle_probes(log) == []
    assert source.exchange.session is session
    # The market failure must not leave the original session unusable.
    assert pool.OHLCV('ETH/USDT', '1h', f'{day}T00:00', f'{day}T01:00') is not None


def test_bitget_transport_error_is_not_swallowed_as_unknown(monkeypatch):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(4))
    from requests.exceptions import ConnectTimeout

    failed = []

    def fail_once(path, query):
        # The first candle probe raises; later requests, including the
        # original transport after the clone's error cleanup, are served.
        if path in (BITGET_CANDLES, BITGET_HISTORY) and not failed:
            failed.append(path)
            raise ConnectTimeout('offline bounds transport fixture')
        return bitget_spot(raw)(path, query)

    transport, log = recording_transport(fail_once, budget=8)
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    session = source.exchange.session
    with pytest.raises(ccxt.RequestTimeout):
        pool.history_bounds('ETH/USDT', '1h')
    # The failed request is visible as an exception, never as a proof; the
    # original transport stays usable after the clone's error cleanup.
    assert source.exchange.session is session
    assert pool.OHLCV('ETH/USDT', '1h', f'{day}T00:00', f'{day}T01:00') is not None


def test_bitget_without_begin_never_probes_and_stays_unknown(monkeypatch):
    # Existing proof rules: a window without a left edge proves nothing for
    # the generic route; no candle request may go out.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    transport, log = recording_transport(bitget_spot(candle_rows(day, range(4))), budget=8)
    pool = lti.Indicators('ccxt.bitget')
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert candle_probes(log) == []


def test_kraken_first_n_probe_keeps_the_left_anchored_wire(monkeypatch):
    # The Kraken wire carries pair, interval and since only. A point probe on
    # this route must stay first-N: LTI adds no right-edge key and no option
    # flags, because that would claim a served window the endpoint does not
    # have. Trust means CCXT's own request construction answers the probe.
    monkeypatch.setattr(ccxt.kraken, 'enableRateLimit', False)
    raw = candle_rows(PAST_DAY, range(4))
    transport, log = recording_transport(kraken_ohlc('XETHZUSD', raw), budget=8)
    pool = lti.Indicators('ccxt.kraken', '2024-01-01T00:00', '2024-01-01T02:00')
    install_market(pool, 'ETH/USD', 'XETHZUSD', 'spot', transport)
    bounds = pool.history_bounds('ETH/USD', '1h')
    assert_bounds(bounds, 'known', '2024-01-01T00:00', '2024-01-01T02:00')
    requests = [query for _s, _h, path, query in log if path == '/0/public/OHLC']
    assert len(requests) == 2, requests
    for query in requests:
        assert set(query) == {'pair', 'interval', 'since'}, query
        assert query['pair'] == 'XETHZUSD' and query['interval'] == '60', query
    assert sorted(int(query['since']) for query in requests) == \
        [midnight_ms(PAST_DAY) // 1000 - 3600,
         (midnight_ms(PAST_DAY) + 2 * HOUR) // 1000 - 3600], requests


def test_hidden_market_discovery_consumes_the_exchange_fetch_budget(monkeypatch):
    # A generic clone that has to discover markets itself pays for every
    # hidden CCXT fetch out of the same budget: the option contract survey
    # fans out per underlying and must stop at the limit with an unknown
    # result, without any further request starting.
    from live_trading_indicators.datasources.history_bounds import BUDGET

    monkeypatch.setattr(ccxt.gate, 'enableRateLimit', False)

    def discovery(path, query):
        if path == '/api/v4/spot/currencies':
            return {}
        if path == '/api/v4/options/underlyings':
            return [{'name': f'U{i}_USDT'} for i in range(2 * BUDGET)]
        if path == '/api/v4/options/contracts':
            return []
        raise AssertionError(f'unexpected local request {path}')

    transport, log = recording_transport(discovery, budget=BUDGET + 2)
    pool = lti.Indicators('ccxt.gate', '2024-01-01', '2024-01-02')
    source = pool.source_data.online_source
    source.exchange.session.mount('https://', transport)
    original_id = id(transport)
    source.exchange.options['fetchMarkets'] = {'types': ['option']}
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert len(log) == BUDGET, log
    assert all(path in ('/api/v4/spot/currencies', '/api/v4/options/underlyings',
                        '/api/v4/options/contracts') for _s, _h, path, _q in log), log
    # Every discovery request went out on the cloned transport, never the
    # mounted original one; the exhausted budget stops requests for that call.
    assert all(sender != original_id for sender, _h, _p, _q in log), log

    # Each bounds query starts from its own fresh budget: a repeat pays for
    # at most one more budget of discovery and never grows unbounded.
    count = len(log)
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert len(log) - count <= BUDGET, log


def test_user_pagination_params_never_widen_the_point_probe(monkeypatch):
    # A user request for the delegated paginator stays CCXT's business: each
    # probe is answered by one request per probe and the paginator control
    # keys never reach the wire. The witness is judged only by the candle
    # rules on the normalized rows CCXT hands back.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(4))
    params = {'paginate': True, 'paginationCalls': 2}
    transport, log = recording_transport(bitget_spot(raw), budget=10)
    pool = bitget_pool(day, 0, 2, params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    bounds = pool.history_bounds('ETH/USDT', '1h')
    assert_bounds(bounds, 'known', f'{day}T00:00', f'{day}T02:00')
    probes = candle_probes(log)
    assert len(probes) == 2, probes
    for _path, query, _sender in probes:
        assert 'paginate' not in query and 'paginationCalls' not in query, query
    assert source.exchange_params == params


def test_binance_spot_bounds_keep_the_specialized_global_left(ccxt_wire, utc_clock):
    # Binance spot bounds use the dedicated strategy, not the generic probe:
    # a flex window without a begin edge proves the global left through an
    # epoch-anchored request the generic exact probe can never issue.
    utc_clock.value = '2024-02-01T03:30'
    tape = ccxt_wire['binance']
    tape.put('spot', 'BTCUSDT', '1h', [
        candle('2024-02-01T00:00'), candle('2024-02-01T01:00'), candle('2024-02-01T02:00'),
    ])
    pool = lti.Indicators('ccxt.binance')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known',
                  '2024-02-01T00:00', '2024-02-01T02:00')
    assert any(q.start == 0 for q in tape.queries), tape.queries
    assert all(q.market == 'spot' for q in tape.queries)


def test_bybit_spot_bounds_keep_the_reverse_witness_walk(ccxt_wire, utc_clock):
    # Bybit spot bounds stay on the specialized reverse walk: an empty exact
    # left probe must not destroy a window whose left edge is reachable
    # through backward pages, while a generic exact-only probe would fail.
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-01T0{i}:00') for i in range(3)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def truncated(query, data):
        if query.start == ms('2024-02-01T00:00') and query.limit == 1:
            return []

    tape.response_override = truncated
    pool = lti.Indicators('ccxt.bybit', '2024-02-01T00:00', '2024-02-01T02:00')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known',
                  '2024-02-01T00:00', '2024-02-01T02:00')
    assert all(q.market == 'spot' for q in tape.queries)
    assert len(tape.queries) <= 16


def test_stock_price_rejection_survives_the_excluded_edge(monkeypatch):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    start = midnight_ms(day)
    raw = candle_rows(day, range(3))

    def stock_candles(path, query):
        assert path == '/api/v3/market/candles'
        return {'code': '00000', 'msg': 'success', 'data': [
            [*map(str, raw[0]), '0', '0'],
        ]}

    transport, log = recording_transport(stock_candles, budget=4)
    params = {'price': 'mark', 'until': start - 1}
    pool = bitget_pool(day, 0, 2, params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    exchange = source.exchange
    exchange.market('ETH/USDT')['stock'] = True
    options_before = copy.deepcopy(exchange.options)
    session_before = exchange.session

    with pytest.raises(ccxt.BadRequest) as direct:
        exchange.fetch_ohlcv('ETH/USDT', '1h', start, 1, params)
    from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

    with pytest.raises(LTIExceptionBadParameterValue, match='until.*LTI time_end'):
        pool.history_bounds('ETH/USDT', '1h')
    assert source.exchange_params == params
    del source.exchange_params['until']
    for _ in range(2):
        with pytest.raises(ccxt.BadRequest) as bounded:
            pool.history_bounds('ETH/USDT', '1h')
        assert str(bounded.value) == str(direct.value)
        assert not log
    assert exchange.session is session_before
    assert exchange.options == options_before
    rows = exchange.fetch_ohlcv('ETH/USDT', '1h', start, 1)
    assert [row[0] for row in rows] == [start]
    assert len(log) == 1 and log[0][0] == id(transport)


@pytest.mark.parametrize('credentials', [False, True])
def test_reserved_until_preserves_client_state(monkeypatch, credentials):
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    start = midnight_ms(day)
    params = {'until': start - 1}

    def respond(path, query):
        if path == '/api/v3/account/settings':
            assert credentials
            return {'code': '00000', 'msg': 'success', 'data': {}}
        assert path in (BITGET_CANDLES, BITGET_HISTORY, '/api/v3/market/candles',
                        '/api/v3/market/history-candles')
        assert int(query['endTime']) == start - 1
        return {'code': '00000', 'msg': 'success', 'data': []}

    transport, log = recording_transport(respond, budget=8)
    pool = bitget_pool(day, 0, 2, params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    exchange = source.exchange
    exchange.market('ETH/USDT')['stock'] = True
    if credentials:
        exchange.apiKey, exchange.secret, exchange.password = 'local-key', 'local-secret', 'local-pass'
    saved_credentials = (exchange.apiKey, exchange.secret, exchange.password)
    options = copy.deepcopy(exchange.options)
    session = exchange.session

    from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

    for _ in range(2):
        with pytest.raises(LTIExceptionBadParameterValue, match='until.*LTI time_end'):
            pool.history_bounds('ETH/USDT', '1h')
        assert exchange.options == options and exchange.session is session
        assert session.get_adapter('https://api.bitget.com') is transport
        assert source.exchange_params == params
        assert (exchange.apiKey, exchange.secret, exchange.password) == saved_credentials
    assert not log


@pytest.mark.parametrize('params,default_paginate', [
    ({}, None), ({'exclude_current_candle': 'true'}, None), ({}, 'auto'),
])
def test_bitstamp_keeps_its_paginator_and_series_params_neutral(monkeypatch, params, default_paginate):
    monkeypatch.setattr(ccxt.bitstamp, 'enableRateLimit', False)
    day = recent_day()
    rows = candle_rows(day, range(4))

    def respond(path, query):
        assert path == '/api/v2/ohlc/ethusd/'
        selected = [row for row in rows if int(query['start']) <= row[0] // 1000 <= int(query['end'])]
        return {'data': {'pair': 'ETH/USD', 'ohlc': [
            dict(zip(('timestamp', 'open', 'high', 'low', 'close', 'volume'),
                     map(str, (row[0] // 1000, *row[1:])), strict=True))
            for row in selected[:int(query['limit'])]]}}

    transport, log = recording_transport(respond, budget=2)
    pool = lti.Indicators('ccxt.bitstamp', f'{day}T00:00', f'{day}T02:00', exchange_params=params or None)
    install_market(pool, 'ETH/USD', 'ethusd', 'spot', transport)
    source = pool.source_data.online_source
    if default_paginate is not None:
        source.exchange.options.setdefault('fetchOHLCV', {})['defaultPaginate'] = default_paginate
    options = copy.deepcopy(source.exchange.options)

    assert_bounds(pool.history_bounds('ETH/USD', '1h'), 'known', f'{day}T00:00', f'{day}T02:00')
    assert len(log) == 2
    for (_, _, _, query), row in zip(log, (rows[0], rows[2]), strict=True):
        assert set(query) == {'step', 'start', 'end', 'limit'} | params.keys()
        assert query['step'] == '3600' and query['limit'] == '1'
        assert int(query['start']) == row[0] // 1000
        assert all(query[key] == value for key, value in params.items())
    assert source.exchange_params == params and source.exchange.options == options


@pytest.mark.parametrize('price,columns', [(None, 0), ('mark', 5), ('mark', 6), ('index', 5), ('index', 6)])
def test_generic_bybit_error_and_price_candle_volume(monkeypatch, price, columns):
    monkeypatch.setattr(ccxt.bybit, 'enableRateLimit', False)
    first, last = '2024-02-05T06:00', '2024-02-06T05:00'
    symbol = 'BTC/USDT:USDT'

    def respond(path, query):
        assert query['symbol'] == 'BTCUSDT' and query['category'] == 'linear'
        if price is None:
            assert path == '/v5/market/kline'
            return {'retCode': 10001, 'retMsg': 'Parameter error', 'result': {}}
        assert path == f'/v5/market/{price}-price-kline'
        row = candle(np.datetime64(int(query['start']), 'ms'), volume=0)
        return {'retCode': 0, 'retMsg': 'OK',
                'result': {'category': 'linear', 'symbol': 'BTCUSDT', 'list': [list(map(str, row[:columns]))]}}

    params = {'price': price} if price else {}
    transport, log = recording_transport(respond, budget=2)
    pool = lti.Indicators('ccxt.bybit', first, last, exchange_params=params)
    install_market(pool, symbol, 'BTCUSDT', 'linear', transport)
    source = pool.source_data.online_source
    session = source.exchange.session
    if price is None:
        with pytest.raises(ccxt.BadRequest, match='10001') as error:
            pool.history_bounds(symbol, '1h')
        assert type(error.value) is ccxt.BadRequest
        assert len(log) == 1
    else:
        status = 'known' if columns == 6 else 'unknown'
        assert_bounds(pool.history_bounds(symbol, '1h'), status, *((first, last) if status == 'known' else ()))
        assert [int(query['start']) for _, _, _, query in log] == [ms(first), ms(last)]
    assert source.exchange.session is session and source.exchange_params == params
    assert all(sender != id(transport) for sender, _, _, _ in log)


@pytest.mark.parametrize('params,status', [
    ({}, 'known'), ({'type': '1hour'}, 'conflict'), ({'type': '30min'}, 'conflict'),
])
def test_real_kucoin_bounded_edges_and_timeframe_selector(monkeypatch, params, status):
    monkeypatch.setattr(ccxt.kucoin, 'enableRateLimit', False)
    first, last = '2024-02-05T06:00', '2024-02-06T05:00'

    def respond(path, query):
        assert path == '/api/v1/market/candles'
        opening = int(query['startAt'])
        return {'code': '200000', 'data': [[str(opening), '100', '102', '104', '98', '0', '0']]}

    transport, log = recording_transport(respond, budget=2)
    pool = lti.Indicators('ccxt.kucoin', first, last, exchange_params=params)
    install_market(pool, 'BTC/USDT', 'BTC-USDT', 'spot', transport)
    if status == 'conflict':
        from live_trading_indicators.exceptions import LTIExceptionBadParameterValue
        with pytest.raises(LTIExceptionBadParameterValue, match='type.*LTI timeframe'):
            pool.history_bounds('BTC/USDT', '1h')
        assert not log
    else:
        assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', first, last)
        assert [query['type'] for _, _, _, query in log] == ['1hour', '1hour']
