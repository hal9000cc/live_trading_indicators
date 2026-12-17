"""CCXT history search capabilities and active request selectors by market.

The checker measures only the history capabilities. Selector rules come
from the CCXT request semantics and apply even to markets without measured
history capabilities.
"""

from collections.abc import MutableMapping
from contextlib import closing
from dataclasses import dataclass, replace
import re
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
    symbol_id_key: str | Callable | None = None
    strict_market_id: bool = False
    readable_spot_symbol: bool = False
    check_route: Callable | None = None

    def native_market(self, market, params):
        if callable(self.symbol_id_key):
            return self.symbol_id_key(market, params)
        return self.symbol_id_key, market['id']

    def diagnostic_market_keys(self, native_key):
        # Bounds also diagnose customary catalogue selectors on routes
        # without an explicit wire rule.
        return dict.fromkeys(('symbol', 'pair', 'instId', 'currency_pair', native_key))

    def period(self, exchange, market, params):
        if self.period_for_request is not None:
            return self.period_for_request(exchange, market, params)
        return PeriodSelector(self.period_key, exchange.timeframes or {}, exclusive=False)

    def matches(self, exchange, market, timeframe, params):
        if self.check_route is not None and self.check_route(exchange, market, params):
            return False
        period = self.period(exchange, market, params)
        if period.ambiguous:
            return False
        if period.key not in params:
            return True
        expected = period.codes.get(str(timeframe), str(timeframe))
        return _wire_value_matches(params[period.key], expected)


def _wire_value_matches(value, expected):
    return expected is not None and type(value) in (str, int) and str(value) == str(expected)


@dataclass(frozen=True)
class MarketProperties:
    selectors: SelectorRules = SelectorRules()
    history: HistoryCapabilities | None = None

    page_size: int = 500
    window: PageWindow | None = None
    spot_history: SpotHistory | None = None
    utc_spot_history: bool = False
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
    return PeriodSelector('granularity', exchange.options.get('timeframes', {}).get('swap', {}), exclusive=False)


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
    if price in _KUCOIN_PRICE_SUFFIX and params.get('symbol') == market['id']:
        selector_conflict('symbol', params['symbol'], price, 'price series')
    return ambiguous


_KUCOIN_PRICE_SUFFIX = {'mark': '-mark-price', 'index': '-index-price', 'premiumIndex': '-premium-index'}


def _kucoin_market(market, params):
    price = params.get('price')
    market_id = market['id']
    if market_id is not None and isinstance(price, str):
        market_id += _KUCOIN_PRICE_SUFFIX.get(price, '')
    return 'symbol', market_id


def _binance_market(market, params):
    market_id = market['id']
    if params.get('price') == 'index':
        return 'pair', market_id.split('_', 1)[0] if market_id is not None else None
    return 'symbol', market_id


def _binance_spot_route(exchange, market, params):
    if exchange.safe_string(params, 'price') in ('mark', 'index', 'premiumIndex'):
        selector_conflict('price', params['price'], market['type'], 'market type')
    return False


def _htx_market(market, params):
    key = 'contract_code' if market.get('swap') or market.get('linear') else 'symbol'
    return key, market['id']


def _mexc_period(exchange, market, params):
    return PeriodSelector('interval', exchange.options['timeframes'].get(market['type'], {}))


def _okx_period(exchange, market, params):
    codes = exchange.timeframes or {}
    if exchange.options.get('fetchOHLCV', {}).get('timezone', 'UTC') == 'UTC':
        codes = {name: code + 'utc' if exchange.parse_timeframe(name) >= 21600 else code
                 for name, code in codes.items()}
    return PeriodSelector('bar', codes, exclusive=False)


def _okx_market(market, params):
    market_id = market['id']
    if params.get('price') == 'index':
        market_id = (market.get('info') or {}).get('instFamily')
        if market_id is None and market['id'] is not None:
            market_id = '-'.join(market['id'].split('-')[:2])
    return 'instId', market_id


def _kraken_futures_route(exchange, market, params):
    if 'price_type' not in params:
        return False
    expected = 'spot' if params.get('price') == 'index' else params.get('price') or 'trade'
    return params['price_type'] != expected


