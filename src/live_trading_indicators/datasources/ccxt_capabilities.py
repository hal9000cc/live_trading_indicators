"""CCXT history search capabilities and public request selectors by market.

The checker measures only the history capabilities. Selector rules come
from the CCXT request semantics and apply even to markets without measured
history capabilities.
"""

from collections.abc import MutableMapping
from contextlib import closing
from dataclasses import dataclass
from typing import Callable

from ..exceptions import LTIExceptionBadParameterValue
from .ccxt_pagination import PageWindow, bitget_uta_mode, bitget_window, okx_capacity
from .ccxt_strategies import (
    CandleResponseCheck, SpotHistory, binance_bounds, binance_market_type, binance_option_candles,
    binance_spot_lookup, bitstamp_candles, bybit_bounds, bybit_candles, bybit_spot_lookup,
)
from .history_bounds import SelectionOrder
from .instrument import UNVERIFIED_SERIES


@dataclass(frozen=True)
class HistoryCapabilities:
    full_range: bool
    order: SelectionOrder


_RESERVED_SELECTORS = (
    ('symbol', ('symbol', 'symbols', 'pair', 'contract', 'instId', 'currency_pair', 'contract_code')),
    ('timeframe', ('timeframe', 'interval', 'granularity', 'period', 'resolution')),
    ('time_begin', ('since', 'startTime', 'start', 'from', 'startAt')),
    ('time_end', ('until', 'endTime', 'end', 'to', 'endAt')),
)


def _reject_selectors(params, selectors):
    for argument, keys in selectors:
        for key in keys:
            if key is not None and key in params:
                raise LTIExceptionBadParameterValue(
                    f'exchange_params {key} is reserved for the LTI {argument} argument')


@dataclass(frozen=True)
class SelectorRules:
    period_key: str | Callable | None = None
    symbol_id_key: str | None = None
    envelope_key: str | None = None
    check_route: Callable | None = None

    def validate(self, exchange, market, params, window):
        period = self.period_key
        period = period(exchange, market, params) if callable(period) else period
        _reject_selectors(params, (('symbol', (self.symbol_id_key,)), ('timeframe', (period,))))
        if window is not None:
            _reject_selectors(params, (('time_begin', (window.left_key,)),
                                       ('time_end', (window.native_right, window.unified_right, window.right_alias))))


@dataclass(frozen=True)
class MarketProperties:
    selectors: SelectorRules = SelectorRules()
    history: HistoryCapabilities | None = None

    page_size: int = 500
    window: PageWindow | None = None
    spot_history: SpotHistory | None = None
    candle_timezone: int | None = None
    candle_options: tuple = ()
    alias_market_type: Callable | None = None
    candle_response: CandleResponseCheck | None = None
    series: tuple = ()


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
    if 'category' in params:
        ambiguous |= params['category'] != category
    if category in ('linear', 'inverse') and 'price' in params:
        ambiguous |= params['price'] not in ('trade', 'mark', 'index', 'premiumIndex')
    return ambiguous


def _bitget_family(exchange, market, params):
    if market.get('spot') and market.get('stock'):
        return 'uta'
    uta = bitget_uta_mode(exchange, params)
    if uta is None:
        return None
    return 'uta' if uta else ('spot' if market.get('spot') else 'swap')


def _bitget_product_is_ambiguous(exchange, market, params):
    if not ('category' in params or 'productType' in params):
        return False
    if _bitget_family(exchange, market, params) == 'spot':
        return False  # Classic Spot removes both selectors and ignores the product.

    defaults = {k: v for k, v in params.items() if k not in ('category', 'productType')}
    product, _ = exchange.handle_product_type_and_params(market, defaults)
    effective, _ = exchange.handle_product_type_and_params(market, params)
    key = 'productType' if exchange.safe_string(params, 'productType') is not None else 'category'
    return _check_choice({key: effective}, key, product, _BITGET_PRODUCTS, 'market product')


def _bitget_route(exchange, market, params):
    ambiguous = False
    family = _bitget_family(exchange, market, params)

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


def _kucoin_uta_params(exchange, params):
    uta, request = exchange.handle_option_bool_and_params(params, 'fetchOHLCV', 'uta', False)
    if uta or exchange.safe_string(request, 'price') is not None:
        return request


