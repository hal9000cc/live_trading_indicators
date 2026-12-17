"""The HISTORY_CAPABILITIES table and the dispatch it drives (TASK-114).

The table is a maintained declaration: ordinary ``history_bounds`` calls never
probe the network to discover per-market behavior, the SQLite cache stores
only proven left edges, and the global search follows exactly what the entry
says. A missing entry keeps the global start unproven while bounded windows
stay provable, and mutating the declared selection order changes the shape of
the issued queries without any other code knowing the exchange.
"""

import copy

import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.ccxt_capabilities import (
    HISTORY_CAPABILITIES, HistoryCapabilities, SelectionOrder,
)

from .assertions import assert_bounds
from .wire import candle

FIRST = '2024-02-05T06:00'
MIDDLE = '2024-02-05T07:00'
RIGHT = '2024-02-06T05:00'
OBSERVED = '2024-02-06T06:30'


@pytest.fixture
def bybit_rows(ccxt_wire, utc_clock):
    utc_clock.value = OBSERVED
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', [candle(FIRST), candle(MIDDLE), candle(RIGHT)])
    return tape


def test_table_shape_and_declared_orders():
    assert HISTORY_CAPABILITIES.keys() == {('binance', 'spot'), ('bybit', 'spot')}
    for key, capabilities in HISTORY_CAPABILITIES.items():
        assert isinstance(key, tuple) and all(isinstance(word, str) for word in key)
        assert isinstance(capabilities, HistoryCapabilities)
        assert isinstance(capabilities.full_range, bool)
        assert isinstance(capabilities.order, SelectionOrder)
    assert HISTORY_CAPABILITIES[('binance', 'spot')].order is SelectionOrder.FORWARD
    assert HISTORY_CAPABILITIES[('bybit', 'spot')].order is SelectionOrder.BACKWARD
    assert all(entry.full_range for entry in HISTORY_CAPABILITIES.values())


def test_declaration_is_frozen_and_survives_bounds_calls(bybit_rows):
    before = copy.deepcopy(dict(HISTORY_CAPABILITIES))
    with pytest.raises(AttributeError):
        HISTORY_CAPABILITIES[('bybit', 'spot')].full_range = False
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    assert HISTORY_CAPABILITIES == before


def test_missing_bybit_entry_keeps_global_unknown_but_bounded_provable(bybit_rows,
                                                                       monkeypatch):
    monkeypatch.delitem(HISTORY_CAPABILITIES, ('bybit', 'spot'))
    assert_bounds(lti.Indicators('ccxt.bybit').history_bounds('BTC/USDT', '1h'), 'unknown')
    # The global search is refused before the first candle request.
    assert bybit_rows.queries == [], bybit_rows.queries

    bounded = lti.Indicators('ccxt.bybit', FIRST, RIGHT)
    assert_bounds(bounded.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)


def test_missing_binance_entry_keeps_global_unknown_but_bounded_provable(ccxt_wire,
                                                                         utc_clock,
                                                                         monkeypatch):
    utc_clock.value = OBSERVED
    tape = ccxt_wire['binance']
    tape.put('spot', 'BTCUSDT', '1h', [candle(FIRST), candle(MIDDLE), candle(RIGHT)])
    monkeypatch.delitem(HISTORY_CAPABILITIES, ('binance', 'spot'))
    assert_bounds(lti.Indicators('ccxt.binance').history_bounds('BTC/USDT', '1h'),
                  'unknown')
    assert tape.queries == [], tape.queries

    bounded = lti.Indicators('ccxt.binance', FIRST, RIGHT)
    assert_bounds(bounded.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)


def test_unknown_exchange_market_has_no_declaration_and_no_probing():
    # Keys other than the maintained pairs answer None: the caller must treat
    # the global start as unproven rather than assume a shape.
    assert HISTORY_CAPABILITIES.get(('mexc', 'spot')) is None
    assert HISTORY_CAPABILITIES.get(('binance', 'linear')) is None


def test_declaration_drives_the_global_query_shape(bybit_rows, monkeypatch):
    # Declaring the forward order for the backward Bybit endpoint switches
    # the search to the forward algorithm: an epoch-anchored open-ended page
    # takes part, and the backward full-prefix proof never runs. The answer
    # stays honestly unknown because the forward assumptions do not hold.
    monkeypatch.setitem(HISTORY_CAPABILITIES, ('bybit', 'spot'),
                        HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD))
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    # The forward algorithm asks the epoch-anchored open-ended page directly,
    # a request shape the backward binary search never produces.
    assert any(q.start == 0 and q.end is None for q in bybit_rows.queries), bybit_rows.queries


