"""CCXT discovery and the first candle use the same request budget."""

from contextlib import ExitStack, closing

import ccxt
import numpy as np
import pytest
import requests

import live_trading_indicators as lti

from .test_budget import make_tape
from .wire import candle


@pytest.mark.parametrize('fault_mode', ['once', 'always', 'then-candle'])
def test_alias_catalogue_and_first_candle_share_retry_budget(
        tmp_path, ccxt_wire, utc_clock, monkeypatch, fault_mode):
    tape = ccxt_wire['bybit']
    start, end = '2024-02-01T13:00', '2024-02-01T13:00:59.999'
    tape.put('spot', 'BTCUSDT', '1h', [candle('2024-02-01T00:00'), candle(start, 0)])
    catalogue, kline = '/v5/market/instruments-info', '/v5/market/kline'
    catalog_fault = requests.ConnectTimeout('catalogue unavailable')
    candle_fault = requests.ConnectTimeout('candle unavailable')
    wire, raised = [], []
    load = ccxt.bybit.fetch_markets

    def load_markets(exchange, *args, **kwargs):
        exchange.publicGetV5MarketInstrumentsInfo({'category': 'spot'})
        return [market for market in load(exchange, *args, **kwargs) if market['spot']]

    monkeypatch.setattr(ccxt.bybit, 'fetch_markets', load_markets)
    with ExitStack() as stack:
        pool = lti.Indicators('ccxt.bybit', quotation_database=str(tmp_path / 'retry.sqlite'),
                              request_trys=2, request_retry_delay=0)
        exchange = stack.enter_context(closing(pool.source_data.online_source.exchange))
        connection = stack.enter_context(closing(pool.source_data.sql_bars_cache.sl3base))
        original = exchange.session.get_adapter('https://api.bybit.com')
        fetch = exchange.fetch

        def record(*args, **kwargs):
            try:
                return fetch(*args, **kwargs)
            except ccxt.RequestTimeout as error:
                raised.append(error)
                raise

        def respond(path, query):
            wire.append(path)
            assert not connection.in_transaction
            if len(wire) == 1 or (path == catalogue and fault_mode == 'always'):
                assert path == catalogue
                raise catalog_fault
            if path == kline and fault_mode == 'then-candle':
                raise candle_fault
            return 200, None, original.respond(path, query)

        monkeypatch.setattr(exchange, 'fetch', record)
        exchange.session.mount('https://', make_tape(respond, lambda event: None))
        if fault_mode == 'once':
            out = pool.OHLCV('BTCUSDT', '1h', start, end)
            assert out.close.tolist() == [102] and out.volume.tolist() == [0]
            assert wire[:2] == [catalogue, catalogue] and set(wire[2:]) == {kline}
        else:
            with pytest.raises(ccxt.RequestTimeout) as failure:
                pool.OHLCV('BTCUSDT', '1h', start, end)
            assert failure.value is raised[-1] and len(raised) == 2
            assert failure.value.__cause__ is (catalog_fault if fault_mode == 'always' else candle_fault)
            assert wire == ([catalogue, catalogue] if fault_mode == 'always' else [catalogue, catalogue, kline])
            details = failure.value.details
            assert details.reason == 'read_failed'
            assert (details.requested_start, details.requested_end) == tuple(
                np.datetime64(value, 'ms') for value in (start, end))
            assert not connection.execute('SELECT * FROM quotes').fetchall()
