import logging
import re
import time
from contextlib import ExitStack, contextmanager
from copy import copy, deepcopy

import ccxt
import numpy as np
from packaging import version
from requests import Session

from ..exceptions import *
from ..constants import TIME_TYPE, PRICE_TYPE, VOLUME_TYPE
from ..timeframe import Timeframe
from .online_source import OnlineSource, _MarketChanged
from .instrument import Instrument, UNVERIFIED_SERIES, active_market_read
from .history_start import alias_market_context, alias_market, ccxt_unified_symbol, current_history_start
from .ccxt_capabilities import SelectionOrder, market_properties, request_matches_series, series_params, selector_conflict
from .ccxt_pagination import PagePlanner
from .history_bounds import (BUDGET, FetchBudget, HistoryRequestBudgetExhausted, UNKNOWN,
                             Probe, binary_global_left, exact_bounds, known)

CCXT_VERSION_REQUIRED = '2.2.92'
_REQUEST_ERRORS = (TimeoutError, ccxt.NetworkError, ConnectionError, OSError)
_MARKET_OPTIONS = ('defaultType', 'defaultSubType', 'defaultSettle', 'uta')

HISTORY_START = '2010-01-01'
_DEFAULT_PAGE_SIZE = object()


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

        self.exchange_params = dict(extra_exchange_params or {})
        self._user_page_size = self.exchange_params.pop('limit', _DEFAULT_PAGE_SIZE)
        self._real_ccxt_client = isinstance(self.exchange, ccxt.Exchange)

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
        select_type = self._properties().alias_market_type
        if select_type is not None:
            default_type = select_type(exchange, default_type)
        preferred = [market for market in candidates if market.get(default_type)]
        return tuple(sorted({(market['symbol'], market['id']) for market in preferred or candidates}))

    @staticmethod
    def _market_pair(market):
        symbol, market_id = market['symbol'], market['id']
        assert isinstance(symbol, str) and isinstance(market_id, str)
        return symbol, market_id

    def resolve_catalogue_market(self, exchange, symbol, cache, *, local=False, bounds=False):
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
        except ccxt.BadSymbol:
            if cache is not None:
                cache.save_symbol_alias(*alias_key, ())
            if local:
                return None
            raise

        # Online bounds defer confirmation until the strategy checks the selectors.
        if cache is not None and (not bounds or local):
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

    def _properties(self, market_type=None):
        return market_properties((self.exchange_name, market_type))

    def _page_size(self, properties):
        return properties.page_size if self._user_page_size is _DEFAULT_PAGE_SIZE else self._user_page_size

    def market_instrument(self, market, timeframe=None, *, exchange=None):
        symbol, market_id = self._market_pair(market)
        if timeframe is not None and not request_matches_series(
                self.exchange_name, market, timeframe, self.exchange_params,
                exchange=self.exchange if exchange is None else exchange):
            effective = UNVERIFIED_SERIES
        else:
            effective = series_params(self.exchange_name, market.get('type'), self.exchange_params, symbol=symbol)
        return Instrument(self.datasource_name(), symbol, market_id, effective)

    def _bind_history_market(self, proof, instrument, timeframe):
        if instrument.series_params == UNVERIFIED_SERIES:
            # The bounds probe can still use its historical selector grammar
            # for a bounded answer. It must not attach it to the shared series.
            return proof.key is None
        return proof.cache is None or proof.bind((instrument, timeframe))

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        if self.timeframes and timeframe not in self.timeframes:
            raise LTIExceptionBadParameterValue(f'Timeframe {timeframe!s} not support by source {self.datasource_name()}')

        # Custom parameters can change the series or time grid.
        proof = current_history_start(self, symbol, timeframe, observed_at)
        # With an explicit UTC selector, verify Spot before taking the native route.
        spot = self._properties('spot')
        utc_spot = (spot.utc_spot_history and self.exchange_params.keys() == {'timeZone'}
                    and not series_params(self.exchange_name, 'spot', self.exchange_params))
        if spot.spot_history is None or (self.exchange_params and not utc_spot):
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
                market = self._lookup_unified_spot(symbol, spot.spot_history.lookup)
            else:
                market = None
            selected = self._properties(market['type']) if market is not None else None
            if selected is not None and selected.spot_history is not None and (not self.exchange_params or utc_spot):
                self._save_used_market(self.exchange, proof.cache, symbol, market)
                instrument = self.market_instrument(market, timeframe)
                if not self._bind_history_market(proof, instrument, timeframe):
                    return UNKNOWN
                return self._direct_spot_bounds(self.exchange, instrument, timeframe, time_begin, time_end,
                                                proof, budget, selected)
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end,
                                                proof, spent=budget, market=market)
        except HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            budget.restore(self.exchange, saved_fetch)

    def _direct_spot_bounds(self, exchange, instrument, timeframe, begin, end, proof, budget, properties):
        def interval(tf):
            return exchange.timeframes[self.get_timeframe_ccxt(tf)]

        return properties.spot_history.bounds(
            exchange, instrument, timeframe, interval, begin, end, proof, budget, self._page_size(properties),
            properties)

    def _history_market(self, exchange, symbol, proof=None):
        return self.resolve_catalogue_market(exchange, symbol, None if proof is None else proof.cache, bounds=True)

    def _classify_selector_params(self, symbol, timeframe, exchange, market, rules):
        params = self.exchange_params
        ambiguous = False
        expected = f'{symbol} ({market["id"]})'
        native_key, native_expected = rules.native_market(market, params)
        if rules.strict_market_id and native_key in params:
            key = native_key
            native_id = params[key]
            if isinstance(native_id, str) and native_id:
                if native_id != market['id']:
                    selector_conflict(key, native_id, expected, 'symbol')
            else:
                ambiguous = True

        for key in rules.diagnostic_market_keys(native_key):
            if key is None or (key == native_key and rules.strict_market_id) or key not in params:
                continue
            value = params[key]
            if isinstance(value, bool) or not isinstance(value, (str, int)):
                ambiguous = True
                continue
            token = str(value)
            if token in (symbol, market['id'], market['symbol']) or (key == native_key and token == native_expected):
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
            properties = self._properties(market.get('type'))
            instrument = self.market_instrument(market, timeframe, exchange=exchange)
            if properties.spot_history is not None and (
                    not self.exchange_params or (properties.utc_spot_history and not instrument.series_params
                                                 and self.exchange_params.keys() == {'timeZone'})):
                self._save_used_market(exchange, proof.cache, symbol, market)
                if not self._bind_history_market(proof, instrument, timeframe):
                    return UNKNOWN
                return self._direct_spot_bounds(exchange, instrument, timeframe, time_begin, time_end,
                                                proof, budget, properties)
            if self.exchange_params:
                rules = properties.selectors
                ambiguous = self._classify_selector_params(symbol, timeframe, exchange, market, rules)
                if rules.check_route is not None:
                    ambiguous |= rules.check_route(exchange, market, self.exchange_params)
                if ambiguous:
                    return UNKNOWN
            self._save_used_market(exchange, proof.cache, symbol, market)
            if not self._bind_history_market(proof, instrument, timeframe):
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

    def _lookup_unified_spot(self, symbol, lookup):
        # Resolve a unified spot symbol without loading unrelated derivative markets.
        parts = symbol.split('/')
        if len(parts) != 2 or not all(part.isascii() and part.isalnum() for part in parts):
            return None
        base, quote = parts
        market_id = base + quote
        if not lookup(self.exchange, market_id, base, quote):
            raise ccxt.BadSymbol(f'{self.exchange_name} does not have market symbol {symbol}')
        return {'id': market_id, 'type': 'spot', 'spot': True, 'symbol': symbol}

    @staticmethod
    def _time_ms(time):
        return int(time.astype('datetime64[ms]').astype(np.int64))

    @staticmethod
    def _shift(time, milliseconds):
        return (time.astype(np.int64) + milliseconds).astype(TIME_TYPE)

    def _page_market(self, market_read, argument):
        if not self._real_ccxt_client or self.exchange.markets is None:
            return None
        if market_read is None:
            # Adapter calls without a public read context can resolve once at entry.
            try:
                return self.exchange.market(argument)
            except ccxt.BadSymbol:
                return None

        instrument = market_read.instrument
        if market_read.pending or instrument is None or instrument.market_id is None:
            return None
        # The public read already selected the instrument. Match both catalogue
        # keys because either one alone can identify more than one market.
        candidates = self.exchange.markets_by_id.get(instrument.market_id, ())
        return next((market for market in candidates if market['symbol'] == instrument.symbol), None)

    def _page_planner(self, market, params):
        properties = self._properties(None if market is None else market.get('type'))
        # Fake clients do not run the CCXT request machinery.
        window = properties.window if self._real_ccxt_client else None
        planner = PagePlanner(self.exchange, market, window, self._page_size(properties), params)
        return planner, properties.candle_response

    @staticmethod
    def _page_end(time_end, planner):
        if planner.user_end is None:
            return time_end
        return min(time_end, np.datetime64(planner.user_end, 'ms').astype(TIME_TYPE))

    def _cache_window(self, read, planner):
        if read is None or planner.window is None:
            return
        window = planner.window
        left = self.exchange.safe_integer(planner.params, window.left_key)
        read.cache_begin = None if left is None else np.datetime64(left, 'ms')
        right = planner.user_end
        if right is None:
            # A native left override precludes planned pages, but the route
            # still honours its user-supplied right edge.
            params = {key: value for key, value in planner.params.items() if key != window.left_key}
            edge = window.user_right(self.exchange, params)
            if isinstance(edge, tuple):
                right = edge[0]
        read.cache_end = None if right is None else np.datetime64(right - int(not window.inclusive), 'ms')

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

    def _fetch_source_page(self, symbol, interval, since, limit, params, read, response_check):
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
                verified &= response_check.validate(exchange, result, params, read.symbol, interval)
                return result

            return request

        with ExitStack() as stack:
            stack.enter_context(_replace_client_method(exchange, 'parse_ohlcv', observe_decode))
            if response_check is not None:
                for method in response_check.methods:
                    if hasattr(exchange, method):
                        stack.enter_context(_replace_client_method(exchange, method, validate_envelope(method)))
            rows = exchange.fetch_ohlcv(symbol, interval, since, limit, params=dict(params))

        if not verified and response_check.require_for_cache:
            read.cacheable = False
        return rows, (decoded or rows) if verified else ()

    def _retry_candle_read(self, error, attempt):
        logging.error(error)
        if attempt + 1 >= self.request_trys:
            raise
        logging.info(f'Repeat request after {self.request_retry_delay} sec...')
        time.sleep(self.request_retry_delay)

    def _prepare_candle_market(self, market_read, timeframe):
        if market_read.catalogue_error is not None:
            raise market_read.catalogue_error

        if market_read.pending:
            for attempt in range(self.request_trys):
                try:
                    self.exchange.load_markets()
                    break
                except _REQUEST_ERRORS as error:
                    self._retry_candle_read(error, attempt)
            source = market_read.source_data
            cache = source.sql_bars_cache
            previous = source.candle_instrument(market_read, timeframe)
            owned_legacy = (previous is not None and not previous.series_params and cache.owns_legacy_symbol(previous))
            market = self.resolve_catalogue_market(self.exchange, market_read.original, cache)
            market_read.instrument = self.market_instrument(market)
            market_read.market = market
            market_read.instruments_by_period.clear()
            instrument = source.candle_instrument(market_read, timeframe)
            market_read.pending = False
            # Only catalogue failures use first-page attempts. Carry them through
            # local replanning if discovery selects a different series.
            market_read.catalogue_failures = attempt
            if instrument != previous or (
                    not instrument.series_params and owned_legacy != cache.owns_legacy_symbol(instrument)):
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

        market_read = active_market_read.get()
        if (market_read is not None and
                (market_read.source_data.online_source is not self or market_read.symbol != symbol)):
            market_read = None
        argument = symbol if market_read is None else market_read.argument
        market = self._page_market(market_read, argument)
        planner, response_check = self._page_planner(market, params)
        request_end = self._page_end(time_end, planner)
        self._cache_window(read, planner)
        first_attempt = 0

        while since_time <= request_end:
            window_limit = int((request_end - since_time).astype(np.int64) // timeframe.value + 1)

            while True:
                plan = planner.page(timeframe.value, timeframe_ccxt, self._time_ms(since_time), window_limit)
                if plan is None:
                    # The effective right bound is not past the current opening.
                    return self._ohlcv_arrays(ohlcv)
                if market_read is not None:
                    was_pending = market_read.pending
                    first_attempt = self._prepare_candle_market(market_read, timeframe)
                    if was_pending:
                        # Replan with the resolved market before the first candle request.
                        market = self._page_market(market_read, argument)
                        planner, response_check = self._page_planner(market, params)
                        request_end = self._page_end(time_end, planner)
                        self._cache_window(read, planner)
                        window_limit = int((request_end - since_time).astype(np.int64) // timeframe.value + 1)
                    market_read = None
                    if was_pending:
                        if window_limit <= 0:
                            return self._ohlcv_arrays(ohlcv)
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
                            argument, timeframe_ccxt, since, limit, page_params, read, response_check)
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
                    served_end_exclusive = int(request_end.astype(np.int64)) + 1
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
