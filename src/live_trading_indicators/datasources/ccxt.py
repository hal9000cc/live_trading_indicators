import logging
import re
import time
from contextlib import ExitStack, contextmanager
from copy import copy, deepcopy
from urllib.parse import parse_qs, urlsplit

import ccxt
import numpy as np
from packaging import version
from requests import Session

from ..exceptions import *
from ..constants import TIME_TYPE, PRICE_TYPE, VOLUME_TYPE
from ..timeframe import Timeframe
from .online_source import OnlineSource, _MarketChanged
from .instrument import Instrument, active_market_read
from .history_start import alias_market_context, alias_market, ccxt_unified_symbol, current_history_start
from .ccxt_capabilities import SelectionOrder, bitget_uta_mode, market_properties, selector_conflict
from .history_bounds import (BUDGET, FetchBudget, HistoryRequestBudgetExhausted, UNKNOWN,
                             Probe, binary_global_left, binance_spot_bounds, bybit_spot_bounds, exact_bounds, known)

CCXT_VERSION_REQUIRED = '2.2.92'
_REQUEST_ERRORS = (TimeoutError, ccxt.NetworkError, ConnectionError, OSError)
_MARKET_OPTIONS = ('defaultType', 'defaultSubType', 'defaultSettle', 'uta')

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


def _duration_candidates(text):
    # Plausible millisecond durations of one selector value. A bare number has
    # no forced grammar here, so both second and minute readings stay open;
    # a calendar month never equals a fixed step. None means unparseable.
    if text.endswith('utc'):
        text = text[:-3]
    match = re.fullmatch(r'(\d+)(min|s|m|h|H|d|D|w|W|M)?', text)
    if match is None:
        return None
    try:
        amount = int(match.group(1))
    except (ValueError, OverflowError):
        return None
    unit = match.group(2)
    if unit is None:
        return {amount * 1000, amount * 60_000}
    if unit == 'M':
        return 'calendar'
    return {amount * {'min': 60_000, 's': 1000, 'm': 60_000, 'h': 3_600_000,
                      'd': 86_400_000, 'w': 604_800_000}[unit.lower()]}


_HISTORY_PAIR_PATTERN = re.compile(r'[A-Z][A-Z0-9]{2,}')

if version.parse(ccxt.__version__) < version.parse(CCXT_VERSION_REQUIRED):
    raise LTIException(f'Requires a version of ccxt at least {CCXT_VERSION_REQUIRED}')


def get_source(config, datasource_id, exchange_params):
    return CCXTSource(config, datasource_id, exchange_params)


