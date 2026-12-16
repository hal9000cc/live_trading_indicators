"""Explicit exchange_params conflicts against the requested series (TASK-114).

The caller's own selector parameters are compared with the symbol and the
timeframe the call asks about, on the generic CCXT path:

* a value that provably selects a different series raises
  ``LTIExceptionBadParameterValue`` naming the parameter and both values,
  before any request starts;
* an equivalent spelling (``ETHUSDT`` for ``ETH/USDT``, ``1h`` for the hourly
  grid, a page ``limit``) is no error and the probe answers normally;
* an unrelated parameter is never a contradiction and passes through;
* a selector that cannot be compared leaves the request ambiguous: the answer
  stays unknown, still without any candle request.

Ordinary OHLCV loading keeps using the same parameters unchanged.
"""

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


def test_symbol_param_naming_another_pair_raises_without_requests(monkeypatch):
    pool, log = bitget_gap_pool({'symbol': 'SOLUSDT'}, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.history_bounds('ETH/USDT', '1h')
    message = str(error.value)
    assert 'symbol' in message
    assert 'SOLUSDT' in message and 'ETH/USDT' in message
    # The contradiction stops the call before any request of any kind.
    assert log == []


@pytest.mark.parametrize('params', [
    pytest.param({'symbol': 'ETHUSDT'}, id='pair-equivalence'),
    pytest.param({'symbol': 'eth/usdt'}, id='case-and-separator-equivalence'),
    pytest.param({'granularity': '1H'}, id='granularity-equivalence'),
    pytest.param({'limit': 100}, id='page-limit-is-no-selector'),
    pytest.param({'locale': 'en-US'}, id='unrelated-parameter-passes-through'),
])
def test_equivalent_and_unrelated_params_are_no_conflict(params, monkeypatch):
    pool, log = bitget_gap_pool(params, monkeypatch)
    day = str(recent_day())
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')
    assert log, params


def test_uncomparable_symbol_leaves_unknown_without_probing(monkeypatch):
    # A spaced value is not a pair spelling, so nothing about the selected
    # series is proven either way: the answer stays unknown and no candle
    # request starts.
    pool, log = bitget_gap_pool({'symbol': 'ETH USDT'}, monkeypatch)
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert log == []


def test_duration_param_on_two_unit_grammars_stays_ambiguous(monkeypatch):
    # A bare number has no forced grammar against a 1h request: it could read
    # as 3600 seconds or as 3600 minutes, so neither confirmation nor a
    # contradiction is possible without knowing the endpoint.
    pool, log = bitget_gap_pool({'granularity': 3600}, monkeypatch)
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'unknown')
    assert log == []


def test_duration_param_reading_the_same_grid_on_one_grammar_is_known(monkeypatch):
    # '3600s' has exactly one grammar and it equals the hourly request.
    pool, http = bitget_gap_pool({'granularity': '3600s'}, monkeypatch)
    day = str(recent_day())
    assert_bounds(pool.history_bounds('ETH/USDT', '1h'), 'known',
                  f'{day}T00:00', f'{day}T02:00')


@pytest.mark.parametrize('value', [pytest.param('30min', id='half-hour'),
                                   pytest.param('1d', id='daily')])