_INTERVAL = SelectorRules(period_key='interval', symbol_id_key='symbol')
_BINANCE = replace(_INTERVAL, symbol_id_key=_binance_market)
_BYBIT = replace(_INTERVAL, check_route=_bybit_route)
_BITGET = SelectorRules(period_for_request=_bitget_period, check_route=_bitget_route, symbol_id_key='symbol')
_KUCOIN = SelectorRules(period_for_request=_kucoin_period, check_route=_kucoin_route, symbol_id_key=_kucoin_market)
_COINBASE = SelectorRules(period_key='granularity', native_period_only=True,
                          symbol_id_key='product_id', strict_market_id=True)
_MARKET_TYPES = ('spot', 'margin', 'swap', 'future', 'option')

_BINANCE_WINDOW = PageWindow('startTime', 'endTime', ('until',), 1000)
_BYBIT_WINDOW = PageWindow('start', 'end', ('end',), 1000, right_alias='till')

# Entries with no market type supply exchange-wide properties. Market entries
# override only the supplied fields, including an explicit False or None.
_MARKETS = {
    ('bequant', None): dict(page_size=1000),
    ('bibox', None): dict(page_size=1000),
    ('binance', None): dict(selectors=_BINANCE, page_size=1000, window=_BINANCE_WINDOW,
                            alias_market_type=binance_market_type),
    ('binance', 'spot'): dict(selectors=replace(_BINANCE, check_route=_binance_spot_route),
                              history=HistoryCapabilities(full_range=True, order=SelectionOrder.FORWARD),
                              spot_history=SpotHistory(binance_spot_lookup, binance_bounds), utc_spot_history=True),
    ('binance', 'option'): dict(candle_response=CandleResponseCheck(('eapiPublicGetKlines',), binance_option_candles)),
    ('binancecoinm', None): dict(selectors=_BINANCE, page_size=500, window=_BINANCE_WINDOW,
                                 alias_market_type=binance_market_type),
    ('binanceusdm', None): dict(selectors=_BINANCE, page_size=1500, window=_BINANCE_WINDOW,
                                alias_market_type=binance_market_type),
    ('binanceus', None): dict(selectors=_BINANCE, alias_market_type=binance_market_type),
    ('binanceus', 'spot'): dict(selectors=replace(_BINANCE, check_route=_binance_spot_route)),
    ('bybit', None): dict(selectors=_BYBIT, window=_BYBIT_WINDOW, candle_response=CandleResponseCheck(
        ('publicGetV5MarketKline', 'publicGetV5MarketMarkPriceKline',
         'publicGetV5MarketIndexPriceKline', 'publicGetV5MarketPremiumIndexPriceKline'),
        bybit_candles, require_for_cache=True)),
    ('bybit', 'spot'): dict(history=HistoryCapabilities(full_range=True, order=SelectionOrder.BACKWARD),
                            spot_history=SpotHistory(bybit_spot_lookup, bybit_bounds)),
    ('bitget', None): dict(selectors=_BITGET, window=PageWindow('startTime', 'endTime', ('until',), 1000,
                                                              adjust=bitget_window)),
    ('bitget', 'spot'): dict(selectors=replace(_BITGET, readable_spot_symbol=True)),
    ('kucoin', 'spot'): dict(selectors=_KUCOIN),
    ('kucoin', 'swap'): dict(selectors=_KUCOIN),
    ('kucoin', 'future'): dict(selectors=_KUCOIN),
    ('coinbase', None): dict(selectors=_COINBASE),
    ('kraken', None): dict(selectors=replace(_INTERVAL, symbol_id_key='pair')),
    ('okx', None): dict(selectors=SelectorRules(period_for_request=_okx_period, symbol_id_key=_okx_market),
                       window=PageWindow('before', 'after', (), okx_capacity, inclusive=False, forward_unified=False)),
    ('bitstamp', None): dict(selectors=SelectorRules(period_key='step', symbol_id_key='pair'),
                            candle_response=CandleResponseCheck(
        ('publicGetOhlcPair',), bitstamp_candles)),
    ('interactivebrokers', None): dict(selectors=SelectorRules(period_key='bar', symbol_id_key='conid')),
    ('bingx', None): dict(selectors=_INTERVAL),
    ('gate', 'spot'): dict(selectors=replace(_INTERVAL, symbol_id_key='currency_pair')),
    ('krakenfutures', None): dict(selectors=replace(_INTERVAL, check_route=_kraken_futures_route)),
    ('mexc', None): dict(selectors=SelectorRules(period_for_request=_mexc_period, symbol_id_key='symbol')),
    ('htx', None): dict(selectors=SelectorRules(period_key='period', symbol_id_key=_htx_market)),
}


