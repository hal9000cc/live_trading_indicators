"""Public counterexamples from the second independent TASK-019 review."""

import numpy as np
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from .wire import candle


@pytest.mark.parametrize('tail_available', [True, False])
def test_bybit_proven_left_leaves_budget_for_49_hour_tail(ccxt_wire, utc_clock, tail_available):
    tape = ccxt_wire['bybit']
    first = np.datetime64('2024-02-01T00', 'h')
    rows = [candle(first + np.timedelta64(hour, 'h')) for hour in range(49)]
    tape.put('spot', 'BTCUSDT', '1h', rows)
    left, right = rows[0][0], rows[-1][0]
    cutoff = right + 3_599_999

    def clipped(query, data):
        if query.limit == 1 and query.start == right:
            return []
        if query.limit == 2 and query.start == left and query.end == cutoff:
            return rows[-3:-1][::-1]
        if not tail_available and query.start == right:
            return []

    tape.response_override = clipped
    result = lti.Indicators('ccxt.bybit', '2024-02-01T00', '2024-02-03T00',
                            exchange_params={'limit': 2}).history_bounds('BTC/USDT', '1h')
    if tail_available:
        assert_bounds(result, 'known', '2024-02-01T00', '2024-02-03T00')
    else:
        assert_bounds(result, 'unknown')
    assert any(q.start == right and q.limit == 2 for q in tape.queries)
    assert len(tape.queries) <= 4


def test_bybit_checks_unproven_tail_instead_of_repeating_clipped_latest(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-02T0{hour}') for hour in range(3)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def clipped(query, data):
        if query.start is None or query.end - query.start >= 3 * 3_600_000:
            return [row for row in reversed(data[:-1])
                    if (query.start or 0) <= row[0] <= query.end][:query.limit]

    tape.response_override = clipped
    pool = lti.Indicators('ccxt.bybit', '2024-02-02T00', '2024-02-02T03')
    # The remaining empty suffix is not an independent proof of absence.
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert any(q.start == rows[2][0] and q.limit > 1 for q in tape.queries)
    assert len(tape.queries) <= 16
    tape.queries.clear()
    exact = lti.Indicators('ccxt.bybit', '2024-02-02T02', '2024-02-02T02')
    assert_bounds(exact.history_bounds('BTC/USDT', '1h'), 'known',
                  '2024-02-02T02', '2024-02-02T02')


def test_bybit_global_keeps_native_right_witness_from_left_search(ccxt_wire, utc_clock):
    utc_clock.value = '1970-01-01T03:30'
    tape = ccxt_wire['bybit']
    rows = [candle(f'1970-01-01T0{hour}') for hour in range(3)]
    tape.put('spot', 'BTCUSDT', '1h', rows)
    tape.put('spot', 'BTCUSDT', '1M', [rows[0]])

    def stale(query, data):
        if query.start is None:
            return [rows[0]]

    tape.response_override = stale
    assert_bounds(lti.Indicators('ccxt.bybit').history_bounds('BTC/USDT', '1h'),
                  'known', '1970-01-01T00', '1970-01-01T02')
    assert len(tape.queries) <= 16


@pytest.mark.parametrize('omitted', ['left', 'right'])
def test_bybit_combines_exact_endpoints_across_pages(ccxt_wire, utc_clock, omitted):
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-02T0{hour}') for hour in range(3)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def clipped(query, data):
        missing = rows[0] if omitted == 'left' else rows[2]
        if query.limit == 1 and query.start == missing[0]:
            return []
        if query.limit > 1:
            return [row for row in reversed(data) if row != rows[0]
                    and query.start <= row[0] <= query.end]

    tape.response_override = clipped
    # For omitted=left, the reverse page never proves the left edge: unknown.
    # For omitted=right, 00 is in the first exact page and 02 in the next page.
    result = lti.Indicators('ccxt.bybit', '2024-02-02T00', '2024-02-02T02').history_bounds('BTC/USDT', '1h')
    if omitted == 'left':
        assert_bounds(result, 'unknown')
    else:
        assert_bounds(result, 'known', '2024-02-02T00', '2024-02-02T02')
    assert len(tape.queries) <= 16


def test_bybit_tail_can_confirm_the_exact_upper_edge(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-02T0{hour}') for hour in range(4)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def clipped(query, data):
        if query.limit == 1 and query.start == rows[3][0]:
            return []
        if query.start == rows[0][0] and query.limit > 1:
            return rows[1::-1]

    tape.response_override = clipped
    assert_bounds(lti.Indicators('ccxt.bybit', '2024-02-02T00', '2024-02-02T03')
                  .history_bounds('BTC/USDT', '1h'), 'known', '2024-02-02T00', '2024-02-02T03')
    assert any(q.start == rows[2][0] for q in tape.queries)
    assert len(tape.queries) <= 16


def test_bybit_monthly_witness_does_not_prove_an_hourly_edge(ccxt_wire, utc_clock):
    utc_clock.value = '1970-01-01T03:30'
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1M', [candle('1970-01-01')])
    tape.put('spot', 'BTCUSDT', '1h', [candle('1970-01-01T01')])
    assert_bounds(lti.Indicators('ccxt.bybit').history_bounds('BTC/USDT', '1h'), 'unknown')
    assert len(tape.queries) <= 16


def test_bybit_original_reverse_fixture_with_empty_tail_is_unknown(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-01T0{hour}') for hour in range(9)]
    tape.put('spot', 'BTCUSDT', '1h', rows)
    result = lti.Indicators('ccxt.bybit', '2024-02-01T00', '2024-02-01T09',
                            exchange_params={'limit': 2}).history_bounds('BTC/USDT', '1h')
    assert_bounds(result, 'unknown')
    assert any(q.start == rows[-1][0] + 3_600_000 for q in tape.queries)
    assert len(tape.queries) <= 16