def test_granularity_conflict_raises_before_any_request(value, monkeypatch):
    pool, log = bitget_gap_pool({'granularity': value}, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        pool.history_bounds('ETH/USDT', '1h')
    message = str(error.value)
    assert 'granularity' in message
    assert value in message and '1h' in message
    assert log == []


@pytest.mark.parametrize('step', [3600, 7200])
def test_bitstamp_step_seconds_grammar(step, tmp_path):
    # Bitstamp interprets 3600 as seconds rather than an ambiguous bare number.
    opening = '2024-02-05T06:00'
    pool = lti.Indicators('ccxt.bitstamp', opening, opening, exchange_params={'step': step},
                          quotation_database=str(tmp_path / 'bitstamp.sqlite'))
    calls = []

    def respond(path, query):
        calls.append(query)
        assert path == '/api/v2/ohlc/ethusd/' and query['step'] == '3600'
        row = dict(timestamp=query['start'], open='100', high='100', low='100', close='100', volume='0')
        return {'data': {'pair': 'ETH/USD', 'ohlc': [row]}}

    install_market(pool, 'ETH/USD', 'ethusd', 'spot', CandleHTTP(respond, budget=1))
    try:
        if step == 3600:
            assert_bounds(pool.history_bounds('ETH/USD', '1h'), 'known', opening, opening)
            assert len(calls) == 1
        else:
            with pytest.raises(LTIExceptionBadParameterValue, match='step=7200.*timeframe 1h'):
                pool.history_bounds('ETH/USD', '1h')
            assert not calls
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


def test_conflict_never_touches_ordinary_loading(monkeypatch):
    # The contradiction belongs to the bounds probe only: loading the same
    # series with the same parameters keeps serving candles as usual.
    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    raw = candle_rows(day, range(3))
    http = CandleHTTP(bitget_spot(raw), budget=16)
    pool = lti.Indicators('ccxt.bitget', exchange_params={'symbol': 'SOLUSDT'})
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', http)
    # OHLCV hands the same exchange_params to CCXT on both sides of the probe.
    args = ('ETH/USDT', '1h', f'{day}T00:00', f'{day}T01:00')
    before = pool.OHLCV(*args)
    assert len(before) > 0
    calls = len(http.calls)
    connection = pool.source_data.sql_bars_cache.sl3base
    database = list(connection.iterdump())
    writes = connection.total_changes
    with pytest.raises(LTIExceptionBadParameterValue):
        pool.history_bounds('ETH/USDT', '1h')
    assert len(http.calls) == calls
    assert connection.total_changes == writes
    assert list(connection.iterdump()) == database
    assert pool.OHLCV(*args) == before

def test_ambiguous_selector_does_not_hide_an_explicit_conflict(monkeypatch):
    pool, log = bitget_gap_pool({'symbol': False, 'granularity': '30min'}, monkeypatch)
    with pytest.raises(LTIExceptionBadParameterValue, match='granularity=30min.*1h'):
        pool.history_bounds('ETH/USDT', '1h')
    assert log == []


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


@pytest.mark.parametrize('selector,value,expected,extra', [
    ('category', 'inverse', 'linear', {}),
    ('category', 'inverse', 'linear', {'symbol': False}),
    ('category', 'spot', 'linear', {'symbol': False}),
    ('interval', '30', '1h', {}),
    ('category', 'linear', None, {}),
    ('symbol', 'BTCUSDT', None, {}),
    ('interval', '60', None, {}),
    ('symbol', False, None, {}),
])
def test_bybit_contract_selectors(ccxt_wire, selector, value, expected, extra):
    opening = '2024-02-05T06:00'
    tape = ccxt_wire['bybit']
    tape.put('linear', 'BTCUSDT', '1h', [candle(opening)])
    tape.put('inverse', 'BTCUSDT', '1h', [candle(opening)])
    params = {**extra, selector: value}
    pool = lti.Indicators('ccxt.bybit', opening, opening, exchange_params=params)
    if expected is not None:
        with pytest.raises(LTIExceptionBadParameterValue, match=f'{selector}={value}.*{expected}'):
            pool.history_bounds('BTC/USDT:USDT', '1h')
        assert not tape.queries
    elif value is False:
        assert_bounds(pool.history_bounds('BTC/USDT:USDT', '1h'), 'unknown')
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


def test_kraken_native_pair_and_interval_are_equivalent(monkeypatch):
    from adapters.test_pagination_http import kraken_ohlc
    import numpy as np

    monkeypatch.setattr(ccxt.kraken, 'enableRateLimit', False)
    opening = '2024-02-05T06:00'
    pool = lti.Indicators('ccxt.kraken', opening, opening,
                          exchange_params={'pair': 'XETHZUSD', 'interval': '60'})
    http = CandleHTTP(kraken_ohlc('XETHZUSD', candle_rows(np.datetime64('2024-02-05', 'D'), [6])), budget=1)
    install_market(pool, 'ETH/USD', 'XETHZUSD', 'spot', http)
    assert_bounds(pool.history_bounds('ETH/USD', '1h'), 'known', opening, opening)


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
        with pytest.raises(LTIExceptionBadParameterValue, match=f'{key}={value}.*{expected}'):
            pool.history_bounds('ETH/USDT:USDT', '1h')
        assert not log
    else:
        assert_bounds(pool.history_bounds('ETH/USDT:USDT', '1h'), 'known', opening, opening)
        query = log[0][-1]
        if params.get('uta'):
            assert (query['category'], query['type']) == ('USDT-FUTURES', 'MARK')
        else:
            assert (query['productType'], query['kLineType']) == ('USDT-FUTURES', 'mark')


@pytest.mark.parametrize('key,value,native,timeframe', [
    ('symbol', 'SOLUSDT', ('SOLUSDT', '1h'), '1h'),
    ('granularity', '30min', ('ETHUSDT', '30min'), '30m'),
])
def test_bitget_bounds_conflict_keeps_ordinary_rows_and_cache(monkeypatch, tmp_path, key, value, native, timeframe):
    from adapters.test_pagination_http import FIELDS, HOUR, assert_rows, midnight_ms
    from live_trading_indicators.exceptions import LTIExceptionQuotationDataNotFound
    from .test_probe_page_bounds import BITGET_HISTORY, recording_transport

    monkeypatch.setattr(ccxt.bitget, 'enableRateLimit', False)
    day = recent_day()
    first, last = f'{day}T00:00', f'{day}T01:00'
    step = HOUR if key == 'symbol' else HOUR // 2
    raw = [(midnight_ms(day) + i * step, 1200 + i, 1210 + i, 1190 + i, 1205 + i, 15 + i)
           for i in range(7)]

    def respond(path, query):
        start = int(query.get('startTime', 0))
        end = int(query['endTime'])
        selected = [row for row in raw if (row[0] < end if path == BITGET_HISTORY else start <= row[0] <= end)]
        return {'code': '00000', 'msg': 'success', 'data': [
            [*map(str, row), '0', '0'] for row in selected[-int(query['limit']):]]}

    http, log = recording_transport(respond, budget=16)
    params = {key: value}
    pool = lti.Indicators('ccxt.bitget', first, f'{day}T02:00', exchange_params=params,
                          quotation_database=str(tmp_path / 'bitget.sqlite'))
    install_market(pool, 'ETH/USDT', 'ETHUSDT', 'spot', http)
    source = pool.source_data.online_source
    session = source.exchange.session
    with pytest.raises(LTIExceptionBadParameterValue, match=f'{key}={value}'):
        pool.history_bounds('ETH/USDT', '1h')
    assert not log
    if key == 'granularity':
        with pytest.raises(LTIExceptionQuotationDataNotFound):
            pool.OHLCV('ETH/USDT', '1h', first, last)
    out = pool.OHLCV('ETH/USDT', timeframe, first, last)
    expected = raw[:HOUR // step + 1]
    assert_rows(tuple(getattr(out, name) for name in FIELDS), expected)
    assert log and all(sender == id(http) and (query['symbol'], query['granularity']) == native
                       for sender, _, _, query in log)
    count = len(log)
    reread = pool.OHLCV('ETH/USDT', timeframe, first, last)
    assert_rows(tuple(getattr(reread, name) for name in FIELDS), expected)
    assert len(log) == count
    assert source.exchange.session is session and source.exchange_params == params