def market_properties(key):
    exchange, market = key
    common = _MARKETS.get((exchange, None), {})
    return MarketProperties(**(common if market is None else common | _MARKETS.get(key, {})))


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


def _candle_timezone(value):
    if type(value) not in (int, str):
        raise LTIExceptionBadParameterValue('Invalid candle timeZone')
    match = re.fullmatch(r'([+-]?)(\d{1,2})(?::([0-5]\d))?', str(value))
    if not match:
        raise LTIExceptionBadParameterValue('Invalid candle timeZone')
    sign, hours, minutes = match.groups()
    offset = int(hours) * 60 + int(minutes or 0)
    return -offset if sign == '-' else offset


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
_CANDLE_TIMEZONE = SeriesProperty('timeZone', ('timeZone',), 0, _candle_timezone)
_CONTRACT_PRICE = {
    'aster', 'backpack', 'bequant', 'bingx', 'binance', 'binancecoinm', 'binanceusdm', 'bitget',
    'btse', 'bybit', 'cryptocom', 'deepcoin', 'delta', 'gate', 'gateio', 'hitbtc', 'kraken',
    'kucoin', 'kucoinfutures', 'mexc', 'mudrex', 'okx', 'tokocrypto', 'toobit', 'weex',
}
for _exchange in _CONTRACT_PRICE:
    for _market in ('swap', 'future'):
        _MARKETS.setdefault((_exchange, _market), {})['series'] = (_TRADE_PRICE,)

for _exchange in ('binance', 'binanceus', 'bingx'):
    _MARKETS.setdefault((_exchange, 'spot'), {})['series'] = (_CANDLE_TIMEZONE,)

for _market in ('swap', 'future'):
    _MARKETS[('mexc', _market)]['series'] = (SeriesProperty('price', ('price',), 'default', _text),)
    _MARKETS[('kucoin', _market)]['series'] = (_KUCOIN_PRICE,)
    _MARKETS.setdefault(('htx', _market), {})['series'] = (SeriesProperty('price', ('priceType', 'price'), 'trade', _text),)
    for _exchange in ('zebpay', 'grvt'):
        _MARKETS.setdefault((_exchange, _market), {})['series'] = (
            SeriesProperty('price', ('priceType',), 'trade', lambda value: _price(_text(value))),)
_MARKETS[('kucoin', 'spot')]['series'] = (_KUCOIN_PRICE,)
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


def request_matches_series(exchange_name, market, timeframe, params, *, exchange=None):
    """Check the declared native selectors before using the requested series."""
    rules = market_properties((exchange_name, market['type'])).selectors
    key, expected = rules.native_market(market, params)
    if key in params and not _wire_value_matches(params[key], expected):
        return False
    if not params or not (rules.period_key in params or rules.period_for_request or rules.check_route):
        return True

    def matches(client):
        try:
            return rules.matches(client, market, timeframe, params)
        except LTIExceptionBadParameterValue:
            # history_bounds keeps its conflict diagnostics. Ordinary OHLCV
            # forwards the override and keeps the response out of this series.
            return False

    if exchange is not None:
        return matches(exchange)
    import ccxt

    # The local path only needs default option and timeframe metadata. It
    # never loads markets or calls a transport.
    with closing(getattr(ccxt, exchange_name)()) as client:
        return matches(client)


def stored_market(symbol, market_id):
    market_type = canonical_market_type(symbol)
    pair, _, settlement = symbol.partition(':')
    linear = bool(settlement) and pair.rsplit('/', 1)[-1] == settlement.split('-', 1)[0]
    return {'symbol': symbol, 'id': market_id, 'type': market_type, market_type: True,
            'linear': linear, 'inverse': bool(settlement) and not linear}


def canonical_market_type(symbol):
    # A persisted unified name retains the market family. Any exchange-specific
    # distinctions needed by series selectors are declared in market_properties.
    if ':' not in symbol:
        return 'spot'
    suffix = symbol.rsplit(':', 1)[1]
    if '-' not in suffix:
        return 'swap'
    return 'option' if suffix.endswith(('-C', '-P')) else 'future'
