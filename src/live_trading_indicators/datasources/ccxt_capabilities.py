"""CCXT history search capabilities and active request selectors by market.

The checker measures only the history capabilities. Selector rules come
from the CCXT request semantics and apply even to markets without measured
history capabilities.
"""

from collections.abc import MutableMapping
from dataclasses import dataclass, replace
from enum import Enum
from typing import Callable

from ..exceptions import LTIExceptionBadParameterValue


class SelectionOrder(Enum):
    """Which edge of the requested window a limited page answers before CCXT
    normalizes the row order."""

    FORWARD = 'forward'
    BACKWARD = 'backward'


@dataclass(frozen=True)
class HistoryCapabilities:
    full_range: bool
    order: SelectionOrder


@dataclass(frozen=True)
class PeriodSelector:
    key: str | None
    codes: dict
    exclusive: bool = True
    ambiguous: bool = False


@dataclass(frozen=True)
class SelectorRules:
    period_key: str | None = None
    period_for_request: Callable | None = None
    native_period_only: bool = False
    symbol_id_key: str | None = None
    readable_spot_symbol: bool = False
    check_route: Callable | None = None

    def period(self, exchange, market, params):
        if self.period_for_request is not None:
            return self.period_for_request(exchange, market, params)
        return PeriodSelector(self.period_key, exchange.timeframes or {}, exclusive=False)


@dataclass(frozen=True)
class MarketProperties:
    selectors: SelectorRules = SelectorRules()
    history: HistoryCapabilities | None = None


def selector_conflict(key, value, expected, description):
    raise LTIExceptionBadParameterValue(
        f'exchange_params {key}={value!s} contradicts the requested {description} {expected!s}')


def _check_choice(params, key, expected, values, description):
    if key not in params:
        return False
    value = str(params[key]).lower()
    if value not in values or expected is None:
        return True
    if value != expected.lower():
        selector_conflict(key, params[key], expected, description)
    return False


_BYBIT_CATEGORIES = ('spot', 'linear', 'inverse', 'option')
_BITGET_PRODUCTS = ('spot', 'margin', 'usdt-futures', 'usdc-futures', 'coin-futures',
                    'susdt-futures', 'susdc-futures', 'scoin-futures')


def _bybit_route(exchange, market, params):
    category = next((name for name in _BYBIT_CATEGORIES if market.get(name)), None)
    ambiguous = _check_choice(params, 'category', category, _BYBIT_CATEGORIES, 'market category')
    if category in ('linear', 'inverse') and 'price' in params:
        ambiguous |= params['price'] not in ('trade', 'mark', 'index', 'premiumIndex')
    return ambiguous


def bitget_uta_mode(exchange, params):
    # Resolve CCXT's flag before its account-discovery branch. With credentials
    # and no explicit flag, CCXT may still discover the mode during the fetch.
    resolver = getattr(exchange, 'handle_option_and_params', None)
    if not callable(resolver):
        return None
    value, _ = resolver(dict(params), 'fetchOHLCV', 'uta')
    if value is None:
        return None if exchange.check_required_credentials(False) else False
    return exchange.safe_bool([value], 0) is True


def _bitget_family(exchange, market, params):
    if market.get('spot') and market.get('stock'):
        return 'uta'
    uta = bitget_uta_mode(exchange, params)
    if uta is None:
        return None
    return 'uta' if uta else ('spot' if market.get('spot') else 'swap')


def _bitget_period(exchange, market, params):
    family = _bitget_family(exchange, market, params)
    if family is None:
        ambiguous = any(key in params for key in ('interval', 'granularity', 'type', 'kLineType'))
        return PeriodSelector(None, {}, exclusive=False, ambiguous=ambiguous)
    key = 'interval' if family == 'uta' else 'granularity'
    codes = (exchange.handle_option('fetchOHLCV', 'timeframes') or {}).get(family, {})
    return PeriodSelector(key, codes)


def _bitget_route(exchange, market, params):
    ambiguous = False
    family = _bitget_family(exchange, market, params)
    if 'category' in params or 'productType' in params:
        defaults = {k: v for k, v in params.items() if k not in ('category', 'productType')}
        product, _ = exchange.handle_product_type_and_params(market, defaults)
        if family == 'swap':
            effective, _ = exchange.handle_product_type_and_params(market, params)
            key = 'productType' if exchange.safe_string(params, 'productType') is not None else 'category'
            ambiguous |= _check_choice({key: effective}, key, product, _BITGET_PRODUCTS, 'market product')
        else:
            for key in ('category', 'productType'):
                ambiguous |= _check_choice(params, key, product, _BITGET_PRODUCTS, 'market product')

    price = params.get('price', 'trade')
    if market.get('swap'):
        ambiguous |= price not in ('trade', 'mark', 'index')
    if family == 'uta':
        expected = 'market' if price == 'trade' else price
        ambiguous |= _check_choice(params, 'type', expected if isinstance(expected, str) else None,
                                   ('market', 'mark', 'index'), 'candle type')
    elif family == 'swap':
        ambiguous |= _check_choice(params, 'kLineType', price if isinstance(price, str) else None,
                                   ('trade', 'mark', 'index'), 'candle type')
    return ambiguous


