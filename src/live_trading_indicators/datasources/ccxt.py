import numpy as np
import logging
import re
import time
from copy import copy, deepcopy
from requests import Session
from packaging import version
import ccxt
from ..exceptions import *
from ..constants import TIME_TYPE, PRICE_TYPE, VOLUME_TYPE
from ..timeframe import Timeframe
from .online_source import OnlineSource
from .ccxt_capabilities import HISTORY_CAPABILITIES, SelectionOrder
from .history_bounds import (BUDGET, FetchBudget, HistoryRequestBudgetExhausted, UNKNOWN, GlobalLeftCache,
                             Probe, binary_global_left, binance_spot_bounds, bybit_spot_bounds, exact_bounds, known)

CCXT_VERSION_REQUIRED = '2.2.92'

MAX_LIMITS = {
    'bequant': 1000,
    'bibox': 1000,
    'binance': 1000,
    'binancecoinm': 500,
    'binanceusdm': 1500
}

# CCXT candle routes whose served right edge LTI can derive from the adapter's
# own 4.5.97 parameter rules. Each route decides that edge from the unified
# `until` (with route-specific aliases), from a native bound CCXT extends over
# the request, or from the limit CCXT resolves (okx without a native `after`).
# A planned page must send its own edge through that route's mechanism, and a
# route without a derivable edge stays on the generic first-N rules.
CANDLE_BOUND_PAGE_EXCHANGES = ('binance', 'binanceusdm', 'binancecoinm', 'bybit', 'bitget', 'okx')

BINANCE_FAMILY_WIRE_LIMIT = 1000   # binance.py clamps the wire limit to 1000
BYBIT_WIRE_LIMIT = 1000            # bybit.py sends `limit` unchanged, max 1000
OKX_WIRE_LIMIT = 300               # okx.py resolves min(limit, 300)
OKX_MARK_INDEX_WIRE_LIMIT = 100    # okx.py caps a mark/index request at 100
MILLISECONDS_IN_DAY = 86_400_000

# Bitget v2 candle endpoints as transpiled in CCXT 4.5.97: each reply is
# aligned to endTime. The recent endpoint also honors startTime and counts an
# opening exactly at endTime into the served page; the history endpoint
# ignores startTime and serves only openings strictly before endTime.
BITGET_RECENT_CAPACITY = 1000
BITGET_HISTORY_CAPACITY = 200
BITGET_UTA_HISTORY_CAPACITY = 100
BITGET_HISTORY_MAX_SPAN = 90 * MILLISECONDS_IN_DAY  # contract start-end window cap

HISTORY_START = '2010-01-01'

_HISTORY_SPOT_STRATEGIES = {
    ('binance', 'spot'): binance_spot_bounds,
    ('bybit', 'spot'): bybit_spot_bounds,
}


def _normalized_symbol(value):
    return re.sub(r'[/\-_:]', '', str(value)).upper()


def _duration_candidates(value):
    # Plausible millisecond durations of one selector value. A bare number has
    # no forced grammar here, so both second and minute readings stay open;
    # a calendar month never equals a fixed step. None means unparseable.
    text = str(value)
    if text.endswith('utc'):
        text = text[:-3]
    match = re.fullmatch(r'(\d+)(min|s|m|h|H|d|D|w|W|M)?', text)
    if match is None:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    if unit is None:
        return {amount * 1000, amount * 60_000}
    if unit == 'M':
        return 'calendar'
    return {amount * {'min': 60_000, 's': 1000, 'm': 60_000, 'h': 3_600_000,
                      'd': 86_400_000, 'w': 604_800_000}[unit.lower()]}


_HISTORY_MARKET_SPOT_WORDS = frozenset(('spot',))
_HISTORY_MARKET_CONTRACT_WORDS = frozenset(('linear', 'inverse', 'future', 'futures', 'swap',
                                            'option', 'usdt-futures', 'coin-futures',
                                            'usdc-futures'))
_HISTORY_PAIR_PATTERN = re.compile(r'[A-Z][A-Z0-9]{2,}')

if version.parse(ccxt.__version__) < version.parse(CCXT_VERSION_REQUIRED):
    raise LTIException(f'Requires a version of ccxt at least {CCXT_VERSION_REQUIRED}')


def get_source(config, datasource_id, exchange_params):
    return CCXTSource(config, datasource_id, exchange_params)


