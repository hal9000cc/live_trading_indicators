"""Specialized CCXT market resolution, bounds, and candle response checks."""

from dataclasses import dataclass
from typing import Callable
from urllib.parse import parse_qs, urlsplit

import ccxt

from .history_bounds import Probe, binance_spot_bounds, bybit_spot_bounds


@dataclass(frozen=True)
class SpotHistory:
    lookup: Callable
    bounds: Callable


def binance_market_type(exchange, default_type):
    if default_type in ('swap', 'future'):
        return 'inverse' if exchange.options.get('defaultSubType') == 'inverse' else 'linear'
    return default_type


def binance_spot_lookup(exchange, market_id, base, quote):
    try:
        reply = exchange.publicGetExchangeInfo({'symbol': market_id})
    except ccxt.BadSymbol:
        return False
    return any((m['symbol'], m['baseAsset'], m['quoteAsset']) == (market_id, base, quote)
               for m in reply['symbols'])


def bybit_spot_lookup(exchange, market_id, base, quote):
    reply = exchange.publicGetV5MarketInstrumentsInfo({'category': 'spot', 'symbol': market_id})
    return any((m['symbol'], m['baseCoin'], m['quoteCoin']) == (market_id, base, quote)
               for m in reply['result']['list'])


def binance_bounds(exchange, instrument, timeframe, interval, begin, end, proof, budget, page_size, properties):
    def page(tf, start, stop, limit):
        params = {'symbol': instrument.market_id, 'interval': interval(tf), 'limit': limit}
        if start is not None:
            params[properties.window.left_key] = start
        if stop is not None:
            params[properties.window.native_right] = stop
        return exchange.publicGetKlines(params)

    probe = Probe(page, budget=budget, witness=proof.witness_page)
    return binance_spot_bounds(probe, timeframe, begin, end, proof, properties.history)


def bybit_bounds(exchange, instrument, timeframe, interval, begin, end, proof, budget, page_size, properties):
    def page(tf, start, stop, limit, *, prefix=False):
        params = {'symbol': instrument.market_id, 'interval': interval(tf), 'limit': limit, 'category': 'spot'}
        if start is not None:
            params[properties.window.left_key] = start
        if stop is not None:
            params[properties.window.native_right] = stop
        response = (_bybit_full_prefix(exchange, params, budget) if prefix
                    else exchange.publicGetV5MarketKline(params))
        if not isinstance(response, dict):
            return None
        result = response.get('result')
        if (type(response.get('retCode')) is not int or response['retCode'] != 0
                or not isinstance(result, dict) or result.get('category') != 'spot'
                or result.get('symbol') != instrument.market_id):
            return None
        return result.get('list')

    def prefix(tf, start, stop, limit):
        return page(tf, start, stop, limit, prefix=True)

    probe = Probe(page, budget=budget, prefix_request=prefix, witness=proof.witness_page)
    return bybit_spot_bounds(probe, timeframe, begin, end, proof,
                            max(1, min(page_size, properties.window.capacity)), properties.history)


def _bybit_full_prefix(exchange, params, budget):
    session = exchange.session
    if session is None:
        exchange.publicGetV5MarketKline(params)
        return None

    expected = {key: [str(value)] for key, value in params.items()}
    # A previous CCXT attempt can reach HTTP without supplying the
    # response of the fetch that ultimately returned the decoded list.
    witnessed_fetch = None

    def observe(response, **kwargs):
        nonlocal witnessed_fetch
        request = response.request
        if response.is_redirect:
            return
        witnessed_fetch = None
        if request is not None and response.status_code == 200 and request.method == 'GET':
            url = urlsplit(request.url)
            if url.path == '/v5/market/kline' and parse_qs(url.query, keep_blank_values=True) == expected:
                witnessed_fetch = budget.used

    hooks = session.hooks['response']
    session.hooks['response'] = [*hooks, observe]
    try:
        response = exchange.publicGetV5MarketKline(params)
        return response if witnessed_fetch == budget.used else None
    finally:
        session.hooks['response'] = hooks


@dataclass(frozen=True)
class CandleResponseCheck:
    methods: tuple[str, ...]
    validate: Callable
    require_for_cache: bool = False


def _check_envelope(exchange, envelope, expected):
    verified = True
    for field, values in expected.items():
        value = envelope.get(field) if isinstance(envelope, dict) else None
        if not isinstance(value, str) or not value:
            verified = False
        elif value.casefold() not in {expected.casefold() for expected in values}:
            raise ccxt.ExchangeError(f'{exchange.id} candle response does not match the requested series ({field})')
    return verified


def bybit_candles(exchange, result, params, symbol, interval):
    expected = {key: (params[key],) for key in ('symbol', 'category') if key in params}
    return _check_envelope(exchange, result.get('result', {}), expected)


def bitstamp_candles(exchange, result, params, symbol, interval):
    return _check_envelope(exchange, result.get('data', {}), {'pair': (params['pair'], symbol)})


def binance_option_candles(exchange, result, params, symbol, interval):
    markers = [row.get('interval') if isinstance(row, dict) else None for row in result]
    if any(marker not in (None, interval) for marker in markers):
        raise ccxt.ExchangeError('Binance option candle interval differs from the request')
    return all(marker == interval for marker in markers)
