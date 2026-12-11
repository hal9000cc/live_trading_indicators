"""Generic history-bound point probes against real CCXT and local wire models.

The contract requires a generic probe that receives an interval edge to carry
that edge through the mechanism the concrete endpoint actually honours, using
the right-edge semantics verified for ordinary loading:

* the Bitget recent endpoint aligns a reply to the request `endTime` and
  counts an opening exactly at that bound into the page, so a probe of the
  opening at T must arrive with T <= endTime < T + timeframe;
* the Bitget history endpoint ignores `startTime` and serves only openings
  strictly before `endTime`, so the same probe must arrive with
  T < endTime <= T + timeframe;
* a first-N route whose wire has no derivable right edge (Kraken) keeps the
  left-anchored request; adding a fabricated bound would claim a served
  window the endpoint never reports.

Insufficient, shifted or out-of-window answers must stay unknown, hidden
market-discovery requests must count against the candle request budget, and
the specialized Binance/Bybit spot strategies must keep their own routes.
Every positive expectation is derived from the fixed raw candle rows and the
endpoint models shared with the pagination suite, never from adapter output.
"""

import copy

import ccxt
import numpy as np
import pytest
from requests.exceptions import ConnectTimeout

import live_trading_indicators as lti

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
    return lti.Indicators('ccxt.bitget', f'{day_text}T{first_hour:02d}:00',
                          f'{day_text}T{last_hour:02d}:00', exchange_params=params)


def assert_recent_probes(probes, openings):
    assert [(path, int(query['limit'])) for path, query, _ in probes] == \
        [(BITGET_CANDLES, 1)] * len(openings), probes
    assert [int(query['startTime']) for _, query, _ in probes] == openings, probes
    for (_, query, _), opening in zip(probes, openings, strict=True):
        # The recent endpoint is inclusive: the window must cover the probed
        # opening and must not reach the next one.
        assert opening <= int(query['endTime']) < opening + HOUR, query


def assert_history_probes(probes, openings):
    assert [(path, int(query['limit'])) for path, query, _ in probes] == \
        [(BITGET_HISTORY, 1)] * len(openings), probes
    for (_, query, _), opening in zip(probes, openings, strict=True):
        # The history endpoint is exclusive and ignores startTime.
        assert opening < int(query['endTime']) <= opening + HOUR, query


def test_bitget_recent_point_probes_use_the_endpoint_right_edge(monkeypatch):
    # Bitget spot, one small market, hourly candles opened 00:00-03:00 two
    # days ago. The request window [00:00, 02:00] asks for the openings
    # exactly at both interval edges. With the inclusive recent endpoint a
    # request whose right edge slipped to the next opening answers the wrong
    # candle reproducibly, so an ignored end_ms cannot pass this control.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(4))
    transport, log = recording_transport(bitget_spot(raw), budget=10)
    pool = bitget_pool(day, 0, 2)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    source = pool.source_data.online_source
    session = source.exchange.session
    options_before = copy.deepcopy(source.exchange.options)

    bounds = pool.history_bounds('ETH/USDT', '1h')
    probes = candle_probes(log)
    assert_bounds(bounds, 'known', f'{day}T00:00', f'{day}T02:00')
    assert_recent_probes(probes, [midnight_ms(day), midnight_ms(day) + 2 * HOUR])

    # The probe ran entirely on a transport cloned from the mounted session:
    # the shared transcript shows a second adapter instance while the
    # original session object stays mounted and unclosed.
    original_id = id(transport)
    assert len(log) == len(probes), log
    assert {sender for _p, _q, sender in probes} != {original_id}
    assert source.exchange.session is session
    assert source.exchange.options == options_before

    # Ordinary loading of the same window over the same raw rows must agree
    # with the proven bounds, and it runs on the original transport.
    day_text = str(np.datetime64(day, 'D'))
    out = pool.OHLCV('ETH/USDT', '1h', f'{day_text}T00:00', f'{day_text}T02:00')
    stamps = out.time.astype('datetime64[ms]').astype('int64')
    window = np.flatnonzero((stamps >= midnight_ms(day))
                            & (stamps <= midnight_ms(day) + 2 * HOUR))
    assert list(stamps[window]) == [row[0] for row in raw[:3]]
    np.testing.assert_array_equal(out.close[window], [float(row[4]) for row in raw[:3]])
    assert int(bounds.first_available_time.astype('datetime64[ms]').astype('int64')) == \
        stamps[window][0]
    assert int(bounds.last_available_time.astype('datetime64[ms]').astype('int64')) == \
        stamps[window][-1]
    ordinary = candle_probes(log[len(probes):])
    assert ordinary and {sender for _p, _q, sender in ordinary} == {original_id}, log


def test_bitget_recent_single_opening_window_proves_itself(monkeypatch):
    # begin == end: one point probe of 01:00 while 00:00 and 02:00 stay
    # available on the same endpoint.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(4))
    transport, log = recording_transport(bitget_spot(raw), budget=8)
    pool = bitget_pool(day, 1, 1)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', transport)
    bounds = pool.history_bounds('ETH/USDT', '1h')
    assert_bounds(bounds, 'known', f'{day}T01:00', f'{day}T01:00')
    assert_recent_probes(candle_probes(log), [midnight_ms(day) + HOUR])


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
    assert_history_probes(candle_probes(log),
                          [midnight_ms(PAST_DAY), midnight_ms(PAST_DAY) + 2 * HOUR])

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
    # this route must stay first-N: adding any right-edge key would claim a
    # served window the endpoint does not have.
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


def test_hidden_market_discovery_consumes_the_request_budget(monkeypatch):
    # A generic clone that has to discover markets itself pays for every
    # hidden CCXT request out of the same candle budget: the option contract
    # survey fans out per underlying and must stop at the budget with an
    # unknown result, without any further HTTP.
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

    transport, log = recording_transport(discovery, budget=BUDGET)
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
    # mounted original one; the exhausted budget stops HTTP for that call.
    assert all(sender != original_id for sender, _h, _p, _q in log), log

    # Each bounds query starts from its own fresh budget: a repeat pays for
    # at most one more budget of discovery and never grows unbounded.
    count = len(log)
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert len(log) - count <= BUDGET, log


def test_user_pagination_params_never_become_the_point_probe(monkeypatch):
    # A user request for the delegated paginator must not widen a point probe
    # into a paginator page: each probe stays a single limit=1 request and
    # the routing keys never reach the wire.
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
        assert int(query['limit']) == 1, query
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
