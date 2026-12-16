"""Transport contract tests keep all LTI request/decode/retry logic real."""

import json
import urllib.error
from urllib.parse import parse_qs, urlsplit

import ccxt
import numpy as np
import pytest

from adapters.transport import Response, row
from live_trading_indicators.datasources.binance import BinanceSource
from live_trading_indicators.datasources.ccxt import CCXTSource
from live_trading_indicators.exceptions import (
    LTIExceptionBadDatasource, LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound,
)
from live_trading_indicators.timeframe import Timeframe


START = np.datetime64('2024-01-01', 'ms')
HOUR_MS = 3600000
HOUR = np.timedelta64(HOUR_MS, 'ms')
TICK = np.timedelta64(1, 'ms')
CONFIG = {'request_trys': 3, 'request_retry_delay': 0.25, 'request_timeout': 12}
DIRECT = [
    ('spot', 'EtHuSdT', 'https://api.binance.com/api/v3/'),
    ('um', 'um/EtHuSdT', 'https://fapi.binance.com/fapi/v1/'),
    ('cm', 'cm/BtCuSd_PeRp', 'https://dapi.binance.com/dapi/v1/'),
]
CCXT = ['binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget']


def wire_rows(offsets):
    return [row(START.astype('int64') + offset * HOUR_MS) for offset in offsets]


def assert_normalized(actual, offsets):
    assert len(actual) == 6
    np.testing.assert_array_equal(actual[0], START + np.array(offsets, dtype=np.int64) * HOUR)
    assert actual[0].dtype == np.dtype('datetime64[ms]')
    for field, value in zip(actual[1:], (100, 104, 98, 102, 7)):
        assert field.dtype == np.dtype('float64')
        np.testing.assert_array_equal(field, [value] * len(offsets))


def http_queue(monkeypatch, responses):
    calls = []
    queue = iter(responses)

    def urlopen(url, timeout=None):
        calls.append((url, timeout))
        result = next(queue)  # An unexpected additional request fails the test.
        if isinstance(result, BaseException):
            raise result
        return Response(result)

    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    return calls


def ccxt_queue(monkeypatch, name, responses):
    calls = []
    queue = iter(responses)

    class Client:
        timeframes = {'1h': '1h', 'unsupported': 'unsupported'}

        def fetch_ohlcv(self, symbol, timeframe, since, limit, params):
            calls.append((symbol, timeframe, since, limit, params))
            result = next(queue)
            if isinstance(result, BaseException):
                raise result
            return result

    monkeypatch.setattr(ccxt, name, Client)
    return calls


@pytest.mark.parametrize('part,symbol,endpoint', DIRECT)
def test_binance_request_normalization_and_endpoint(monkeypatch, part, symbol, endpoint):
    # Binance represents OHLCV values as strings; extra wire fields are ignored.
    bars = [[r[0], *map(str, r[1:]), 123, 'extra'] for r in wire_rows([0, 1])]
    calls = http_queue(monkeypatch, [bars])
    source = BinanceSource(CONFIG, 'binance', None)
    actual = source.bars_online_request(symbol, Timeframe.t1h, START, START + 2 * HOUR - TICK)
    assert_normalized(actual, [0, 1])
    assert len(calls) == 1
    url, timeout = calls[0]
    assert url.startswith(endpoint + 'klines?')
    assert timeout == 12
    assert parse_qs(urlsplit(url).query) == {
        'symbol': [symbol.split('/')[-1].upper()], 'interval': ['1h'],
        'startTime': [str(int(START.astype('int64')))],
        'endTime': [str(int(START.astype('int64')) + 3 * HOUR_MS - 1)], 'limit': ['3'],
    }


@pytest.mark.parametrize('part,symbol,endpoint', DIRECT)
def test_binance_multiple_pages(monkeypatch, part, symbol, endpoint):
    calls = http_queue(monkeypatch, [wire_rows([0, 1]), wire_rows([2, 3])])
    actual = BinanceSource(CONFIG, 'binance', None).bars_online_request(
        symbol, Timeframe.t1h, START, START + 4 * HOUR - TICK)
    assert_normalized(actual, [0, 1, 2, 3])
    queries = [parse_qs(urlsplit(c[0]).query) for c in calls]
    assert [int(q['startTime'][0]) for q in queries] == [
        int(START.astype('int64')), int(START.astype('int64')) + 2 * HOUR_MS,
    ]
    assert [q['limit'] for q in queries] == [['5'], ['3']]


@pytest.mark.parametrize('symbol,limit', [('ethusdt', 1000), ('um/ethusdt', 1500), ('cm/btcusd_perp', 500)])
def test_binance_market_page_limit(monkeypatch, symbol, limit):
    calls = http_queue(monkeypatch, [[]])
    assert BinanceSource(CONFIG, 'binance', None).bars_online_request(
        symbol, Timeframe.t1h, START, START + 2000 * HOUR) is None
    assert parse_qs(urlsplit(calls[0][0]).query)['limit'] == [str(limit)]


