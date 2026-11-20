"""Counterexamples independently identified in the first TASK-019 review."""

import gc
import io
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import patch

import numpy as np
import pytest

import live_trading_indicators as lti

from .assertions import assert_bounds
from .wire import candle


def test_bybit_preserves_exact_right_witness(ccxt_wire, utc_clock):
    tape = ccxt_wire['bybit']
    rows = [candle(f'2024-02-02T0{i}') for i in range(3)]
    tape.put('spot', 'BTCUSDT', '1h', rows)

    def truncated(query, data):
        if query.start == rows[0][0] and query.limit == 1:
            return []
        if query.start == rows[2][0]:
            return [rows[2]]
        if query.limit > 1:
            return [rows[1], rows[0]]
        if query.start is None:
            return [rows[1]]

    tape.response_override = truncated
    pool = lti.Indicators('ccxt.bybit', '2024-02-02T00', '2024-02-02T02')
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known',
                  '2024-02-02T00', '2024-02-02T02')
    assert len(tape.queries) <= 16


@pytest.mark.parametrize('source,symbol', [('binance', 'btcusdt'), ('ccxt.binance', 'BTC/USDT')])
def test_binance_checks_truncated_global_right(binance_wire, ccxt_wire, utc_clock, source, symbol):
    utc_clock.value = '2024-04-01T12:30'
    tape = binance_wire if source == 'binance' else ccxt_wire['binance']
    first, last = candle('2024-02-01'), candle('2024-04-01T11')
    tape.put('spot', 'BTCUSDT', '1h', [first, last])

    def stale(query, rows):
        if query.start is None and query.end == last[0]:
            return [first]

    tape.response_override = stale
    pool = lti.Indicators(source)
    assert_bounds(pool.history_bounds(symbol, '1h'), 'unknown')
    assert any(q.start == first[0] + 3_600_000 for q in tape.queries)
    tape.response_override = None
    assert_bounds(pool.history_bounds(symbol, '1h'), 'known',
                  '2024-02-01', '2024-04-01T11')


@pytest.mark.parametrize('timeframe,first,last', [
    ('1M', '2024-03-01', '2024-03-01'),
    ('1w', '2024-03-04', '2024-03-25'),
])
def test_global_flex_matches_complete_historical_aggregates(
    binance_wire, utc_clock, timeframe, first, last,
):
    utc_clock.value = '2024-04-01T12:30'
    days = np.arange(np.datetime64('2024-02-28'), np.datetime64('2024-04-01'))
    binance_wire.put('spot', 'BTCUSDT', '1d', [candle(day) for day in days])
    pool = lti.Indicators('binance', restore_empty_bars=False)
    assert_bounds(pool.history_bounds('btcusdt', timeframe), 'known', first, last)
    out = pool.OHLCV('btcusdt', timeframe, '2024-02-28', '2024-03-31')
    assert out.time[0] == np.datetime64(first, 'ms')
    assert out.time[-1] == np.datetime64(last, 'ms')
    assert np.isfinite(out.open).all()


@pytest.mark.parametrize('values', [
    [100, 90, 110, 102, -1], [100, 104, 98, 102, -1],
    [105, 104, 98, 102, 7], [100, 104, 103, 102, 7],
    [0, 104, 0, 102, 7], [100, 104, -1, 102, 7],
])
def test_invalid_raw_candle_does_not_prove_bounds(binance_wire, utc_clock, values):
    row = candle('2024-02-01T00')
    row[1:] = values
    binance_wire.put('spot', 'BTCUSDT', '1h', [row])
    pool = lti.Indicators('binance', '2024-02-01T00', '2024-02-01T00')
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'unknown')


def test_real_zero_volume_candle_still_proves_bounds(binance_wire, utc_clock):
    binance_wire.put('spot', 'BTCUSDT', '1h', [candle('2024-02-01T00', 0)])
    pool = lti.Indicators('binance', '2024-02-01T00', '2024-02-01T00')
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'known', '2024-02-01', '2024-02-01')


def test_binance_unmapped_http_error_preserves_body(binance_wire, monkeypatch):
    body = b'{"code":-1120,"msg":"Invalid interval."}'
    error = HTTPError('https://fixture/', 400, 'Bad Request', {}, io.BytesIO(body))

    def reject(*args, **kwargs):
        raise error

    monkeypatch.setattr('urllib.request.urlopen', reject)
    pool = lti.Indicators('binance', '2024-02-01', '2024-02-29')
    with pytest.raises(HTTPError) as caught:
        pool.history_bounds('btcusdt', '10m')
    assert caught.value is error
    assert (error.code, error.reason) == (400, 'Bad Request')
    assert error.read() == body


def test_generic_ccxt_does_not_close_ohlcv_session(ccxt_wire, utc_clock):
    ccxt_wire['bitget'].put('spot', 'BTCUSDT', '1h', [candle('2024-02-01T00')])
    pool = lti.Indicators('ccxt.bitget', '2024-02-01T00', '2024-02-01T00')
    session = pool.source_data.online_source.exchange.session
    with patch.object(session, 'close', wraps=session.close) as close:
        assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'known',
                      '2024-02-01', '2024-02-01')
        gc.collect()
        assert close.call_count == 0
    assert pool.source_data.online_source.exchange.session is session
    assert len(pool.OHLCV('BTC/USDT', '1h')) == 1


@pytest.mark.parametrize('result', [
    SimpleNamespace(status='empty', first_available_time=np.datetime64('2024-01'), last_available_time=None),
    SimpleNamespace(status='unknown', first_available_time=None),
    SimpleNamespace(status='known', first_available_time=None, last_available_time=None),
    SimpleNamespace(status='known', first_available_time=np.datetime64('2024-02-01', 'D'),
                    last_available_time=np.datetime64('2024-02-01', 'D')),
])
def test_adapter_result_is_validated(binance_wire, monkeypatch, result):
    pool = lti.Indicators('binance', '2024-02-01T00', '2024-02-01T00')
    monkeypatch.setattr(pool.source_data.online_source, 'history_bounds', lambda *a, **k: result)
    assert_bounds(pool.history_bounds('btcusdt', '1h'), 'unknown')