def _kucoin_uses_uta(exchange, params):
    uta, _ = exchange.handle_option_bool_and_params(params, 'fetchOHLCV', 'uta', False)
    return uta or exchange.safe_string(params, 'price') is not None


def _kucoin_period(exchange, market, params):
    codes = exchange.timeframes or {}
    if _kucoin_uses_uta(exchange, params):
        return PeriodSelector('interval', codes)
    if market['type'] == 'spot':
        return PeriodSelector('type', codes)
    return PeriodSelector(None, codes, exclusive=False)


def _kucoin_route(exchange, market, params):
    if not _kucoin_uses_uta(exchange, params):
        return False

    requested = market['type']
    expected = 'SPOT' if requested == 'spot' else 'FUTURES'
    # KuCoin extends the request with native params after deriving tradeType.
    if 'tradeType' in params:
        key = 'tradeType'
        family = params[key]
    else:
        market_type, _ = exchange.handle_market_type_and_params('fetchOHLCV', market, params)
        family = None
        if market_type in _MARKET_TYPES:
            family = 'SPOT' if market_type in ('spot', 'margin') else 'FUTURES'
        key = 'defaultType' if exchange.safe_string(params, 'defaultType') is not None else 'type'

    ambiguous = family not in ('SPOT', 'FUTURES')
    if not ambiguous and family != expected:
        selector_conflict(key, params[key], requested, 'market type')

    price, _ = exchange.handle_option_string_and_params(params, 'fetchOHLCV', 'price')
    if price in ('mark', 'index', 'premiumIndex') and params.get('symbol') == market['id']:
        selector_conflict('symbol', params['symbol'], price, 'price series')
    return ambiguous


def _binance_spot_route(exchange, market, params):
    if exchange.safe_string(params, 'price') in ('mark', 'index', 'premiumIndex'):
        selector_conflict('price', params['price'], market['type'], 'market type')
    return False


_BYBIT = SelectorRules(period_key='interval', check_route=_bybit_route)
_BITGET = SelectorRules(period_for_request=_bitget_period, check_route=_bitget_route)
_KUCOIN = SelectorRules(period_for_request=_kucoin_period, check_route=_kucoin_route)
_INTERVAL = SelectorRules(period_key='interval')
_COINBASE = SelectorRules(period_key='granularity', native_period_only=True, symbol_id_key='product_id')
_BAR = SelectorRules(period_key='bar')
_STEP = SelectorRules(period_key='step')
_MARKET_TYPES = ('spot', 'margin', 'swap', 'future', 'option')
_DEFAULT = MarketProperties()

_MARKETS = {
    **{('bybit', kind): MarketProperties(_BYBIT) for kind in _MARKET_TYPES if kind != 'spot'},
    ('bybit', 'spot'): MarketProperties(_BYBIT, HistoryCapabilities(full_range=True, order=SelectionOrder.BACKWARD)),
    ('bybit', None): MarketProperties(_BYBIT),
    **{('bitget', kind): MarketProperties(_BITGET) for kind in _MARKET_TYPES if kind != 'spot'},
    ('bitget', 'spot'): MarketProperties(replace(_BITGET, readable_spot_symbol=True)),
    ('kucoin', 'spot'): MarketProperties(_KUCOIN),
    ('kucoin', 'swap'): MarketProperties(_KUCOIN),
    ('kucoin', 'future'): MarketProperties(_KUCOIN),
    **{('coinbase', kind): MarketProperties(_COINBASE) for kind in _MARKET_TYPES},
    **{(exchange, kind): MarketProperties(_INTERVAL)
       for exchange in ('kraken', 'binance', 'binanceusdm', 'binancecoinm')
       for kind in _MARKET_TYPES if (exchange, kind) != ('binance', 'spot')},
    ('binance', 'spot'): MarketProperties(replace(_INTERVAL, check_route=_binance_spot_route),
                                         HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD)),
    **{('okx', kind): MarketProperties(_BAR) for kind in _MARKET_TYPES},
    **{('bitstamp', kind): MarketProperties(_STEP) for kind in _MARKET_TYPES},
}


def market_properties(key):
    return _MARKETS.get(key, _DEFAULT)


class _HistoryCapabilitiesView(MutableMapping):
    """Expose just the measured fields, preserving selector rules on updates."""

    def __getitem__(self, key):
        history = market_properties(key).history
        if history is None:
            raise KeyError(key)
        return history

    def __setitem__(self, key, history):
        _MARKETS[key] = replace(market_properties(key), history=history)

    def __delitem__(self, key):
        self[key]
        _MARKETS[key] = replace(_MARKETS[key], history=None)

    def __iter__(self):
        return (key for key, properties in _MARKETS.items() if properties.history is not None)

    def __len__(self):
        return sum(1 for _ in self)


HISTORY_CAPABILITIES = _HistoryCapabilitiesView()