@contextmanager
def _replace_client_method(exchange, name, callback):
    original = vars(exchange).get(name)
    setattr(exchange, name, callback)
    try:
        yield
    finally:
        if original is None:
            delattr(exchange, name)
        else:
            setattr(exchange, name, original)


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
        self._default_alias_context = self._market_context()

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

    def _market_context(self):
        options = getattr(self.exchange, 'options', {})
        return tuple(options.get(key) for key in _MARKET_OPTIONS)

    def _alias_context(self):
        context = self._market_context()
        return alias_market_context(self.exchange_params, () if context == self._default_alias_context else context)

    @property
    def uses_market_catalogue(self):
        return self._real_ccxt_client

    def _market_candidates(self, exchange, alias):
        candidates = (exchange.markets_by_id or {}).get(alias, ())
        default_type = exchange.safe_string_2(exchange.options, 'defaultType', 'defaultSubType', 'spot')
        if self.exchange_name.startswith('binance') and default_type in ('swap', 'future'):
            default_type = 'inverse' if exchange.options.get('defaultSubType') == 'inverse' else 'linear'
        preferred = [market for market in candidates if market.get(default_type)]
        return tuple(sorted({(market['symbol'], market['id']) for market in preferred or candidates}))

    @staticmethod
    def _market_pair(market):
        symbol, market_id = market['symbol'], market['id']
        assert isinstance(symbol, str) and isinstance(market_id, str)
        return symbol, market_id

    def resolve_catalogue_market(self, exchange, symbol, cache, *, local=False, bounds=False, request=None):
        alias_key = self.datasource_name(), self._alias_context(), symbol
        if symbol not in exchange.markets:
            candidates = self._market_candidates(exchange, symbol)
            if len(candidates) > 1:
                if cache is not None:
                    cache.save_symbol_alias(*alias_key, candidates)
                alias_market(symbol, candidates, bounds=bounds)
                return None

        try:
            market = exchange.market(symbol)
        except ccxt.BadSymbol as error:
            if cache is not None:
                cache.save_symbol_alias(*alias_key, ())
            if local:
                return None
            if request is not None:
                request.annotate(error, 'read_failed')
            raise

        # Local bounds can only use the default series. Online bounds still
        # defer confirmation until the strategy has checked the selectors.
        if cache is not None and (not bounds or (local and self._default_history_series(market))):
            self._save_used_market(exchange, cache, symbol, market)
        return market

    def _save_used_market(self, exchange, cache, symbol, market):
        if cache is None:
            return

        pair = self._market_pair(market)
        context = self._alias_context()
        source = self.datasource_name()
        canonical = pair[0]
        if symbol != canonical or context:
            cache.save_symbol_alias(source, context, symbol, (pair,))
        if context and canonical != symbol and self._canonical_matches(exchange, market):
            cache.save_symbol_alias(source, context, canonical, (pair,))

        # Confirm the canonical spelling in the default context before saving
        # a mapping usable by a default cache-only pool.
        if self._default_canonical_matches(exchange, market, symbol):
            cache.save_symbol_alias(source, '', canonical, (pair,), canonical=True)

    def _default_canonical_matches(self, exchange, market, original):
        if exchange.markets is None:
            # The native Spot bounds lookup has verified the canonical pair.
            return original == market['symbol'] and not self._alias_context()
        if self._market_context() == self._default_alias_context:
            return original == market['symbol'] or self._canonical_matches(exchange, market)

        client = copy(exchange)
        client.session = None
        client.options = dict(exchange.options)
        for key, value in zip(_MARKET_OPTIONS, self._default_alias_context):
            if value is None:
                client.options.pop(key, None)
            else:
                client.options[key] = value
        return self._canonical_matches(client, market)

    def _canonical_matches(self, exchange, market):
        try:
            return self._market_pair(exchange.market(market['symbol'])) == self._market_pair(market)
        except ccxt.BadSymbol:
            return False

    def _default_history_series(self, market):
        return not self.exchange_params or (
            self.exchange_name == 'binance' and market.get('spot') and self.exchange_params == {'timeZone': '0'})

    def _bind_history_market(self, proof, market, timeframe):
        if proof.cache is not None and self._default_history_series(market):
            return proof.bind((Instrument(self.datasource_name(), *self._market_pair(market)), timeframe))
        return True

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        # Custom parameters can change the series or time grid.
        proof = current_history_start(self, symbol, timeframe, observed_at)
        # With an explicit UTC selector, verify Spot before taking the native route.
        utc_spot = self.exchange_name == 'binance' and self.exchange_params == {'timeZone': '0'}
        if (self.exchange_params and not utc_spot) or (self.exchange_name, 'spot') not in _HISTORY_SPOT_STRATEGIES:
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end, proof)

        # Keep lookup, pages and retries on the same budget when a native ID
        # needs the full catalogue or a resolved contract uses generic CCXT.
        budget = FetchBudget(BUDGET)
        saved_fetch = budget.install(self.exchange)
        try:
            if self.exchange.markets:
                market = self._history_market(self.exchange, symbol, proof)
                if market is None:
                    return UNKNOWN
            elif self._market_context() == self._default_alias_context:
                market = self._lookup_unified_spot(symbol)
            else:
                market = None
            if market is not None and market['type'] == 'spot' and self._default_history_series(market):
                self._save_used_market(self.exchange, proof.cache, symbol, market)
                if not self._bind_history_market(proof, market, timeframe):
                    return UNKNOWN
                return self._direct_spot_bounds(self.exchange, market['id'], timeframe, time_begin, time_end,
                                                proof, budget)
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end,
                                                proof, spent=budget, market=market)
        except HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            budget.restore(self.exchange, saved_fetch)

    def _direct_spot_bounds(self, exchange, market_id, timeframe, begin, end, proof, budget):
        strategy = _HISTORY_SPOT_STRATEGIES[self.exchange_name, 'spot']
        capabilities = market_properties((self.exchange_name, 'spot')).history

        def page(tf, start, stop, limit):
            return self._history_bounds_page(exchange, market_id, tf, start, stop, limit)

        if strategy is bybit_spot_bounds:
            def prefix(tf, start, stop, limit):
                return self._history_bounds_page(exchange, market_id, tf, start, stop, limit, prefix_budget=budget)

            probe = Probe(page, budget=budget, prefix_request=prefix, witness=proof.witness_page)
            return strategy(probe, timeframe, begin, end, proof,
                            max(1, min(self.limit_max, 1000)), capabilities)

        probe = Probe(page, budget=budget, witness=proof.witness_page)
        return strategy(probe, timeframe, begin, end, proof, capabilities)

    def _history_market(self, exchange, symbol, proof=None):
        return self.resolve_catalogue_market(exchange, symbol, None if proof is None else proof.cache, bounds=True)

    def _classify_selector_params(self, symbol, timeframe, exchange, market, rules):
        params = self.exchange_params
        ambiguous = False
        expected = f'{symbol} ({market["id"]})'
        if rules.symbol_id_key is not None and rules.symbol_id_key in params:
            key = rules.symbol_id_key
            native_id = params[key]
            if isinstance(native_id, str) and native_id:
                if native_id != market['id']:
                    selector_conflict(key, native_id, expected, 'symbol')
            else:
                ambiguous = True

        for key in ('symbol', 'pair', 'instId', 'currency_pair'):
            if key not in params:
                continue
            value = params[key]
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                ambiguous = True
                continue
            token = str(value)
            if token in (symbol, market['id'], market['symbol']):
                continue
            if token in exchange.markets or token in (exchange.markets_by_id or {}):
                selector_conflict(key, value, expected, 'symbol')
            if rules.readable_spot_symbol and key == 'symbol':
                # Preserve Bitget's readable spot-pair spelling without
                # stripping settlement suffixes from derivatives.
                normalized = _normalized_symbol(token)
                if ':' not in token and normalized == market['id'].upper():
                    continue
                if _HISTORY_PAIR_PATTERN.fullmatch(normalized):
                    selector_conflict(key, value, expected, 'symbol')
            ambiguous = True

        tf = self.get_timeframe_ccxt(timeframe)
        period = rules.period(exchange, market, params)
        codes = period.codes
        ambiguous |= period.ambiguous
        duration_keys = (
            (period.key,) if period.exclusive else ('interval', 'granularity', 'bar', 'timeframe', 'step')
        )

        for key in duration_keys:
            if key not in params:
                continue
            value = params[key]
            if key == period.key and rules.native_period_only:
                if not isinstance(value, str):
                    ambiguous = True
                    continue
                matches = {name for name, code in codes.items() if value == code}
                if tf in codes and matches and tf not in matches:
                    selector_conflict(key, value, f'{tf} ({codes[tf]})', 'timeframe')
                ambiguous |= matches != {tf}
                continue
            try:
                text = str(value)
            except (ValueError, OverflowError):
                ambiguous = True
                continue
            if key == period.key and tf in codes:
                if text == str(codes[tf]):
                    continue
                if text in {str(code) for code in codes.values()}:
                    selector_conflict(key, value, f'{tf} ({codes[tf]})', 'timeframe')
            parsed = self._step_candidates(text) if key == 'step' else _duration_candidates(text)
            if parsed is None:
                ambiguous = True
            elif timeframe.is_calendar and text in (tf, tf + 'utc'):
                continue
            elif timeframe.is_calendar and parsed == 'calendar':
                ambiguous = True
            elif not timeframe.is_calendar and parsed != 'calendar' and timeframe.value in parsed:
                ambiguous |= len(parsed) != 1
            else:
                selector_conflict(key, value, tf, 'timeframe')
        return ambiguous

    @staticmethod
    def _step_candidates(text):
        if not text.isdigit():
            return None
        try:
            return {int(text) * 1000}
        except (ValueError, OverflowError):
            return None

    def _generic_history_bounds(self, symbol, timeframe, time_begin, time_end, proof,
                                *, spent=None, market=None):
        # An unambiguous request trusts the normalized fetch_ohlcv result of
        # any CCXT exchange that supports the method: LTI does not re-check
        # routes, URLs or raw bodies here, and the candle rules in Probe
        # carry the proof. Generic market discovery may also fan out; every
        # exchange.fetch of the throw-away clone pays into one budget, while
        # CCXT's normal OHLCV settings and markets stay separate.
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
            if market is None:
                exchange.load_markets()
                market = self._history_market(exchange, symbol, proof)
                if market is None:
                    return UNKNOWN
            if self._default_history_series(market) and (self.exchange_name, market.get('type')) in _HISTORY_SPOT_STRATEGIES:
                self._save_used_market(exchange, proof.cache, symbol, market)
                if not self._bind_history_market(proof, market, timeframe):
                    return UNKNOWN
                return self._direct_spot_bounds(exchange, market['id'], timeframe, time_begin, time_end,
                                                proof, budget)
            properties = market_properties((self.exchange_name, market.get('type')))
            if self.exchange_params:
                rules = properties.selectors
                ambiguous = self._classify_selector_params(symbol, timeframe, exchange, market, rules)
                if rules.check_route is not None:
                    ambiguous |= rules.check_route(exchange, market, self.exchange_params)
                if ambiguous:
                    return UNKNOWN
            self._save_used_market(exchange, proof.cache, symbol, market)
            if not self._bind_history_market(proof, market, timeframe):
                return UNKNOWN

            def request(tf, start, end, limit):
                # CCXT builds the wire window itself from since, limit and the
                # caller's own untouched params; the probe answers only for
                # the candles this normalized call actually returned.
                return exchange.fetch_ohlcv(symbol, self.get_timeframe_ccxt(tf), start, limit,
                                            params=dict(self.exchange_params))

            if time_begin is not None:
                return exact_bounds(Probe(request, budget=budget, witness=proof.witness_page), timeframe, time_begin, time_end)

            # A global claim requires the declared limit=1 window on this exact
            # market. Custom selectors may alter the route or window.
            capability = properties.history
            if self.exchange_params or capability is None or not capability.full_range:
                return UNKNOWN

            def window(tf, start, end, limit):
                return exchange.fetch_ohlcv(symbol, self.get_timeframe_ccxt(tf), start, limit,
                                            params={'until': end})

            probe = Probe(window, budget=budget, witness=proof.witness_page)
            if capability.order is SelectionOrder.FORWARD:
                page = probe.page(timeframe, 0, time_end, 1)
                first = page[0] if page else None
            else:
                probe.select_binary_budget(time_end)
                first = binary_global_left(probe, timeframe, time_end)
            if first is not None and probe.exact(timeframe, time_end):
                proof.confirm(first)
                return known(first, time_end)
            return UNKNOWN
        except HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            budget.restore(exchange, saved_fetch)
            exchange.close()
            exchange.session = None

    def _lookup_unified_spot(self, symbol):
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
                    return {'id': market_id, 'type': 'spot', 'spot': True, 'symbol': symbol}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')
            if self.exchange_name == 'bybit':
                reply = self.exchange.publicGetV5MarketInstrumentsInfo({'category': 'spot', 'symbol': market_id})
                if any((m['symbol'], m['baseCoin'], m['quoteCoin']) == (market_id, base, quote)
                       for m in reply['result']['list']):
                    return {'id': market_id, 'type': 'spot', 'spot': True, 'symbol': symbol}
                raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')

        return None

    def _history_bounds_page(self, exchange, symbol, timeframe, start_ms, end_ms, limit, *, prefix_budget=None):
        interval = exchange.timeframes[self.get_timeframe_ccxt(timeframe)]
        params = {'symbol': symbol, 'interval': interval, 'limit': limit}
        if self.exchange_name == 'binance':
            if start_ms is not None:
                params['startTime'] = start_ms
            if end_ms is not None:
                params['endTime'] = end_ms
            return exchange.publicGetKlines(params)

        params['category'] = 'spot'
        if start_ms is not None:
            params['start'] = start_ms
        if end_ms is not None:
            params['end'] = end_ms
        if prefix_budget is None:
            response = exchange.publicGetV5MarketKline(params)
        else:
            response = self._bybit_full_prefix(exchange, params, prefix_budget)
        if not isinstance(response, dict):
            return None
        result = response.get('result')
        if (type(response.get('retCode')) is not int or response['retCode'] != 0
                or not isinstance(result, dict) or result.get('category') != 'spot'
                or result.get('symbol') != symbol):
            return None
        return result.get('list')

    @staticmethod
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
        return bitget_uta_mode(self._planning_client(self.exchange, exchange), params)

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

    def _fetch_source_page(self, symbol, interval, since, limit, params, read):
        exchange = self.exchange
        if read is None or not self._real_ccxt_client:
            rows = exchange.fetch_ohlcv(symbol, interval, since, limit, params=dict(params))
            return rows, rows

        decoded = []
        verified = True
        parse = exchange.parse_ohlcv

        def observe_decode(*args, **kwargs):
            row = parse(*args, **kwargs)
            decoded.append(row)
            return row

        def validate_envelope(method):
            endpoint = getattr(exchange, method)

            def request(params):
                nonlocal verified
                result = endpoint(params)
                if self.exchange_name == 'bybit':
                    envelope = result.get('result', {})
                    expected = {key: (params[key],) for key in ('symbol', 'category') if key in params}
                elif self.exchange_name == 'bitstamp':
                    envelope = result.get('data', {})
                    expected = {'pair': (params['pair'], read.symbol)}
                else:
                    markers = [row.get('interval') if isinstance(row, dict) else None for row in result]
                    if any(marker not in (None, interval) for marker in markers):
                        raise ccxt.ExchangeError('Binance option candle interval differs from the request')
                    verified &= all(marker == interval for marker in markers)
                    return result

                for field, values in expected.items():
                    value = envelope.get(field) if isinstance(envelope, dict) else None
                    if not isinstance(value, str) or not value:
                        verified = False
                    elif value.casefold() not in {expected.casefold() for expected in values}:
                        raise ccxt.ExchangeError(f'{exchange.id} candle response does not match the requested series ({field})')
                return result

            return request

        with ExitStack() as stack:
            stack.enter_context(_replace_client_method(exchange, 'parse_ohlcv', observe_decode))
            methods = ()
            if self.exchange_name == 'bybit':
                methods = ('publicGetV5MarketKline', 'publicGetV5MarketMarkPriceKline',
                           'publicGetV5MarketIndexPriceKline', 'publicGetV5MarketPremiumIndexPriceKline')
            elif self.exchange_name == 'bitstamp':
                methods = ('publicGetOhlcPair',)
            elif self.exchange_name == 'binance' and ':' in read.symbol and '-' in read.symbol:
                methods = ('eapiPublicGetKlines',)
            for method in methods:
                if hasattr(exchange, method):
                    stack.enter_context(_replace_client_method(exchange, method, validate_envelope(method)))
            rows = exchange.fetch_ohlcv(symbol, interval, since, limit, params=dict(params))

        if not verified and self.exchange_name == 'bybit':
            read.cacheable = False
        return rows, (decoded or rows) if verified else ()

    def _retry_candle_read(self, error, attempt):
        logging.error(error)
        if attempt + 1 >= self.request_trys:
            raise
        logging.info(f'Repeat request after {self.request_retry_delay} sec...')
        time.sleep(self.request_retry_delay)

    def _prepare_candle_market(self, market_read):
        if market_read.pending:
            for attempt in range(self.request_trys):
                try:
                    self.exchange.load_markets()
                    break
                except _REQUEST_ERRORS as error:
                    self._retry_candle_read(error, attempt)
            source = market_read.source_data
            market = self.resolve_catalogue_market(self.exchange, market_read.original, source.sql_bars_cache)
            instrument = source.market_instrument(market)
            legacy = source.sql_bars_cache.owns_legacy_symbol(instrument)
            previous = market_read.instrument, market_read.legacy
            market_read.instrument, market_read.legacy = instrument, legacy
            market_read.pending = False
            # Only catalogue failures use first-page attempts. Carry them through
            # local replanning if discovery selects a different series.
            market_read.catalogue_failures = attempt
            if (instrument, legacy) != previous:
                raise _MarketChanged

        failures = market_read.catalogue_failures
        market_read.catalogue_failures = 0
        return failures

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

        market_read = active_market_read.get()
        if (market_read is not None and
                (market_read.source_data.online_source is not self or market_read.symbol != symbol)):
            market_read = None
        argument = symbol if market_read is None else market_read.argument
        first_attempt = 0

        while since_time <= time_end:
            window_limit = int((time_end - since_time).astype(np.int64) // timeframe.value + 1)

            while True:
                plan = self._candle_page(argument, timeframe, timeframe_ccxt, since_time, window_limit,
                                         self._UNKNOWN_RIGHT if paginate_mode is not False else right,
                                         params_clean)
                if plan is None:
                    # The effective right bound is not past the current opening.
                    return self._ohlcv_arrays(ohlcv)
                if market_read is not None:
                    was_pending = market_read.pending
                    first_attempt = self._prepare_candle_market(market_read)
                    market_read = None
                    if was_pending:
                        # The catalogue may also change market-specific page capacity.
                        continue
                limit, fields, bound, inclusive = plan

                since = self._time_ms(since_time)
                page_params = dict(params)
                for edge_field in fields:
                    # The page owns its wire right edge, written into the very
                    # keys the route honours last, so a native user bound is
                    # clipped page by page instead of extended over every request.
                    page_params[edge_field] = bound

                for i_try in range(first_attempt, self.request_trys):
                    try:
                        downloaded_ohlcv, source_rows = self._fetch_source_page(
                            argument, timeframe_ccxt, since, limit, page_params, read)
                        break
                    except _REQUEST_ERRORS as error:
                        self._retry_candle_read(error, i_try)
                first_attempt = 0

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

                if read is not None:
                    served_end = np.datetime64(served_end_exclusive - 1, 'ms')
                    read.record_source_rows(source_rows, since_time, served_end,
                                            returned={row[0] for row in page_rows})

                first_open = np.datetime64(int(page_rows[0][0]), 'ms').astype(TIME_TYPE)
                if bound is not None and first_open > since_time:
                    prefix_limit = int((first_open - since_time).astype(np.int64) // timeframe.value)
                    if prefix_limit > 0:
                        # The endpoint aligned the reply to the page right bound
                        # and cut the page head. Re-request only the uncovered
                        # prefix before the first served opening; its planned
                        # page is strictly shorter, so these retries stay finite.
                        if read is not None:
                            read.reconcile_start_before_prefix()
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
