"""Public rejection of native candle selectors and route conflicts."""

import ccxt
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue

from adapters.test_pagination_http import (
    CandleHTTP, bitget_spot, candle_rows, install_market, recent_day,
)

from .assertions import assert_bounds
from .wire import candle


def bitget_gap_pool(params, monkeypatch):
    # Two hourly candles opened 00:00 and 02:00 two days ago with the 01:00
    # gap: the CCXT-built windows stay free of a right neighbour, so an
    # unambiguous request over these rows proves the edges. The transcript
    # lives in a closure so the generic bounds clone, which deep-copies the
    # mounted adapter, still reports its own requests here.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    log = []

    class Logged(CandleHTTP):
        def send(self, request, **kwargs):
            response = super().send(request, **kwargs)
            log.append(self.calls[-1])
            return response

    http = Logged(bitget_spot(candle_rows(day, (0, 2))), budget=16)
    pool = lti.Indicators('ccxt.bitget', f'{day}T00:00', f'{day}T02:00',
                          exchange_params=params)
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', http)
    return pool, log


@pytest.mark.parametrize('key, value, argument', [
    ('symbol', 'SOLUSDT', 'symbol'),
    ('symbol', 'ETHUSDT', 'symbol'),
    ('symbol', 'eth/usdt', 'symbol'),
    ('symbol', 'ETH USDT', 'symbol'),
    ('granularity', '1H', 'timeframe'),
    ('granularity', 3600, 'timeframe'),
    ('granularity', '3600s', 'timeframe'),
    ('granularity', '30min', 'timeframe'),
    ('granularity', '1d', 'timeframe'),
])
def test_bitget_native_selectors_rejected_even_when_equivalent(monkeypatch, key, value, argument):
    pool, log = bitget_gap_pool({key: value}, monkeypatch)
    db = pool.source_data.sql_bars_cache.sl3base
    before = db.total_changes, list(db.iterdump())
    with pytest.raises(LTIExceptionBadParameterValue, match=rf'{key}.*LTI {argument}'):
        pool.history_bounds('ETH/USDT', '1h')
    assert not log and (db.total_changes, list(db.iterdump())) == before


@pytest.mark.parametrize('params', [{'limit': 100}, {'locale': 'en-US'}])
def test_bitget_nonselectors_are_passed_through(params, monkeypatch):
    pool, log = bitget_gap_pool(params, monkeypatch)
    day = str(recent_day())
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known', f'{day}T00:00', f'{day}T02:00')
    assert log
    if 'limit' not in params:
        assert all(query.get(key) == value for _, _, query in log for key, value in params.items())


def test_bitget_classic_spot_rejects_inactive_interval(monkeypatch):
    pool, log = bitget_gap_pool({'interval': 'inactive'}, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue, match='interval.*LTI timeframe'):
        pool.history_bounds('ETH/USDT', '1h')
    assert not log


@pytest.mark.parametrize('step', [3600, 7200])
def test_bitstamp_native_step_rejected(step, tmp_path):
    opening = '2024-02-05T06:00'
    pool = lti.Indicators('ccxt.bitstamp', opening, opening, exchange_params={'step': step},
                          quotation_database=str(tmp_path / 'bitstamp.sqlite'))

    def respond(path, query):
        pytest.fail(f'unexpected candle request: {path}')

    http = CandleHTTP(respond, budget=0)
    install_market(pool, 'ETH/USD', 'ethusd', 'spot', http)
    try:
        with pytest.raises(LTIExceptionBadParameterValue, match='step.*LTI timeframe'):
            pool.history_bounds('ETH/USD', '1h')
        assert not http.calls
    finally:
        pool.source_data.sql_bars_cache.sl3base.close()
        pool.source_data.online_source.exchange.close()


