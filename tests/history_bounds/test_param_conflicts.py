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


def test_step_seconds_grammar_on_bitstamp_is_unambiguous_equivalence():
    # Bitstamp reads step as plain seconds, so 3600 there has exactly one
    # grammar and it equals the hourly request: no contradiction, no
    # ambiguity, and the call would proceed to probing.
    pool = lti.Indicators('ccxt.bitstamp', exchange_params={'step': 3600})
    source = pool.source_data.online_source
    assert source._classify_selector_params('ETH/USD', lti.Timeframe.cast('1h')) is None


def test_step_seconds_conflicts_with_the_requested_grid():
    pool = lti.Indicators('ccxt.bitstamp', exchange_params={'step': 7200})
    source = pool.source_data.online_source
    with pytest.raises(LTIExceptionBadParameterValue) as error:
        source._classify_selector_params('ETH/USD', lti.Timeframe.cast('1h'))
    assert 'step' in str(error.value)
    assert '7200' in str(error.value) and '1h' in str(error.value)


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