def test_binance_partial_page_then_empty_terminates(monkeypatch):
    calls = http_queue(monkeypatch, [wire_rows([0]), []])
    actual = BinanceSource(CONFIG, 'binance', None).bars_online_request(
        'ethusdt', Timeframe.t1h, START, START + 4 * HOUR)
    assert_normalized(actual, [0])
    assert len(calls) == 2


@pytest.mark.parametrize('status', [408, 429, 500, 502, 503, 504])
def test_binance_retryable_http_recovers_without_sleep(monkeypatch, status):
    error = urllib.error.HTTPError('https://example.invalid', status, 'fixture', {}, None)
    calls = http_queue(monkeypatch, [error, wire_rows([0, 1])])
    waits = []
    monkeypatch.setattr('live_trading_indicators.datasources.binance.time_module.sleep', waits.append)
    actual = BinanceSource(CONFIG, 'binance', None).bars_online_request(
        'ethusdt', Timeframe.t1h, START, START + 2 * HOUR - TICK)
    assert_normalized(actual, [0, 1])
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert waits == [0.25]


@pytest.mark.parametrize('error', [TimeoutError('timeout'), urllib.error.URLError('offline'),
                                  ConnectionError('connection'), OSError('io'),
                                  urllib.error.HTTPError('https://example.invalid', 429, 'rate', {}, None)])
def test_binance_retries_are_finite(monkeypatch, error):
    calls = http_queue(monkeypatch, [error] * 3)
    waits = []
    monkeypatch.setattr('live_trading_indicators.datasources.binance.time_module.sleep', waits.append)
    with pytest.raises(type(error)) as caught:
        BinanceSource(CONFIG, 'binance', None).bars_online_request(
            'ethusdt', Timeframe.t1h, START, START + HOUR)
    assert caught.value is error
    assert len(calls) == 3
    assert waits == [0.25, 0.25]


@pytest.mark.parametrize('status', [401, 403, 404])
def test_binance_terminal_http_not_retried(monkeypatch, status):
    error = urllib.error.HTTPError('https://example.invalid', status, 'fixture', {}, None)
    calls = http_queue(monkeypatch, [error])
    with pytest.raises(urllib.error.HTTPError) as caught:
        BinanceSource(CONFIG, 'binance', None).bars_online_request(
            'ethusdt', Timeframe.t1h, START, START + HOUR)
    assert caught.value is error
    assert len(calls) == 1


@pytest.mark.parametrize('known', [True, False])
def test_binance_http_400_resolves_symbol_without_retry(monkeypatch, known):
    error = urllib.error.HTTPError('https://example.invalid', 400, 'bad request', {}, None)
    calls = http_queue(monkeypatch, [error, {'symbols': [{'symbol': 'ETHUSDT'}] if known else []}])
    expected = urllib.error.HTTPError if known else LTIExceptionSymbolNotFound
    with pytest.raises(expected):
        BinanceSource(CONFIG, 'binance', None).bars_online_request(
            'ethusdt', Timeframe.t1h, START, START + HOUR)
    assert len(calls) == 2
    assert calls[1][0] == 'https://api.binance.com/api/v3/exchangeInfo'


def test_binance_exchange_info_normalized_and_cached(monkeypatch):
    calls = http_queue(monkeypatch, [{'symbols': [{'symbol': 'ETHUSDT', 'status': 'TRADING'}]}])
    source = BinanceSource(CONFIG, 'binance', None)
    assert source.exchange_info('ETHUSDT') == {'symbol': 'ETHUSDT', 'status': 'TRADING'}
    assert source.exchange_info('ethusdt') == {'symbol': 'ETHUSDT', 'status': 'TRADING'}
    assert source.exchange_info('missing') is None
    assert len(calls) == 1


@pytest.mark.parametrize('symbol', ['xx/ethusdt', 'um/eth/usdt'])
def test_binance_invalid_symbol_never_reaches_transport(monkeypatch, symbol):
    calls = http_queue(monkeypatch, [])
    with pytest.raises(LTIExceptionSymbolNotFound):
        BinanceSource(CONFIG, 'binance', None).bars_online_request(
            symbol, Timeframe.t1h, START, START + HOUR)
    assert calls == []


def test_binance_malformed_json_is_not_retried(monkeypatch):
    class BrokenResponse:
        headers = Response.headers

        def read(self):
            return b'not json'

    calls = []

    def urlopen(*args, **kwargs):
        calls.append(args)
        return BrokenResponse()

    monkeypatch.setattr('urllib.request.urlopen', urlopen)
    with pytest.raises(json.JSONDecodeError):
        BinanceSource(CONFIG, 'binance', None).bars_online_request(
            'ethusdt', Timeframe.t1h, START, START + HOUR)
    assert len(calls) == 1