def _kucoin_period(exchange, market, params):
    if market['spot'] and 'type' in params and _kucoin_uta_params(exchange, params) is None:
        return 'type'


def _kucoin_route(exchange, market, params):
    if _kucoin_uta_params(exchange, params) is None:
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
    return ambiguous


def _binance_spot_route(exchange, market, params):
    if exchange.safe_string(params, 'price') in ('mark', 'index', 'premiumIndex'):
        selector_conflict('price', params['price'], market['type'], 'market type')
    return False


def _kraken_futures_route(exchange, market, params):
    if 'price_type' not in params:
        return False
    expected = 'spot' if params.get('price') == 'index' else params.get('price') or 'trade'
    return params['price_type'] != expected


_BINANCE_SPOT = SelectorRules(check_route=_binance_spot_route)
_KUCOIN = SelectorRules(period_key=_kucoin_period, check_route=_kucoin_route)
_MARKET_TYPES = ('spot', 'margin', 'swap', 'future', 'option')

_BINANCE_WINDOW = PageWindow('startTime', 'endTime', ('until',), 1000)
_BYBIT_WINDOW = PageWindow('start', 'end', ('end',), 1000, right_alias='till')

# Entries with no market type supply exchange-wide properties. Market entries
# override only the supplied fields, including an explicit False or None.
_MARKETS = {
    ('bequant', None): dict(page_size=1000),
    ('bibox', None): dict(page_size=1000),
    ('binance', None): dict(page_size=1000, window=_BINANCE_WINDOW,
                            alias_market_type=binance_market_type),
    ('binance', 'spot'): dict(selectors=_BINANCE_SPOT,
                              history=HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD),
                              spot_history=SpotHistory(binance_spot_lookup, binance_bounds)),
    ('binance', 'option'): dict(candle_response=CandleResponseCheck(('eapiPublicGetKlines',), binance_option_candles)),
    ('binancecoinm', None): dict(page_size=500, window=_BINANCE_WINDOW,
                                 alias_market_type=binance_market_type),
    ('binanceusdm', None): dict(page_size=1500, window=_BINANCE_WINDOW,
                                alias_market_type=binance_market_type),
    ('binanceus', None): dict(alias_market_type=binance_market_type),
    ('binanceus', 'spot'): dict(selectors=_BINANCE_SPOT),
    ('bybit', None): dict(selectors=SelectorRules(check_route=_bybit_route), window=_BYBIT_WINDOW,
                         candle_response=CandleResponseCheck(
        ('publicGetV5MarketKline', 'publicGetV5MarketMarkPriceKline',
         'publicGetV5MarketIndexPriceKline', 'publicGetV5MarketPremiumIndexPriceKline'),
        bybit_candles, require_for_cache=True)),
    ('bybit', 'spot'): dict(history=HistoryCapabilities(full_range=True, order=SelectionOrder.BACKWARD),
                            spot_history=SpotHistory(bybit_spot_lookup, bybit_bounds)),
    ('bitget', None): dict(selectors=SelectorRules(check_route=_bitget_route),
                            window=PageWindow('startTime', 'endTime', ('until',), 1000, adjust=bitget_window)),
    ('kucoin', None): dict(selectors=_KUCOIN),
    ('kucoinfutures', None): dict(selectors=_KUCOIN),
    ('coinbase', None): dict(selectors=SelectorRules(symbol_id_key='product_id')),
    ('okx', None): dict(selectors=SelectorRules(period_key='bar'), candle_options=(('timezone', 'UTC'),),
                       window=PageWindow('before', 'after', (), okx_capacity, inclusive=False, forward_unified=False)),
    ('bitstamp', None): dict(selectors=SelectorRules(period_key='step'),
                             candle_response=CandleResponseCheck(('publicGetOhlcPair',), bitstamp_candles)),
    ('interactivebrokers', None): dict(selectors=SelectorRules(period_key='bar', symbol_id_key='conid')),
    ('bingx', 'spot'): dict(candle_timezone=0),
    ('hyperliquid', None): dict(selectors=SelectorRules(envelope_key='req')),
    ('krakenfutures', None): dict(selectors=SelectorRules(check_route=_kraken_futures_route)),
}