def test_family_selector_naming_another_market_type_raises(ccxt_wire):
    # Bybit resolves the market first: a linear family value contradicts the
    # spot market this call serves, and the raise comes before any candle page.
    tape = ccxt_wire['bybit']
    pool = lti.Indicators('ccxt.bybit', '2024-02-01T00:00', '2024-02-01T01:00',
                          exchange_params={'category': 'linear'})
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.history_bounds('BTC/USDT', '1h')
    message = str(error.value)
    assert 'category' in message and 'linear' in message
    assert tape.queries == [], tape.queries


def test_family_selector_naming_the_same_type_is_no_conflict(ccxt_wire):
    tape = ccxt_wire['bybit']
    tape.put('spot', 'BTCUSDT', '1h', [candle('2024-02-01T00:00'),
                                       candle('2024-02-01T02:00')])
    pool = lti.Indicators('ccxt.bybit', '2024-02-01T00:00', '2024-02-01T02:00',
                          exchange_params={'category': 'spot'})
    # The declared family matches, so the request is not refused for a
    # contradiction; the generic Bybit wire decides the answer on candle rules.
    result = pool.history_bounds('BTC/USDT', '1h')
    assert result.status in ('known', 'unknown'), result
    assert all(q.market == 'spot' and q.timeframe == '1h' for q in tape.queries)


def test_unknown_family_word_stays_unknown(ccxt_wire):
    tape = ccxt_wire['bybit']
    pool = lti.Indicators('ccxt.bybit', '2024-02-01T00:00', '2024-02-01T01:00',
                          exchange_params={'category': 'margin'})
    assert_bounds(pool.history_bounds('BTC/USDT', '1h'), 'unknown')
    assert tape.queries == [], tape.queries


def test_bitget_native_candle_type_cannot_override_the_trade_series():
    pool = lti.Indicators('ccxt.bitget', '2024-01-01T00:00', '2024-01-01T02:00',
                          exchange_params={'kLineType': 'mark'})
    log = []

    def unexpected(path, query):
        log.append((path, query))
        pytest.fail('a conflicting candle type must not reach the transport')

    install_market(pool, 'ETH/USDT:USDT', 'ETHUSDT', 'linear', CandleHTTP(unexpected, budget=3))
    with pytest.raises(LTIExceptionBadParameterValue, match='kLineType=mark.*trade'):
        pool.history_bounds('ETH/USDT:USDT', '1h')
    assert log == []


@pytest.mark.parametrize('selector,value,diagnostic', [
    ('category', 'inverse', 'category=inverse.*linear'),
    ('category', 'spot', 'category=spot.*linear'),
    ('category', 'linear', None),
    ('symbol', 'BTCUSDT', 'symbol.*LTI symbol'),
    ('symbol', False, 'symbol.*LTI symbol'),
    ('interval', '60', 'interval.*LTI timeframe'),
    ('interval', '30', 'interval.*LTI timeframe'),
])
def test_bybit_contract_selectors(ccxt_wire, selector, value, diagnostic):
    opening = '2024-02-05T06:00'
    tape = ccxt_wire['bybit']
    tape.put('linear', 'BTCUSDT', '1h', [candle(opening)])
    tape.put('inverse', 'BTCUSDT', '1h', [candle(opening)])
    pool = lti.Indicators('ccxt.bybit', opening, opening, exchange_params={selector: value})
    if diagnostic:
        with pytest.raises(LTIExceptionBadParameterValue, match=diagnostic):
            pool.history_bounds('BTC/USDT:USDT', '1h')
        assert not tape.queries
    else:
        assert_bounds(pool.history_bounds('BTC/USDT:USDT', '1h'), 'known', opening, opening)
        assert len(tape.queries) == 1 and tape.queries[0].market == 'linear'