class CCXTSource(OnlineSource):

    def __init__(self, config, datasource_full_name, extra_exchange_params):

        name_patrs = datasource_full_name.split('.')

        if len(name_patrs) != 2 or name_patrs[0] != 'ccxt':
            raise LTIExceptionBadDatasource(datasource_full_name)

        self.exchange_name = name_patrs[1]
        self.exchange = getattr(ccxt, self.exchange_name)()
        self._history_request_timeout = config.get('request_timeout')
        self.history_start = np.datetime64(HISTORY_START)
        self.request_trys = int(config['request_trys'])
        self.request_retry_delay = float(config['request_retry_delay'])
        self._history_left = GlobalLeftCache()

        self.limit_max = MAX_LIMITS.get(self.exchange_name, 500)
        if extra_exchange_params:
            self.limit_max = extra_exchange_params.get('limit', self.limit_max)
            self.exchange_params = {key: val for key, val in extra_exchange_params.items() if key != 'limit'}
        else:
            self.exchange_params = {}

        # Fake clients used by the adapter test infrastructure do not run the CCXT
        # request machinery, so route-modelled page bounds are served only to real
        # instances. A real client on an unmodelled route still answers with the
        # first openings after `since`, which is all the generic path may assume.
        self._real_ccxt_client = isinstance(self.exchange, ccxt.Exchange)
        self._bounded_pages = (self.exchange_name in CANDLE_BOUND_PAGE_EXCHANGES and
                               self._real_ccxt_client)

        self.timeframes = None

        exchange_timeframes = self.exchange.timeframes
        if exchange_timeframes is not None:
            self.timeframes = set()
            for str_timeframe in exchange_timeframes:
                try:
                    timeframe = Timeframe.cast(str_timeframe)
                    self.timeframes.add(timeframe)
                except:
                    pass

    def datasource_name(self):
        return f'ccxt.{self.exchange_name}'

    @staticmethod
    def get_timeframe_ccxt(timeframe):
        return str(timeframe)

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        # Custom CCXT params can select a different series or change the time grid.
        if self.exchange_params:
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end)

        # One budget counts every exchange.fetch of this call: the market
        # lookup, the strategy pages and the CCXT retries that re-enter the
        # seam. Redirect hops below a single fetch are not counted.
        budget = FetchBudget(BUDGET)
        saved_fetch = budget.install(self.exchange)
        try:
            market = self._history_bounds_spot_market(symbol)
            if market is None:
                # The market lookup above already paid into this budget, and
                # the generic clone inherits the counting seam.
                return self._generic_history_bounds(symbol, timeframe, time_begin, time_end, spent=budget)
            strategy = _HISTORY_SPOT_STRATEGIES[self.exchange_name, 'spot']
            capabilities = HISTORY_CAPABILITIES.get((self.exchange_name, 'spot'))

            probe = Probe(lambda tf, start, end, limit: self._history_bounds_page(market['id'], tf, start, end, limit),
                          budget=budget)
            key = (self.exchange_name, 'spot', market['id'], timeframe, series)
            if strategy is bybit_spot_bounds:
                return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at,
                                max(1, min(self.limit_max, 1000)), capabilities)
            return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at,
                            capabilities)
        except HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            budget.restore(self.exchange, saved_fetch)

    def _classify_selector_params(self, symbol, timeframe):
        # Compares the caller's own selector parameters with the series this
        # call asks about. An established contradiction raises; a selector
        # whose value cannot be compared leaves the request ambiguous, which
        # stays unknown without probing. An unknown parameter alone is never
        # a contradiction. Ordinary OHLCV loading is not affected.
        ambiguous = False
        symbol_key = _normalized_symbol(symbol)
        for key in ('symbol', 'pair', 'instId', 'currency_pair'):
            if key not in self.exchange_params:
                continue
            value = self.exchange_params[key]
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                ambiguous = True
                continue
            normalized = _normalized_symbol(value)
            if normalized == symbol_key:
                continue
            if _HISTORY_PAIR_PATTERN.fullmatch(normalized):
                raise LTIExceptionBadParameterValue(
                    f'exchange_params {key}={value!s} contradicts the requested symbol {symbol!s}')
            ambiguous = True

        for key in ('interval', 'granularity', 'bar', 'timeframe', 'step'):
            if key not in self.exchange_params:
                continue
            value = self.exchange_params[key]
            parsed = _duration_candidates(value) if key != 'step' else self._step_candidates(value)
            if parsed is None:
                ambiguous = True
                continue
            if timeframe.is_calendar:
                if str(value).lower() in (str(timeframe).lower(), str(timeframe).lower() + 'utc'):
                    continue
                if parsed != 'calendar':
                    raise LTIExceptionBadParameterValue(
                        f'exchange_params {key}={value!s} contradicts the requested timeframe {timeframe!s}')
                ambiguous = True
                continue
            if parsed == 'calendar':
                raise LTIExceptionBadParameterValue(
                    f'exchange_params {key}={value!s} contradicts the requested timeframe {timeframe!s}')
            if timeframe.value in parsed:
                # A value that fits the request only because several unit
                # grammars remain open is an equivalence without proof.
                if len(parsed) == 1:
                    continue
                ambiguous = True
                continue
            raise LTIExceptionBadParameterValue(
                f'exchange_params {key}={value!s} contradicts the requested timeframe {timeframe!s}')
        return 'ambiguous' if ambiguous else None

    @staticmethod
    def _step_candidates(value):
        # Bitstamp reads `step` as plain seconds, so a bare number there has
        # exactly one grammar.
        if str(value).isdigit():
            return {int(value) * 1000}
        return None

    def _classify_market_type_params(self, market):
        # Family selectors decide the served market type before CCXT builds
        # the request, so a value that cannot belong to the resolved market
        # contradicts the call, and one that cannot be classified leaves it
        # ambiguous.
        market_type = market.get('type')
        for key in ('category', 'productType'):
            if key not in self.exchange_params:
                continue
            value = self.exchange_params[key]
            if not isinstance(value, str):
                return 'ambiguous'
            word = value.strip().lower()
            asserts_spot = word in _HISTORY_MARKET_SPOT_WORDS
            asserts_contract = word in _HISTORY_MARKET_CONTRACT_WORDS
            if not (asserts_spot or asserts_contract):
                return 'ambiguous'
            if asserts_spot != (market_type == 'spot'):
                raise LTIExceptionBadParameterValue(
                    f'exchange_params {key}={value!s} contradicts the market type '
                    f'{market_type!s} of the requested symbol {market["symbol"]!s}')
        if self.exchange_name == 'bitget' and market.get('swap') and 'kLineType' in self.exchange_params:
            value = self.exchange_params['kLineType']
            price = self.exchange_params.get('price') or 'trade'
            if not isinstance(value, str) or value not in ('trade', 'mark', 'index'):
                return 'ambiguous'
            if value != price:
                raise LTIExceptionBadParameterValue(
                    f'exchange_params kLineType={value!s} contradicts the requested candle type {price!s}')
        return None

    def _generic_history_bounds(self, symbol, timeframe, time_begin, time_end, spent=None):
        # An unambiguous request trusts the normalized fetch_ohlcv result of
        # any CCXT exchange that supports the method: LTI does not re-check
        # routes, URLs or raw bodies here, and the candle rules in Probe
        # carry the proof. Generic market discovery may also fan out; every
        # exchange.fetch of the throw-away clone pays into one budget, while
        # CCXT's normal OHLCV settings and markets stay separate.
        if self.exchange_params and self._classify_selector_params(symbol, timeframe) == 'ambiguous':
            return UNKNOWN

        exchange = copy(self.exchange)
        # CCXT's destructor closes its session. A copied exchange must own a
        # separate transport, including when discovery or a probe raises.
        exchange.session = None
        # Strip an inherited bounds wrapper if the strategy path delegated here
        # while counting: the clone must fetch through its own transport and
        # pay into the shared budget exactly once.
        exchange.__dict__.pop('fetch', None)
        if self.exchange.session is not None:
            exchange.session = Session()
            exchange.session.__setstate__(deepcopy(self.exchange.session.__getstate__()))
        exchange.options = deepcopy(exchange.options)
        # A fetch-history log on the source client must not absorb entries
        # recorded by the throw-away clone, in either direction.
        if isinstance(getattr(exchange, 'fetch_history_cache', None), list):
            exchange.fetch_history_cache = list(exchange.fetch_history_cache)
        if self._history_request_timeout is not None:
            exchange.timeout = min(exchange.timeout, int(float(self._history_request_timeout) * 1000))

        budget = spent if spent is not None else FetchBudget(BUDGET)
        saved_fetch = budget.install(exchange)
        try:
            exchange.load_markets()
            market = exchange.market(symbol)
            if self.exchange_params and self._classify_market_type_params(market) == 'ambiguous':
                return UNKNOWN

            def request(tf, start, end, limit):
                # CCXT builds the wire window itself from since, limit and the
                # caller's own untouched params; the probe answers only for
                # the candles this normalized call actually returned.
                return exchange.fetch_ohlcv(symbol, self.get_timeframe_ccxt(tf), start, limit,
                                            params=dict(self.exchange_params))

            if time_begin is not None:
                return exact_bounds(Probe(request, budget=budget), timeframe, time_begin, time_end)

            # A global claim requires the declared limit=1 window on this exact
            # market. Custom selectors may alter the route or window.
            capability = HISTORY_CAPABILITIES.get((self.exchange_name, market.get('type')))
            if self.exchange_params or capability is None or not capability.full_range:
                return UNKNOWN

            def window(tf, start, end, limit):
                return exchange.fetch_ohlcv(symbol, self.get_timeframe_ccxt(tf), start, limit,
                                            params={'until': end})

            probe = Probe(window, budget=budget)
            if capability.order is SelectionOrder.FORWARD:
                page = probe.page(timeframe, 0, time_end, 1)
                first = page[0] if page else None
            else:
                first = binary_global_left(probe, timeframe, time_end)
            if first is not None and probe.exact(timeframe, time_end):
                return known(first, time_end)
            return UNKNOWN
        except HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            budget.restore(exchange, saved_fetch)
            exchange.close()
            exchange.session = None

    def _history_bounds_spot_market(self, symbol):
        if (self.exchange_name, 'spot') not in _HISTORY_SPOT_STRATEGIES:
            return None
        if self.exchange.markets:
            market = self.exchange.market(symbol)
            return market if market['type'] == 'spot' else None

        # Resolve a unified spot symbol without loading unrelated derivative
        # markets (some CCXT loaders also paginate those markets).
        parts = symbol.split('/')
        if len(parts) == 2 and all(part.isascii() and part.isalnum() for part in parts):
            base, quote = parts
            market_id = base + quote
            if self.exchange_name == 'binance':
                try:
                    reply = self.exchange.publicGetExchangeInfo({'symbol': market_id})
                except ccxt.BadSymbol:
                    raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}') from None
                if any((m['symbol'], m['baseAsset'], m['quoteAsset']) == (market_id, base, quote)
                       for m in reply['symbols']):
                    return {'id': market_id, 'type': 'spot'}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')
            if self.exchange_name == 'bybit':
                reply = self.exchange.publicGetV5MarketInstrumentsInfo({'category': 'spot', 'symbol': market_id})
                if any((m['symbol'], m['baseCoin'], m['quoteCoin']) == (market_id, base, quote)
                       for m in reply['result']['list']):
                    return {'id': market_id, 'type': 'spot'}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')

        return None

    def _history_bounds_page(self, symbol, timeframe, start_ms, end_ms, limit):
        interval = self.exchange.timeframes[self.get_timeframe_ccxt(timeframe)]
        params = {'symbol': symbol, 'interval': interval, 'limit': limit}
        if self.exchange_name == 'binance':
            if start_ms is not None:
                params['startTime'] = start_ms
            if end_ms is not None:
                params['endTime'] = end_ms
            return self.exchange.publicGetKlines(params)

        params['category'] = 'spot'
        if start_ms is not None:
            params['start'] = start_ms
        if end_ms is not None:
            params['end'] = end_ms
        response = self.exchange.publicGetV5MarketKline(params)
        if not isinstance(response, dict):
            return None
        result = response.get('result')
        if (response.get('retCode') != 0 or not isinstance(result, dict) or result.get('category') != 'spot'
                or result.get('symbol') != symbol):
            return None
        return result.get('list')

    @staticmethod
    def _time_ms(time):
        return int(time.astype('datetime64[ms]').astype(np.int64))

    @staticmethod
    def _shift(time, milliseconds):
        return (time.astype(np.int64) + milliseconds).astype(TIME_TYPE)

    # The keys that decide the effective right bound, mirroring CCXT 4.5.97:
    # the native request key (endTime/end/after) is extended over the built
    # request and wins over the unified `until`; bybit.py resolves the alias
    # `till` only when `until` itself is unreadable (safe_integer_2). Values
    # are read with the same CCXT resolvers, so a numeric string bound is not
    # silently dropped and an overflow like `until='inf'` falls through to the
    # next alias. An unreadable value stays with CCXT and the read loses the
    # LTI window claim instead of guessing a bound.
    _RIGHT_KEYS = {
        'binance': ('endTime', 'until', None),
        'binanceusdm': ('endTime', 'until', None),
        'binancecoinm': ('endTime', 'until', None),
        'bybit': ('end', 'until', 'till'),
        'bitget': ('endTime', 'until', None),
        'okx': ('after', 'until', None),
    }
    # A native left-edge key moves the wire window away from `since`; LTI does
    # not model that request shape and serves it through the generic first-N
    # rules with the params untouched.
    _LEFT_EDGE_KEYS = {'binance': 'startTime', 'binanceusdm': 'startTime',
                       'binancecoinm': 'startTime', 'bybit': 'start', 'bitget': 'startTime',
                       'okx': 'before'}

    # A present right or left edge key whose value cannot be read as a CCXT
    # timestamp; requests then carry no planned window at all.
    _UNKNOWN_RIGHT = object()

    @staticmethod
    def _planning_client(source_exchange, exchange):
        # A page plan describes what one specific client will send, so it reads
        # options and market metadata from that client. The bounds probe plans on
        # its own copy, which resolved markets inside the probe budget; loading
        # plans on the client it fetches with.
        return source_exchange if exchange is None else exchange

    def _paginate_requested(self, params, exchange=None):
        # Resolve delegated pagination through CCXT's own fetchOHLCV option
        # machinery (handleOptionBoolAndParams: params over caller-method and
        # method options over exchange-wide ones, 'true'/'false' spellings
        # included) instead of an ad-hoc key chain, so the mode matches the one
        # the client will act on. An unreadable option value raises the same
        # BadRequest CCXT raises in the call itself. Returns (mode, params)
        # where mode=None marks a client without the resolver: the user's
        # params then keep a compatible untouched call and LTI claims no
        # bounded coverage.
        client = self._planning_client(self.exchange, exchange)
        resolver = getattr(client, 'handle_option_bool_and_params', None)
        if not callable(resolver):
            return None, dict(params)
        value, params_clean = resolver(dict(params), 'fetchOHLCV', 'paginate', False)
        return value is True, params_clean

    def _resolve_user_right(self, params, exchange=None):
        # Returns (bound_ms, native_field_or_unified_key, from_unified) for the
        # effective right bound, None when no route right key is present, or
        # _UNKNOWN_RIGHT when a present key cannot be modelled.
        client = self._planning_client(self.exchange, exchange)
        native_key, until_key, alias_key = self._RIGHT_KEYS[self.exchange_name]
        if self._LEFT_EDGE_KEYS[self.exchange_name] in params:
            return self._UNKNOWN_RIGHT
        if params.get(native_key) is not None:
            # A native bound wins on the wire; LTI may only model it when CCXT
            # reads it as a timestamp, an arbitrary native string format is not
            # guaranteed to be a valid server value.
            value = client.safe_integer(params, native_key)
            return self._UNKNOWN_RIGHT if value is None else (value, native_key, False)
        has_unified = params.get(until_key) is not None
        has_alias = alias_key is not None and params.get(alias_key) is not None
        if not has_unified and not has_alias:
            return None
        if alias_key is None:
            value = client.safe_integer(params, until_key)
        else:
            resolver_2 = getattr(client, 'safe_integer_2', None)
            if callable(resolver_2):
                value = resolver_2(params, until_key, alias_key)
            else:
                # Same alias fallthrough without the pair resolver.
                value = client.safe_integer(params, until_key)
                if value is None:
                    value = client.safe_integer(params, alias_key)
        if value is None:
            return self._UNKNOWN_RIGHT
        return (value, until_key, True)

    def _bitget_history_endpoint(self, timeframe_ccxt, since_time, params, exchange=None):
        # Mirror the CCXT 4.5.97 bitget endpoint routing: the flag is a strict
        # boolean read of the user params (safe_bool, default False), and
        # candles that opened before the per-timeframe recent window come from
        # the history endpoint.
        client = self._planning_client(self.exchange, exchange)
        if client.safe_bool(params, 'useHistoryEndpoint', False) is True:
            return True
        options = getattr(client, 'options', None) or {}
        fetch_options = client.safe_dict(options, 'fetchOHLCV', {})
        recent_days_map = client.safe_dict(fetch_options, 'maxRecentDaysPerTimeframe', {})
        recent_days = client.safe_integer(recent_days_map, timeframe_ccxt)
        if recent_days is None:
            return False
        return (self._time_ms(since_time) <= client.milliseconds()
                - (recent_days - 1) * MILLISECONDS_IN_DAY)

    def _bitget_per_timeframe_limit(self, timeframe_ccxt, symbol, exchange=None):
        client = self._planning_client(self.exchange, exchange)
        options = getattr(client, 'options', None) or {}
        market_key = 'swap' if ':' in symbol else 'spot'
        try:
            # The first page can run before CCXT has loaded the markets.
            market_key = 'spot' if client.market(symbol)['spot'] else 'swap'
        except (ccxt.ExchangeError, ccxt.BadSymbol, KeyError, TypeError):
            pass
        fetch_options = client.safe_dict(options, 'fetchOHLCV', {})
        market_options = client.safe_dict(fetch_options, market_key, {})
        timeframe_limits = client.safe_dict(market_options, 'maxLimitPerTimeframe', {})
        return client.safe_integer(timeframe_limits, timeframe_ccxt)

    def _bitget_recent_capacity(self, timeframe_ccxt, symbol, exchange=None):
        per_timeframe = self._bitget_per_timeframe_limit(timeframe_ccxt, symbol, exchange)
        if per_timeframe is None:
            per_timeframe = BITGET_RECENT_CAPACITY
        return min(BITGET_RECENT_CAPACITY, per_timeframe)

    def _bitget_uta_history(self, params, exchange=None):
        # Resolve the UTA flag exactly like bitget's handleUTAandParams does
        # *before* its account-discovery branch: a value read from params or
        # options decides, and LTI never makes a private request nor touches
        # exchange options while planning. None means "unknown": with
        # credentials CCXT may still discover UTA inside the fetch, so only the
        # smaller history capacity shared by both account kinds is safe there.
        client = self._planning_client(self.exchange, exchange)
        resolver = getattr(client, 'handle_option_and_params', None)
        if not callable(resolver):
            return None
        value, _ = resolver(dict(params), 'fetchOHLCV', 'uta')
        if value is None:
            if client.check_required_credentials(False):
                return None
            return False
        return client.safe_bool([value], 0) is True

    def _candle_page(self, symbol, timeframe, timeframe_ccxt, since_time, window_limit,
                     right, params, exchange=None):
        # Plans one page by candle openings and returns (limit, fields, bound, inclusive),
        # or None when the effective right bound leaves no opening to request.
        # `bound` is the page's own wire right edge: `inclusive` routes count an
        # opening exactly at `bound` (binance family, bybit, Bitget recent), the
        # others serve only openings strictly before it (Bitget history, OKX).
        # `fields` are the params keys carrying the edge, written per page so the
        # same key a native user bound uses is clipped instead of stretched over
        # every request; an empty list keeps params untouched, either because CCXT
        # derives the edge itself (okx before/after from the resolved limit and
        # until) or because (limit, [], None, False) marks a first-N page: the
        # route sends no wire edge and the answer proves nothing about a window.
        limit = min(window_limit, self.limit_max)
        if not self._bounded_pages or right is self._UNKNOWN_RIGHT:
            return limit, [], None, False

        client = self._planning_client(self.exchange, exchange)
        tf = timeframe.value
        since_ms = self._time_ms(since_time)
        bound_ms, field, unified = (None, None, None) if right is None else right
        fields = [] if field is None else [field]
        name = self.exchange_name
        if name == 'bitget':
            if self._bitget_history_endpoint(timeframe_ccxt, since_time, params, client):
                uta = self._bitget_uta_history(params, client)
                if uta is True:
                    capacity = BITGET_UTA_HISTORY_CAPACITY
                elif uta is None:
                    # Unknown UTA with credentials: CCXT may pick the 100-slot
                    # UTA history route inside the fetch, so plan the smaller
                    # capacity both account kinds accept.
                    capacity = BITGET_UTA_HISTORY_CAPACITY
                else:
                    capacity = BITGET_HISTORY_CAPACITY
                # CCXT caps the history wire limit at the per-timeframe recent
                # cap before the endpoint cap, so the plan must not outgrow it.
                per_timeframe = self._bitget_per_timeframe_limit(timeframe_ccxt, symbol, client)
                if per_timeframe is not None:
                    capacity = min(capacity, per_timeframe)
                # The contract history endpoint rejects start-end spans over 90
                # days; sizing every page inside that span covers both account
                # kinds without probing account or UTA state outside the fetch.
                capacity = max(1, min(capacity, BITGET_HISTORY_MAX_SPAN // tf))
                inclusive = False
                if not unified and field == 'endTime':
                    # CCXT derives the history `startTime` from the unified
                    # `until` and only then extends the native `endTime` over
                    # the request; both keys must carry the same local exclusive
                    # end or the pair can invert.
                    fields = ['until', 'endTime']
                elif not fields:
                    fields = ['until']
            else:
                capacity = self._bitget_recent_capacity(timeframe_ccxt, symbol, client)
                inclusive = True
                if not fields:
                    fields = ['until']
            if unified and bound_ms is not None:
                # CCXT clamps a unified until to its own clock; native bounds pass.
                bound_ms = min(bound_ms, client.milliseconds())
        elif name == 'okx':
            # CCXT derives before = since - 1 and after = since + limit * tf from
            # the limit it resolves under the endpoint cap; a recognized until
            # only shrinks after and a native after is extended over it. Without
            # a native override LTI writes none of those keys: it sizes `limit`
            # to the planned openings and treats [since, after) as the served
            # window. With a native `after` the page owns that key, so the
            # request window and the planned window stay the same interval.
            price = self.exchange_params.get('price')
            capacity = (OKX_MARK_INDEX_WIRE_LIMIT if price in ('mark', 'index')
                        else OKX_WIRE_LIMIT)
            inclusive = False
            if unified:
                fields = []
        elif name == 'bybit':
            capacity = BYBIT_WIRE_LIMIT
            inclusive = True
            if not fields:
                fields = ['end']
        else:  # the binance family
            capacity = BINANCE_FAMILY_WIRE_LIMIT
            inclusive = True
            if not fields:
                fields = ['until']
        limit = min(limit, capacity)
        allowed_exclusive = None
        if bound_ms is not None:
            allowed_exclusive = bound_ms + 1 if inclusive else bound_ms
            if allowed_exclusive <= since_ms:
                # The effective bound is not past the current opening; nothing of
                # this read may arrive and a zero-limit request must not go out.
                return None
            limit = min(limit, (allowed_exclusive - since_ms - 1) // tf + 1)
        if inclusive:
            bound = since_ms + (limit - 1) * tf
        elif allowed_exclusive is not None:
            bound = min(since_ms + limit * tf, allowed_exclusive)
        else:
            bound = since_ms + limit * tf
        return limit, fields, bound, inclusive

    @staticmethod
    def _ohlcv_arrays(ohlcv):
        if len(ohlcv) == 0:
            bar_data = [(), (), (), (), (), ()]
        else:
            bar_data = [field for field in zip(*ohlcv)]

        return np.array(bar_data[0], dtype='datetime64[ms]'), \
               np.array(bar_data[1], dtype=PRICE_TYPE), \
               np.array(bar_data[2], dtype=PRICE_TYPE), \
               np.array(bar_data[3], dtype=PRICE_TYPE), \
               np.array(bar_data[4], dtype=PRICE_TYPE), \
               np.array(bar_data[5], dtype=VOLUME_TYPE)

    def bars_online_request(self, symbol, timeframe, time_start, time_end):

        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        ohlcv = []
        since_time = time_start
        timeframe_ccxt = self.get_timeframe_ccxt(timeframe)
        read = self._current_read(symbol, timeframe)

        params = dict(self.exchange_params)

        # CCXT's deterministic paginator consumes the user right bound itself and
        # stops before HTTP when a generated page bound equals its cursor, so the
        # delegated mode keeps its params untouched and never receives a plan.
        # The resolver's cleaned copy only feeds local calculations; every fetch
        # gets a fresh copy of the user's own params, options routing keys
        # (callerMethodName, paginationCalls) and exact until included.
        # Generic routes keep their own option semantics inside fetch_ohlcv.
        paginate_mode, params_clean = (self._paginate_requested(params)
                                       if self._bounded_pages else (None, params))

        right = None
        if self._bounded_pages and paginate_mode is False:
            right = self._resolve_user_right(params_clean)
            if right is not self._UNKNOWN_RIGHT and right is not None:
                # A confirmed user bound limits the read window itself. Every
                # page still carries its own wire edge from the plan, so an
                # endpoint aligning replies to the far bound can never drop
                # openings that fit the windows served by previous pages.
                time_end = min(time_end, np.datetime64(right[0], 'ms').astype(TIME_TYPE))

        while since_time <= time_end:

            window_limit = int((time_end - since_time).astype(np.int64) // timeframe.value + 1)

            while True:
                plan = self._candle_page(symbol, timeframe, timeframe_ccxt, since_time, window_limit,
                                         self._UNKNOWN_RIGHT if paginate_mode is not False else right,
                                         params_clean)
                if plan is None:
                    # The effective right bound is not past the current opening.
                    return self._ohlcv_arrays(ohlcv)
                limit, fields, bound, inclusive = plan

                since = self._time_ms(since_time)
                page_params = dict(params)
                for edge_field in fields:
                    # The page owns its wire right edge, written into the very
                    # keys the route honours last, so a native user bound is
                    # clipped page by page instead of extended over every request.
                    page_params[edge_field] = bound

                for i_try in range(self.request_trys):
                    try:
                        downloaded_ohlcv = self.exchange.fetch_ohlcv(
                            symbol, timeframe_ccxt, since, limit, params=dict(page_params))
                        break
                    except (TimeoutError, ccxt.NetworkError, ConnectionError, OSError) as error:
                        logging.error(error)
                        if i_try >= self.request_trys - 1:
                            raise
                        logging.info(f'Repeat request after {self.request_retry_delay} sec...')
                        time.sleep(self.request_retry_delay)

                n_bars = len(downloaded_ohlcv)
                # The exclusive right edge of the window the wire actually served:
                # the planned bound on a modelled route; on a first-N page nothing
                # is known about the served edge, so only the LTI request end
                # limits which openings may be taken from the answer.
                if bound is None:
                    served_end_exclusive = int(time_end.astype(np.int64)) + 1
                    served_advance = None
                else:
                    served_end_exclusive = bound + 1 if inclusive else bound
                    served_advance = bound + (timeframe.value if inclusive else 0)

                if n_bars == 0:
                    if served_advance is None:
                        # An unbounded empty answer proves nothing about later windows.
                        return self._ohlcv_arrays(ohlcv)
                    # A right-bounded empty page surveyed [since_time, served edge)
                    # and found no candles there; later windows must remain reachable.
                    since_time = np.datetime64(served_advance, 'ms').astype(TIME_TYPE)
                    break

                logging.info(f'Download using {self.datasource_name()} symbol {symbol} timeframe {timeframe!s} from {since_time}, bars: {n_bars}')

                # Only openings inside the window the wire actually surveyed
                # belong to the result, to the cursor and to the page
                # diagnostics. A late row delivered by an anomalous page is
                # filtered out before the cursor ever moves past it.
                page_rows = []
                for row in downloaded_ohlcv:
                    open_ms = int(row[0])
                    if since <= open_ms < served_end_exclusive:
                        page_rows.append(row)

                # A page whose first served opening overlaps the collected
                # candles breaks the cursor contract and must fail loudly, as
                # on the base path; the page-row filter below only protects
                # data and diagnostics, not this invariant.
                assert len(ohlcv) == 0 or int(ohlcv[-1][0]) < int(downloaded_ohlcv[0][0]), \
                    f'{self.datasource_name()} page of {symbol} {timeframe!s} from {since_time} ' \
                    f'overlaps the collected candles'

                if read is not None:
                    # A bounded page vouches for its own surveyed window; a page
                    # on a route without a known edge vouches only for the
                    # openings it actually returned.
                    if bound is not None:
                        last_slot = since + ((served_end_exclusive - 1 - since) // timeframe.value) \
                            * timeframe.value
                        read.pages.append((since_time,
                                           np.datetime64(last_slot, 'ms').astype(TIME_TYPE),
                                           page_rows))
                    elif page_rows:
                        last_row_open = np.datetime64(int(page_rows[-1][0]), 'ms').astype(TIME_TYPE)
                        read.pages.append((since_time, last_row_open, page_rows))
                    else:
                        read.pages.append((since_time, since_time, page_rows))

                if not page_rows:
                    if served_advance is None:
                        # Rows that all fell outside an unbounded page prove
                        # nothing about the windows after the cursor.
                        return self._ohlcv_arrays(ohlcv)
                    # The served rows were all beyond the wire window; that
                    # window stays surveyed and empty for the cursor.
                    since_time = np.datetime64(served_advance, 'ms').astype(TIME_TYPE)
                    break

                first_open = np.datetime64(int(page_rows[0][0]), 'ms').astype(TIME_TYPE)
                if bound is not None and first_open > since_time:
                    prefix_limit = int((first_open - since_time).astype(np.int64) // timeframe.value)
                    if prefix_limit > 0:
                        # The endpoint aligned the reply to the page right bound
                        # and cut the page head. Re-request only the uncovered
                        # prefix before the first served opening; its planned
                        # page is strictly shorter, so these retries stay finite.
                        window_limit = prefix_limit
                        continue

                last_open = None
                for row in page_rows:
                    open_time = np.datetime64(int(row[0]), 'ms').astype(TIME_TYPE)
                    if last_open is None or open_time > last_open:
                        ohlcv.append(row)
                        last_open = open_time
                    # else: CCXT can pass a repeated current opening through.
                    # It extends neither the result nor the page cursor.

                # A short answer says nothing about the slots still ahead: a
                # client-side limit or the endpoint's own window capacity can
                # truncate any page. The walk advances from the last accepted
                # opening and ends on an empty answer, a page without accepted
                # progress, or a cursor past the inclusive request end.
                since_time = self._shift(timeframe.begin_of_tf(last_open), timeframe.value)
                break

        return self._ohlcv_arrays(ohlcv)