def market_properties(key):
    exchange, market = key
    common = _MARKETS.get((exchange, None), {})
    return MarketProperties(**(common if market is None else common | _MARKETS.get(key, {})))


def validate_common_ccxt_params(exchange_name, params):
    """Reject reserved public fields before discovery or any cached result."""
    if not params:
        return
    _reject_selectors(params, _RESERVED_SELECTORS)
    for key in ('timeZone', 'defaultTimeZone'):
        if key in params:
            raise LTIExceptionBadParameterValue(
                f'exchange_params {key} is reserved because CCXT candles use UTC. Please remove {key}')
    envelope = market_properties((exchange_name, None)).selectors.envelope_key
    if envelope is not None and envelope in params:
        raise LTIExceptionBadParameterValue(
            f'exchange_params {envelope} is reserved. Use the LTI symbol, timeframe, time_begin and time_end arguments')


class _HistoryCapabilitiesView(MutableMapping):
    """Expose just the measured fields, preserving manual rules on updates."""

    def __getitem__(self, key):
        return _MARKETS[key]['history']

    def __setitem__(self, key, history):
        _MARKETS.setdefault(key, {})['history'] = history

    def __delitem__(self, key):
        entry = _MARKETS[key]
        del entry['history']
        if not entry:
            del _MARKETS[key]

    def __iter__(self):
        return (key for key, properties in _MARKETS.items() if 'history' in properties)

    def __len__(self):
        return sum(1 for _ in self)


HISTORY_CAPABILITIES = _HistoryCapabilitiesView()


def _session_flag(value):
    if type(value) is bool:
        return value
    if type(value) in (str, int) and str(value).lower() in ('true', 'false', '1', '0'):
        return str(value).lower() in ('true', '1')
    raise LTIExceptionBadParameterValue('Invalid candle outsideRth')


@dataclass(frozen=True)
class SeriesProperty:
    name: str
    keys: tuple
    default: object
    normalize: Callable


def _price(value):
    return {
        'LTP': 'trade', 'Last': 'trade', 'last': 'trade', 'trades': 'trade',
        'Mark': 'mark', 'MARK_PRICE': 'mark', 'mark-prices': 'mark',
        'Index': 'index', 'index-prices': 'index', 'underlying': 'index',
    }.get(value, value)


def _text(value):
    if not isinstance(value, str):
        raise LTIExceptionBadParameterValue('Invalid candle series selector')
    return value


_TRADE_PRICE = SeriesProperty('price', ('price',), 'trade', _text)
_KUCOIN_PRICE = SeriesProperty('price', ('price',), None, _text)
_CONTRACT_PRICE = {
    'aster', 'backpack', 'bequant', 'bingx', 'binance', 'binancecoinm', 'binanceusdm', 'bitget',
    'btse', 'bybit', 'cryptocom', 'deepcoin', 'delta', 'gate', 'gateio', 'hitbtc', 'kraken',
    'kucoin', 'kucoinfutures', 'mexc', 'mudrex', 'okx', 'tokocrypto', 'toobit', 'weex',
}
for _exchange in _CONTRACT_PRICE:
    for _market in ('swap', 'future'):
        _MARKETS.setdefault((_exchange, _market), {})['series'] = (_TRADE_PRICE,)

for _market in ('swap', 'future'):
    _MARKETS[('mexc', _market)]['series'] = (SeriesProperty('price', ('price',), 'default', _text),)
    for _exchange in ('kucoin', 'kucoinfutures'):
        _MARKETS[(_exchange, _market)]['series'] = (_KUCOIN_PRICE,)
    _MARKETS.setdefault(('htx', _market), {})['series'] = (SeriesProperty('price', ('priceType', 'price'), 'trade', _text),)
    for _exchange in ('zebpay', 'grvt'):
        _MARKETS.setdefault((_exchange, _market), {})['series'] = (
            SeriesProperty('price', ('priceType',), 'trade', lambda value: _price(_text(value))),)
_MARKETS[('kucoin', 'spot')] = dict(series=(_KUCOIN_PRICE,))
_MARKETS[('derive', None)] = dict(series=(_TRADE_PRICE,))