@pytest.mark.parametrize('reverse', [False, True])
def test_bybit_native_id_requires_an_unambiguous_market(ccxt_wire, reverse):
    opening = '2024-02-05T06:00'
    pool = lti.Indicators('ccxt.bybit', opening, opening)
    exchange = pool.source_data.online_source.exchange
    linear = next(m for m in exchange.fetch_markets() if m['symbol'] == 'BTC/USDT:USDT')
    inverse = {**linear, 'symbol': 'BTC/USDT:BTC', 'settle': 'BTC',
               'linear': False, 'inverse': True}
    exchange.set_markets([inverse, linear] if reverse else [linear, inverse])
    exchange.options['defaultType'] = 'swap'
    tape = ccxt_wire['bybit']
    for market in ('linear', 'inverse'):
        tape.put(market, 'BTCUSDT', '1h', [candle(opening)])
    assert_bounds(pool.history_bounds('BTCUSDT', '1h'), 'unknown')
    assert not tape.queries
    for market in (linear, inverse):
        assert_bounds(pool.history_bounds(market['symbol'], '1h'), 'known', opening, opening)
    assert [query.market for query in tape.queries] == ['linear', 'inverse']


@pytest.mark.parametrize('key,value,argument', [('pair', 'XETHZUSD', 'symbol'), ('interval', '60', 'timeframe')])
def test_kraken_native_pair_and_interval_are_reserved(monkeypatch, key, value, argument):
    from adapters.test_pagination_http import kraken_ohlc
    import numpy as np

    monkeypatch.setattr(ccxt.kraken, 'enableRateLimit', False)
    opening = '2024-02-05T06:00'
    pool = lti.Indicators('ccxt.kraken', opening, opening,
                          exchange_params={key: value})
    http = CandleHTTP(kraken_ohlc('XETHZUSD', candle_rows(np.datetime64('2024-02-05', 'D'), [6])), budget=1)
    install_market(pool, 'ETH/USD', 'XETHZUSD', 'spot', http)
    with pytest.raises(LTIExceptionBadParameterValue, match=rf'{key}.*LTI {argument}'):
        pool.history_bounds('ETH/USD', '1h')
    assert not http.calls


@pytest.mark.parametrize('params,conflict', [
    ({'uta': True, 'category': 'USDC-FUTURES'}, ('category', 'USDC-FUTURES', 'USDT-FUTURES')),
    ({'productType': 'COIN-FUTURES'}, ('productType', 'COIN-FUTURES', 'USDT-FUTURES')),
    ({'uta': True, 'price': 'mark', 'type': 'INDEX'}, ('type', 'INDEX', 'mark')),
    ({'uta': True, 'interval': '30m'}, ('interval', '30m', '1h')),
    ({'uta': True, 'category': 'USDT-FUTURES', 'price': 'mark', 'type': 'MARK'}, None),
    ({'productType': 'USDT-FUTURES', 'price': 'mark', 'kLineType': 'mark'}, None),
])
def test_bitget_native_product_period_and_price_selectors(monkeypatch, params, conflict):
    from .test_probe_page_bounds import recording_transport

    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    opening = f'{day}T00:00'

    def respond(path, query):
        return {'code': '00000', 'msg': 'success',
                'data': [[*map(str, candle(opening)), '0', '0']]}

    http, log = recording_transport(respond, budget=1)
    pool = lti.Indicators('ccxt.bitget', opening, opening, exchange_params=params)
    install_market(pool, 'ETH/USDT:USDT', 'ETHUSDT', 'linear', http)
    if conflict:
        key, value, expected = conflict
        diagnostic = f'{key}.*LTI timeframe' if key == 'interval' else f'{key}={value}.*{expected}'
        with pytest.raises(LTIExceptionBadParameterValue, match=diagnostic):
            pool.history_bounds('ETH/USDT:USDT', '1h')
        assert not log
    else:
        assert_bounds(pool.history_bounds('ETH/USDT:USDT', '1h'), 'known', opening, opening)
        query = log[0][-1]
        if params.get('uta'):
            assert (query['category'], query['type']) == ('USDT-FUTURES', 'MARK')
        else:
            assert (query['productType'], query['kLineType']) == ('USDT-FUTURES', 'mark')