@pytest.mark.parametrize('name', CCXT)
def test_ccxt_normalization_parameters_and_pagination(monkeypatch, name):
    calls = ccxt_queue(monkeypatch, name, [wire_rows([0, 1]), wire_rows([2, 3])])
    params = {'limit': 2, 'price': 'mark'}
    source = CCXTSource(CONFIG, f'ccxt.{name}', params)
    actual = source.bars_online_request('ETH/USDT:USDT', Timeframe.t1h, START, START + 4 * HOUR - TICK)
    assert_normalized(actual, [0, 1, 2, 3])
    assert calls == [('ETH/USDT:USDT', '1h', int(START.astype('int64')) + offset * HOUR_MS,
                      2, {'price': 'mark'}) for offset in (0, 2)]
    assert params == {'limit': 2, 'price': 'mark'}
    assert source.datasource_name() == f'ccxt.{name}'


@pytest.mark.parametrize('name,limit', [('binance', 1000), ('binanceusdm', 1500), ('binancecoinm', 500), ('bybit', 500), ('bitget', 500)])
def test_ccxt_empty_reply_and_market_limits(monkeypatch, name, limit):
    calls = ccxt_queue(monkeypatch, name, [[]])
    result = CCXTSource(CONFIG, f'ccxt.{name}', None).bars_online_request(
        'ETH/USDT', Timeframe.t1h, START, START + 2000 * HOUR)
    assert_normalized(result, [])
    assert calls == [('ETH/USDT', '1h', int(START.astype('int64')), limit, {})]


def test_ccxt_partial_page_then_empty_terminates(monkeypatch):
    calls = ccxt_queue(monkeypatch, 'binance', [wire_rows([0]), []])
    result = CCXTSource(CONFIG, 'ccxt.binance', None).bars_online_request(
        'ETH/USDT', Timeframe.t1h, START, START + 3 * HOUR)
    assert_normalized(result, [0])
    assert len(calls) == 2
    assert calls[1][2] == int(START.astype('int64')) + HOUR_MS


@pytest.mark.parametrize('error_type', [TimeoutError, ccxt.NetworkError, ccxt.RequestTimeout,
                                       ccxt.RateLimitExceeded, ConnectionError, OSError])
def test_ccxt_retryable_errors_recover(monkeypatch, error_type):
    calls = ccxt_queue(monkeypatch, 'bybit', [error_type('fixture'), wire_rows([0, 1])])
    waits = []
    monkeypatch.setattr('live_trading_indicators.datasources.ccxt.time.sleep', waits.append)
    result = CCXTSource(CONFIG, 'ccxt.bybit', None).bars_online_request(
        'ETH/USDT', Timeframe.t1h, START, START + 2 * HOUR - TICK)
    assert_normalized(result, [0, 1])
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert waits == [0.25]


@pytest.mark.parametrize('error_type', [ccxt.NetworkError, ccxt.RateLimitExceeded, TimeoutError])
def test_ccxt_retries_are_finite(monkeypatch, error_type):
    error = error_type('fixture')
    calls = ccxt_queue(monkeypatch, 'bybit', [error] * 3)
    waits = []
    monkeypatch.setattr('live_trading_indicators.datasources.ccxt.time.sleep', waits.append)
    with pytest.raises(error_type) as caught:
        CCXTSource(CONFIG, 'ccxt.bybit', None).bars_online_request(
            'ETH/USDT', Timeframe.t1h, START, START + HOUR)
    assert caught.value is error
    assert len(calls) == 3
    assert waits == [0.25, 0.25]


@pytest.mark.parametrize('error_type', [ccxt.BadSymbol, ccxt.AuthenticationError, ccxt.ExchangeError])
def test_ccxt_terminal_errors_are_not_retried(monkeypatch, error_type):
    error = error_type('fixture')
    calls = ccxt_queue(monkeypatch, 'bybit', [error])
    with pytest.raises(error_type) as caught:
        CCXTSource(CONFIG, 'ccxt.bybit', None).bars_online_request(
            'ETH/USDT', Timeframe.t1h, START, START + HOUR)
    assert caught.value is error
    assert len(calls) == 1


def test_ccxt_unsupported_timeframe_fails_before_transport(monkeypatch):
    calls = ccxt_queue(monkeypatch, 'binance', [])
    source = CCXTSource(CONFIG, 'ccxt.binance', None)
    with pytest.raises(LTIExceptionBadParameterValue):
        source.bars_online_request('ETH/USDT', Timeframe.t1m, START, START + HOUR)
    assert calls == []


@pytest.mark.parametrize('name', ['binance', 'wrong.binance', 'ccxt.binance.extra'])
def test_ccxt_invalid_source_name(name):
    with pytest.raises(LTIExceptionBadDatasource):
        CCXTSource(CONFIG, name, None)


def test_ccxt_overlapping_pages_fail(monkeypatch):
    calls = ccxt_queue(monkeypatch, 'binance', [wire_rows([0, 1]), wire_rows([1, 2])])
    with pytest.raises(AssertionError):
        CCXTSource(CONFIG, 'ccxt.binance', None).bars_online_request(
            'ETH/USDT', Timeframe.t1h, START, START + 4 * HOUR)
    assert len(calls) == 2