def _kraken_futures_price(value):
    return 'index' if value == 'spot' else _text(value)


_MARKETS[('krakenfutures', None)]['series'] = (
    SeriesProperty('price', ('price',), 'trade', _kraken_futures_price),
)


def _named_price(value):
    return _price(_text(value))


_MARKETS[('paradex', None)] = dict(series=(SeriesProperty('price', ('price',), 'trade', _named_price),))
_MARKETS[('extended', None)] = dict(series=(
    SeriesProperty('price', ('candleType', 'price'), 'trade', _named_price),
))
for _market in ('spot', 'swap', 'rfq'):
    _MARKETS.setdefault(('backpack', _market), {})['series'] = (
        SeriesProperty('price', ('priceType', 'price'), 'trade', _named_price),
        SeriesProperty('source', ('source',), 'External' if _market == 'rfq' else 'Venue', _text),
    )

_MARKETS[('alpaca', 'spot')] = dict(series=(SeriesProperty('loc', ('loc',), 'us', _text),))
_MARKETS[('interactivebrokers', None)]['series'] = (
    SeriesProperty('source', ('source',), 'Last', _text),
    SeriesProperty('outsideRth', ('outsideRth',), False, _session_flag),
)


def series_params(exchange, market_type, params, *, symbol=''):
    if exchange == 'backpack' and '.RFQ/' in symbol:
        market_type = 'rfq'
    properties = market_properties((exchange, market_type))
    effective = []
    for prop in properties.series:
        requested = next((params[key] for key in prop.keys if params.get(key) is not None), None)
        if requested is None:
            continue
        value = prop.normalize(requested)
        if value != prop.default:
            effective.append((prop.name, value))
    return tuple(sorted(effective))


def request_series_params(exchange_name, market, params, *, exchange=None, bounds=False):
    """Validate public selectors and resolve the series before looking up its data."""
    properties = market_properties((exchange_name, market['type']))
    rules = properties.selectors
    kucoin = exchange_name in ('kucoin', 'kucoinfutures')
    needs_client = callable(rules.period_key) or rules.check_route is not None
    if exchange is None and params and needs_client:
        import ccxt

        # A local read needs only option metadata, without market discovery.
        with closing(getattr(ccxt, exchange_name)()) as client:
            return request_series_params(exchange_name, market, params, exchange=client, bounds=bounds)

    if params:
        rules.validate(exchange, market, params, properties.window)
        if exchange_name == 'bitget' and _bitget_product_is_ambiguous(exchange, market, params):
            return UNVERIFIED_SERIES
        if rules.check_route is not None:
            try:
                if rules.check_route(exchange, market, params):
                    return UNVERIFIED_SERIES
            except LTIExceptionBadParameterValue:
                if bounds:
                    raise
                return UNVERIFIED_SERIES

    if kucoin and exchange is not None:
        price = None
        request = _kucoin_uta_params(exchange, params)
        if request is not None:
            _, request = exchange.handle_option_bool_and_params(request, 'fetchOHLCV', 'paginate', False)
            _, request = exchange.handle_market_type_and_params('fetchOHLCV', market, request)
            price, _ = exchange.handle_option_string_and_params(request, 'fetchOHLCV', 'price')
        params = {'price': price}
    return series_params(exchange_name, market['type'], params, symbol=market['symbol'])


def stored_market(symbol, market_id):
    market_type = canonical_market_type(symbol)
    pair, _, suffix = symbol.partition(':')
    settle = suffix.split('-', 1)[0] or None
    linear = settle is not None and pair.rsplit('/', 1)[-1] == settle
    return {'symbol': symbol, 'id': market_id, 'type': market_type, market_type: True,
            'spot': market_type == 'spot', 'contract': settle is not None, 'settle': settle,
            'linear': linear, 'inverse': settle is not None and not linear}


def canonical_market_type(symbol):
    # A persisted unified name retains the market family. Any exchange-specific
    # distinctions needed by series selectors are declared in market_properties.
    if ':' not in symbol:
        return 'spot'
    suffix = symbol.rsplit(':', 1)[1]
    if '-' not in suffix:
        return 'swap'
    return 'option' if suffix.endswith(('-C', '-P')) else 'future'