def test_declared_order_is_the_only_shape_the_bounds_call_uses(bybit_rows):
    # The default backward declaration never issues the forward open-ended
    # epoch page, and everything runs on the requested source timeframe.
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    assert not any(q.end is None and q.start == 0 for q in bybit_rows.queries), \
        bybit_rows.queries
    assert all(q.timeframe == '1h' and q.market == 'spot' for q in bybit_rows.queries)


def test_bounds_calls_never_write_anything_to_disk(bybit_rows, tmp_path, monkeypatch):
    # The declared capabilities are code, not persistent state: a global
    # proof stores only the in-memory left edge and creates no database file.
    monkeypatch.chdir(tmp_path)
    pool = lti.Indicators('ccxt.bybit')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('full_range', [False, True])
@pytest.mark.parametrize('order', list(SelectionOrder))
def test_declaration_applies_to_generic_market_without_sharing_with_swap(
        ccxt_wire, utc_clock, monkeypatch, full_range, order):
    from .wire import ms

    utc_clock.value = OBSERVED
    tape = ccxt_wire['bitget']
    rows = [candle(FIRST), candle(MIDDLE), candle(RIGHT)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def range_page(query, data):
        if query.market != 'spot' or query.start is None or query.end is None:
            return None
        available = [row for row in data if query.start <= row[0] <= query.end]
        return sorted(available, key=lambda row: row[0], reverse=order == SelectionOrder.BACKWARD)[:query.limit]

    tape.response_override = range_page
    monkeypatch.setitem(HISTORY_CAPABILITIES, ('bitget', 'spot'), HistoryCapabilities(full_range, order))
    # Keep real metadata resolution and the exchange.fetch seam. This local
    # model supplies a unified range method for both markets.
    import ccxt

    def normalized(client, symbol, timeframe, since=None, limit=None, params=None):
        market = client.market(symbol)
        from .wire import Query
        return tape.page(Query(market['type'], market['id'], timeframe,
                               since, params.get('until'), limit))

    monkeypatch.setattr(ccxt.bitget, 'fetch_ohlcv', normalized)
    pool = lti.Indicators('ccxt.bitget')
    assert_bounds(pool.history_bounds('BTC/USDT:USDT', '1h'), 'unknown')
    assert tape.queries == []
    if full_range:
        assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known', FIRST, RIGHT)
        assert {query.market for query in tape.queries} == {'spot'}
        assert any(query.end == ms(FIRST) - 1 for query in tape.queries) == (order is SelectionOrder.BACKWARD)
    else:
        assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
        assert tape.queries == []


def test_market_overrides_use_exchange_defaults_without_a_catalogue(monkeypatch):
    from contextlib import closing

    import ccxt

    from live_trading_indicators.datasources import ccxt_capabilities as properties

    with closing(ccxt.binance()) as client:
        assert client.markets is None
        common = properties.market_properties((client.id, None))
        spot = properties.market_properties((client.id, 'spot'))
        swap = properties.market_properties((client.id, 'swap'))
        assert common.window is spot.window is swap.window
        assert common.page_size == spot.page_size == swap.page_size == 1000
        assert spot.spot_history is not None
        assert common.spot_history is swap.spot_history is None
        assert common.history is swap.history is None

        # A market can disable an inherited flag without losing other properties.
        monkeypatch.setitem(properties._MARKETS[client.id, None], 'utc_spot_history', True)
        monkeypatch.setitem(properties._MARKETS, (client.id, 'swap'), {'utc_spot_history': False})
        assert properties.market_properties((client.id, 'future')).utc_spot_history is True
        override = properties.market_properties((client.id, 'swap'))
        assert override.utc_spot_history is False
        assert override.window is common.window

    unknown = properties.market_properties(('mexc', 'spot'))
    assert unknown.page_size == 500
    assert unknown.window is unknown.spot_history is unknown.history is None


def test_measured_updates_leave_manual_properties_intact(monkeypatch):
    from dataclasses import replace

    from live_trading_indicators.datasources.ccxt_capabilities import market_properties

    key = 'bybit', 'spot'
    original = market_properties(key)
    updated = HistoryCapabilities(False, SelectionOrder.FORWARD)
    monkeypatch.setitem(HISTORY_CAPABILITIES, key, updated)
    assert market_properties(key) == replace(original, history=updated)
    monkeypatch.delitem(HISTORY_CAPABILITIES, key)
    assert market_properties(key) == replace(original, history=None)
    assert key not in HISTORY_CAPABILITIES
