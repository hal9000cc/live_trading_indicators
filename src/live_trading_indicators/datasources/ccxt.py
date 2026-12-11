import numpy as np
import logging
import re
import time
from contextlib import contextmanager
from copy import copy, deepcopy
from dataclasses import dataclass
from requests import Session
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from packaging import version
import ccxt
from ..exceptions import *
from ..constants import TIME_TYPE, TIME_TYPE_UNIT, PRICE_TYPE, VOLUME_TYPE
from ..timeframe import Timeframe
from .online_source import OnlineSource
from .history_bounds import BUDGET, UNKNOWN, GlobalLeftCache, Probe, binance_spot_bounds, bybit_spot_bounds, exact_bounds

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

# Controls of CCXT's delegated paginator as read by the 4.5.97 fetchOHLCV
# option machinery and fetchPaginatedCallDeterministic: a single-page probe
# forces pagination off, so none of these keys may reach a candle wire. The
# 'default…' spellings belong to the same resolver. Transport retry options
# (maxRetriesOnFailure, maxRetriesOnFailureDelay) are a separate group and
# stay untouched.
PAGINATOR_CONTROL_KEYS = frozenset(('paginationCalls', 'maxEntriesPerRequest', 'maxRetries',
                                    'paginationDirection', 'useHistoryEndpointForPagination'))
PAGINATOR_CONTROL_PARAMS = frozenset(
    key for control in PAGINATOR_CONTROL_KEYS
    for key in (control, 'default' + control[:1].upper() + control[1:]))

# Routes whose 4.5.97 fetchOHLCV reads the `paginate` option through the
# standard resolver and therefore consumes it from the request. Only those
# may be given LTI's forced-off flag: a route like Bitstamp never reads the
# option, so an injected flag would become a new wire field.
PAGINATE_CONSUMING_PROBE_ROUTES = frozenset(CANDLE_BOUND_PAGE_EXCHANGES) | {'gate', 'kraken'}

# Read and consumed by CCXT's fetch2 transport machinery before the request
# is signed: these spellings may appear at the dispatch seam but can never
# reach the wire and cannot select a series.
PROBE_TRANSPORT_NEUTRAL_KEYS = frozenset(('maxRetriesOnFailure', 'defaultMaxRetriesOnFailure',
                                          'maxRetriesOnFailureDelay',
                                          'defaultMaxRetriesOnFailureDelay'))

# Candle routes whose exact request shape in CCXT 4.5.97 is studied well
# enough to confirm the dispatched market, source timeframe and candle type
# after CCXT has extended the user params over the built request. A reply on
# any other route is served through the untouched compatible call but never
# becomes a bounds witness.
PROBE_IDENTITY_ROUTES = ('bitget', 'binance', 'binanceusdm', 'binancecoinm',
                         'bybit', 'okx', 'kraken', 'gate', 'bitstamp')

_MINUTE_MS = 60 * 1000
_HOUR_MS = 60 * _MINUTE_MS
_DAY_MS = 24 * _HOUR_MS
_WEEK_MS = 7 * _DAY_MS

# Timeframes whose dispatch code is not a fixed duration; their only accepted
# spellings are the requested label and the exchange's canonical unit letter.
_PROBE_MONTH_CODES = frozenset(('M', '1M', '1Mutc', '43200', '30d'))


def _probe_timeframe_code_ms(code, bare_minutes):
    # Parses one dispatched timeframe code into milliseconds, or None when
    # the value is not a recognised fixed duration. `bare_minutes` covers the
    # plain minute counts of Bybit and Kraken; Bitget's '30min', OKX's '1H',
    # Binance's '1h' and Gate's '7d' share the number-plus-unit grammar, and
    # the 'utc' suffix marks UTC-timed day buckets. Months are calendar
    # units and never parse here.
    text = str(code)
    if text.endswith('utc'):
        text = text[:-3]
    match = re.fullmatch(r'(\d+)(min|s|m|h|H|d|D|w|W|M)?', text)
    if match is None:
        return None
    amount = int(match.group(1))
    unit = match.group(2)
    if unit is None:
        return amount * _MINUTE_MS if bare_minutes else None
    if unit == 'min':
        return amount * _MINUTE_MS
    if unit == 's':
        return amount * 1000
    if unit == 'm':
        return amount * _MINUTE_MS
    if unit == 'h' or unit == 'H':
        return amount * _HOUR_MS
    if unit == 'd' or unit == 'D':
        return amount * _DAY_MS
    if unit == 'w' or unit == 'W':
        return amount * _WEEK_MS
    return None  # 'M' months have no fixed millisecond length


def _probe_timeframe_acceptable_codes(timeframe_map, label, timeframe, bare_minutes):
    # A dispatched timeframe selector proves the requested source timeframe
    # only when it equals the requested label or the client's own map value
    # for that label, and that value still denotes the same duration. A
    # mutated map pointing the label at another period or at an unreadable
    # value leaves the answer unproven instead of vouching for the series.
    codes = {str(label)}
    if not isinstance(timeframe_map, dict):
        return codes
    mapped = timeframe_map.get(str(label))
    if mapped is None:
        return codes
    text = str(mapped)
    if timeframe.is_calendar:
        stem = text[:-3] if text.endswith('utc') else text
        if (timeframe == Timeframe.t1M and (text == str(label) or stem in _PROBE_MONTH_CODES
                                            or stem == str(label))):
            codes.add(text)
        return codes
    milliseconds = _probe_timeframe_code_ms(text, bare_minutes)
    if milliseconds is not None and milliseconds == timeframe.value:
        codes.add(text)
    return codes

_HISTORY_SPOT_STRATEGIES = {
    ('binance', 'spot'): binance_spot_bounds,
    ('bybit', 'spot'): bybit_spot_bounds,
}


class _HistoryRequestBudgetExhausted(Exception):
    pass


class _ProbeDispatchBlocked(Exception):
    # Raised from inside a local validation pass instead of letting the
    # cloned transport start a real send; never a proof, never a budget unit.
    pass


_INCOMPLETE_PROBE_DISPATCH = object()


@dataclass
class _ProbeDispatch:
    route: tuple
    params: object
    response: object = _INCOMPLETE_PROBE_DISPATCH


class _TransportSendGuard:
    # One physical HTTP budget for the cloned transport of a single bounds
    # call. Every mounted adapter send reserves a unit before delegating, so
    # redirect hops, CCXT's own retries and failed attempts all draw from the
    # same counter and the refused send never reaches the network. During the
    # local validation pass of an excluded edge no send may start at all.
    def __init__(self, budget):
        self.remaining = budget
        self.exhausted = False
        self.dry = False
        self._edge_requests = None

    @contextmanager
    def observe_edge(self):
        requests = set()
        self._edge_requests = requests
        try:
            yield requests
        finally:
            self._edge_requests = None

    def reserve(self):
        if self.dry:
            raise _ProbeDispatchBlocked('bounds validation pass blocks the transport')
        if self.remaining <= 0:
            self.exhausted = True
            raise _HistoryRequestBudgetExhausted()
        self.remaining -= 1

    def guard(self, adapter_send):
        def guarded_send(request, *args, **kwargs):
            self.reserve()
            if self._edge_requests is not None:
                self._edge_requests.add((request.method, request.url))
            return adapter_send(request, *args, **kwargs)

        return guarded_send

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
        market = self._history_bounds_spot_market(symbol)
        if market is None:
            return self._generic_history_bounds(symbol, timeframe, time_begin, time_end)
        strategy = _HISTORY_SPOT_STRATEGIES[self.exchange_name, 'spot']

        probe = Probe(lambda tf, start, end, limit: self._history_bounds_page(market['id'], tf, start, end, limit))
        key = (self.exchange_name, 'spot', market['id'], timeframe, series)
        if strategy is bybit_spot_bounds:
            return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at,
                            max(1, min(self.limit_max, 1000)))
        return strategy(probe, timeframe, time_begin, time_end, self._history_left, key, observed_at)

    def _generic_history_bounds(self, symbol, timeframe, time_begin, time_end):
        # Generic market discovery may paginate internally. Every physical
        # send of the cloned transport pays into one shared budget, keeping
        # CCXT's normal OHLCV settings and markets separate.
        exchange = copy(self.exchange)
        # CCXT's destructor closes its session. A copied exchange must own a
        # separate transport, including when discovery or a probe raises.
        exchange.session = None
        if self.exchange.session is not None:
            exchange.session = Session()
            exchange.session.__setstate__(deepcopy(self.exchange.session.__getstate__()))
        exchange.options = deepcopy(exchange.options)
        # A fetch-history log on the source client must not absorb entries
        # recorded by the throw-away clone, in either direction.
        if isinstance(getattr(exchange, 'fetch_history_cache', None), list):
            exchange.fetch_history_cache = list(exchange.fetch_history_cache)
        guard = _TransportSendGuard(BUDGET)
        if self.exchange.session is not None:
            self._meter_cloned_transport(exchange.session, guard)
        if self._history_request_timeout is not None:
            exchange.timeout = min(exchange.timeout, int(float(self._history_request_timeout) * 1000))

        # Observation of the actual dispatch: every implicit endpoint funnels
        # its final merged params through the instance-level request seam,
        # after the endpoint has extended them over its built request. The
        # same call returns the raw response before fetch_ohlcv normalizes it.
        edge_dispatches = None
        real_request = exchange.request

        def recording_request(path, *args, **kwargs):
            if edge_dispatches is None:
                return real_request(path, *args, **kwargs)
            api = args[0] if args else kwargs.get('api')
            method = args[1] if len(args) > 1 else kwargs.get('method')
            params = args[2] if len(args) > 2 else kwargs.get('params')
            if isinstance(api, str):
                api = (api,)
            elif isinstance(api, (list, tuple)):
                api = tuple(api)
            dispatch = _ProbeDispatch((api, method, path), dict(params) if isinstance(params, dict) else params)
            edge_dispatches.append(dispatch)
            dispatch.response = real_request(path, *args, **kwargs)
            return dispatch.response

        exchange.request = recording_request
        try:
            exchange.load_markets()
            exchange.market(symbol)

            # A probe reads one page at a time, so that page carries its own wire
            # right edge: a route aligning its reply to the bound it was given
            # answers with a neighbouring opening otherwise, and the point probe
            # would lose the very edge it asked about. Planning reuses the candle
            # page rules accepted for loading, applied to this client, because it
            # resolved markets and holds the options the fetch will act on. The
            # page limit also stays inside the window the probe declared, so the
            # request can never survey more of the series than the answer is
            # judged against.
            base_params = dict(self.exchange_params)
            if self.exchange_name in PAGINATE_CONSUMING_PROBE_ROUTES:
                base_params['paginate'] = False
            paginate_mode, params_clean = (self._paginate_requested(base_params, exchange)
                                           if self.exchange_name in PAGINATE_CONSUMING_PROBE_ROUTES
                                           else (None, base_params))
            # One copy feeds planning and every probe fetch: the controls of
            # the paginator the probe never runs are gone from the wire, and
            # what stays is the caller's own compatible call.
            params_clean = {key: value for key, value in params_clean.items()
                            if key not in PAGINATOR_CONTROL_PARAMS}
            user_right = (self._resolve_user_right(params_clean, exchange)
                          if self._bounded_pages and paginate_mode is False else None)

            def request(tf, start, end, limit):
                nonlocal edge_dispatches
                ccxt_timeframe = self.get_timeframe_ccxt(tf)
                planned = None
                if self._bounded_pages and start is not None and not tf.is_calendar:
                    # A calendar bucket has no fixed stride to plan a page by,
                    # so that request keeps the untouched first-N call.
                    window_limit = limit
                    if end is not None:
                        window_limit = max(1, min(limit, (end - start) // tf.value + 1))
                    planned = self._candle_page(symbol, tf, ccxt_timeframe,
                                                np.datetime64(start, 'ms').astype(TIME_TYPE),
                                                window_limit,
                                                self._UNKNOWN_RIGHT if paginate_mode is not False
                                                else user_right,
                                                params_clean, exchange)
                    if planned is None:
                        # The effective right bound stops before this opening: the
                        # page this client would answer is empty by construction,
                        # and an unbounded request could only report a shifted one.
                        # CCXT's own local validation still runs on the blocked
                        # clone, so stock parameter errors stay visible as errors.
                        self._dry_validate_edge(exchange, guard, symbol, ccxt_timeframe,
                                                start, limit, params_clean)
                        return []
                if planned is None:
                    page_params, wire_limit = dict(params_clean), limit
                else:
                    planned_limit, fields, bound, _ = planned
                    # The probe page never grows past the opening set the caller
                    # asked for, and a degenerate source limit cannot zero it.
                    wire_limit = min(limit, max(1, planned_limit))
                    page_params = dict(params_clean)
                    for edge_field in fields:
                        page_params[edge_field] = bound
                market = expectation = None
                if self.exchange_name in PROBE_IDENTITY_ROUTES:
                    market = exchange.market(symbol)
                    expectation = self._probe_dispatch_expectation(
                        exchange, market, tf, ccxt_timeframe, start, wire_limit, planned, page_params)
                dispatched = edge_dispatches = []
                try:
                    with guard.observe_edge() as prepared:
                        ohlcv = exchange.fetch_ohlcv(symbol, ccxt_timeframe, start, wire_limit,
                                                     params=page_params)
                finally:
                    edge_dispatches = None
                # Requests can follow a redirect after CCXT has signed the URL.
                # Only repeats of the same prepared GET preserve its identity.
                # Fetch fixtures without adapter sends still prove dispatch below.
                if len(prepared) > 1 or any(method != 'GET' for method, _ in prepared):
                    return []
                # A reply is a witness only when the request CCXT actually
                # dispatched carried this market, source timeframe, candle
                # type and page edge; a foreign or unconfirmed series stays
                # unknown no matter how well its timestamps fit the window.
                if expectation is None or not self._dispatch_proves_series(expectation, dispatched, market):
                    return []
                return ohlcv

            result = exact_bounds(Probe(request), timeframe, time_begin, time_end)
            if guard.exhausted:
                # A refused send means CCXT saw an incomplete exchange.
                return UNKNOWN
            return result
        except _HistoryRequestBudgetExhausted:
            return UNKNOWN
        finally:
            exchange.request = real_request
            exchange.close()
            exchange.session = None

    @staticmethod
    def _meter_cloned_transport(session, guard):
        # Wrap the send of every cloned mounted adapter exactly once, before
        # discovery starts, so requests followed from a redirect or issued
        # through response.connection draw from the same counter. A cloned
        # standard HTTPAdapter must not repeat inside one counted send either;
        # the originals and their mounts stay as their owner configured them.
        guarded = set()
        for adapter in list(session.adapters.values()):
            if id(adapter) in guarded:
                continue
            guarded.add(id(adapter))
            if isinstance(adapter, HTTPAdapter):
                adapter.max_retries = Retry(0, read=False)
            adapter.send = guard.guard(adapter.send)

    def _dry_validate_edge(self, exchange, guard, symbol, ccxt_timeframe, start_ms, limit,
                           probe_params):
        # The page plan excludes this opening, so no candle request may leave
        # the clone. The original call still runs through CCXT so its local
        # parameter validation raises exactly as in a direct call; reaching
        # the blocked dispatch means the parameters are fine and the edge is
        # simply unprovable under this cutoff. Dry flags, UTA-style caches and
        # option writes live only for this call, keeping later probes honest.
        saved_options = deepcopy(exchange.options)
        saved_cache = getattr(exchange, 'fetch_history_cache', None)
        scratch_cache = list(saved_cache) if isinstance(saved_cache, list) else None
        if scratch_cache is not None:
            exchange.fetch_history_cache = scratch_cache
        guard.dry = True
        try:
            exchange.fetch_ohlcv(symbol, ccxt_timeframe, start_ms, limit,
                                 params=dict(probe_params))
        except _ProbeDispatchBlocked:
            pass
        finally:
            guard.dry = False
            exchange.options = saved_options
            if scratch_cache is not None:
                exchange.fetch_history_cache = saved_cache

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
        result = response.get('result')
        if (not isinstance(result, dict) or result.get('category') != 'spot'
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

    def _probe_dispatch_expectation(self, exchange, market, timeframe, ccxt_timeframe,
                                    start_ms, wire_limit, planned, probe_params):
        # Builds the accepted shape of one candle dispatch for this client:
        # (API namespace, GET paths, pinned selector values, accepted parameter keys,
        # whether caller extras keep the route compatible). None means the
        # route combination is not verified, so the answer proves nothing.
        # `pins` values are sets of accepted strings, or None for "absent".
        name = self.exchange_name
        price = probe_params.get('price')
        price = price if isinstance(price, str) else None
        bound = planned[2] if planned is not None else None
        seconds = None if timeframe.is_calendar else timeframe.value // 1000
        if name == 'bitget':
            return self._bitget_dispatch_expectation(exchange, market, timeframe,
                                                     ccxt_timeframe, start_ms, wire_limit,
                                                     bound, price, probe_params)
        if name in ('binance', 'binanceusdm', 'binancecoinm'):
            if market.get('option') is True:
                api = ('eapiPublic',)
            elif market.get('inverse') is True:
                api = ('dapiPublic',)
            elif market.get('linear') is True:
                api = ('fapiPublic',)
            elif market.get('spot') is True:
                api = ('public',)
            else:
                return None
            if price is None:
                paths = {'klines'}
            elif price == 'mark' and api in (('dapiPublic',), ('fapiPublic',)):
                paths = {'markPriceKlines'}
            else:
                return None  # Other price and market combinations use unverified routes.
            pins = {'symbol': {market['id']}, 'limit': {str(wire_limit)},
                    'interval': _probe_timeframe_acceptable_codes(exchange.timeframes,
                                                                  ccxt_timeframe,
                                                                  timeframe, False)}
            if bound is not None:
                pins['startTime'] = {str(start_ms)}
                pins['endTime'] = {str(bound)}
            return api, paths, pins, {'symbol', 'interval', 'startTime', 'endTime', 'limit'}, False
        if name == 'bybit':
            if market.get('spot') is True:
                category, paths = 'spot', {'v5/market/kline'}
            elif market.get('linear') is True:
                category = 'linear'
            elif market.get('inverse') is True:
                category = 'inverse'
            else:
                return None
            if category != 'spot':
                paths = {None: 'v5/market/kline', 'mark': 'v5/market/mark-price-kline',
                         'index': 'v5/market/index-price-kline'}.get(price)
                if paths is None:
                    return None
                paths = {paths}
            pins = {'symbol': {market['id']}, 'limit': {str(wire_limit)}, 'category': {category},
                    'interval': _probe_timeframe_acceptable_codes(exchange.timeframes,
                                                                  ccxt_timeframe,
                                                                  timeframe, True)}
            if bound is not None:
                pins['start'] = {str(start_ms)}
                pins['end'] = {str(bound)}
            return (('public',), paths, pins,
                    {'symbol', 'interval', 'start', 'end', 'limit', 'category', 'price'}, False)
        if name == 'okx':
            paths = {None: ('market/candles', 'market/history-candles'),
                     'mark': ('market/mark-price-candles',
                              'market/history-mark-price-candles')}.get(price)
            if paths is None:
                return None
            codes = _probe_timeframe_acceptable_codes(exchange.timeframes, ccxt_timeframe,
                                                      timeframe, False)
            if not timeframe.is_calendar:
                codes |= {code + 'utc' for code in codes}
            pins = {'instId': {market['id']}, 'bar': codes, 'limit': {str(wire_limit)}}
            if bound is not None and start_ms > 1:
                pins['before'] = {str(start_ms - 1)}
            if bound is not None:
                pins['after'] = {str(bound)}
            return ('public',), paths, pins, {'instId', 'bar', 'limit', 'before', 'after'}, False
        if name == 'kraken':
            pins = {'pair': {market['id']},
                    'interval': _probe_timeframe_acceptable_codes(exchange.timeframes,
                                                                  ccxt_timeframe,
                                                                  timeframe, True)}
            if seconds is not None:
                pins['since'] = {str(start_ms // 1000 - seconds)}
            return ('public',), {'OHLC'}, pins, {'pair', 'interval', 'since'}, True
        if name == 'gate':
            if market.get('spot') is not True:
                return None
            pins = {'currency_pair': {market['id']},
                    'interval': _probe_timeframe_acceptable_codes(exchange.timeframes,
                                                                  ccxt_timeframe,
                                                                  timeframe, False)}
            if seconds is not None:
                pins['from'] = {str(start_ms // 1000)}
            return (('public', 'spot'), {'candlesticks'}, pins,
                    {'currency_pair', 'interval', 'from', 'to', 'limit', 'price'}, True)
        if name == 'bitstamp':
            step = (exchange.timeframes or {}).get(str(ccxt_timeframe), str(ccxt_timeframe))
            if seconds is None or not str(step).isdigit() or int(step) != seconds:
                return None  # an unreadable or shifted step proves nothing
            pins = {'pair': {market['id']}, 'step': {str(step)}, 'limit': {str(wire_limit)},
                    'start': {str(start_ms // 1000)}}
            if seconds is not None:
                pins['end'] = {str(start_ms // 1000 + seconds * wire_limit - 1)}
            return ('public',), {'ohlc/{pair}/'}, pins, {'pair', 'step', 'start', 'end', 'limit'}, True
        return None

    def _bitget_dispatch_expectation(self, exchange, market, timeframe, ccxt_timeframe,
                                     start_ms, wire_limit, bound, price,
                                     probe_params):
        stock_spot = bool(market.get('stock')) and market.get('spot') is True
        uta = self._bitget_uta_history(probe_params, exchange)
        if uta is None and not stock_spot and exchange.check_required_credentials(False):
            return None  # the account-kind route cannot be resolved here
        history = self._bitget_history_endpoint(ccxt_timeframe,
                                                np.datetime64(start_ms, 'ms').astype(TIME_TYPE),
                                                probe_params, exchange)
        fetch_options = (exchange.options or {}).get('fetchOHLCV') or {}
        timeframe_maps = fetch_options.get('timeframes') or {}
        if stock_spot or uta is True:
            api = ('public', 'uta')
            paths = {'v3/market/history-candles' if history else 'v3/market/candles'}
            product_type = self._bitget_product_type(exchange, market)
            if product_type is None:
                return None
            if price not in (None, 'mark', 'index') or (stock_spot and price is not None):
                return None  # stock spot rejects an explicit price before any dispatch
            pins = {'symbol': {market['id']}, 'limit': {str(wire_limit)},
                    'category': {product_type},
                    'type': {price.upper()} if price is not None else None,
                    'interval': _probe_timeframe_acceptable_codes(
                        timeframe_maps.get('uta'), ccxt_timeframe, timeframe, False)}
            allowed = {'symbol', 'interval', 'category', 'type', 'startTime', 'endTime',
                       'limit', 'useHistoryEndpoint'}
        elif market.get('spot') is True:
            if price is not None:
                return None
            api = ('public', 'spot')
            paths = {'v2/spot/market/candles' if not history
                     else 'v2/spot/market/history-candles'}
            pins = {'symbol': {market['id']}, 'limit': {str(wire_limit)},
                    'granularity': _probe_timeframe_acceptable_codes(
                        timeframe_maps.get('spot'), ccxt_timeframe, timeframe, False)}
            allowed = {'symbol', 'granularity', 'startTime', 'endTime', 'limit',
                       'useHistoryEndpoint'}
        else:
            api = ('public', 'mix')
            product_type = self._bitget_product_type(exchange, market)
            if product_type is None or price not in (None, 'mark', 'index'):
                return None
            line_type = None
            if price is None:
                paths = {'v2/mix/market/candles' if not history
                         else 'v2/mix/market/history-candles'}
            elif history:
                paths = {f'v2/mix/market/history-{price}-candles'}
            else:
                paths = {'v2/mix/market/candles'}
                line_type = {price}
            pins = {'symbol': {market['id']}, 'limit': {str(wire_limit)},
                    'productType': {product_type}, 'kLineType': line_type,
                    'granularity': _probe_timeframe_acceptable_codes(
                        timeframe_maps.get('swap'), ccxt_timeframe, timeframe, False)}
            allowed = {'symbol', 'granularity', 'productType', 'kLineType', 'startTime',
                       'endTime', 'limit', 'useHistoryEndpoint'}
        if bound is not None:
            pins['endTime'] = {str(bound)}
            if not history:
                pins['startTime'] = {str(start_ms)}
        return api, paths, pins, allowed, False

    @staticmethod
    def _bitget_product_type(exchange, market):
        # The resolved market determines the family. For contracts CCXT can
        # derive it from settlement currency without caller selectors.
        if market.get('spot') is True:
            return 'SPOT'
        resolver = getattr(exchange, 'handle_product_type_and_params', None)
        if not callable(resolver):
            return None
        value, _ = resolver(market, {})
        return value if isinstance(value, str) else None

    def _dispatch_proves_series(self, expectation, observed, market):
        expected_api, paths, pins, allowed, allow_extra = expectation
        if len(observed) != 1:
            return False
        dispatch = observed[0]
        if dispatch.response is _INCOMPLETE_PROBE_DISPATCH:
            return False
        api, method, path = dispatch.route
        params = dispatch.params
        if api != expected_api or method != 'GET' or path not in paths or not isinstance(params, dict):
            return False
        for key, values in pins.items():
            if values is None:
                if key in params:
                    return False
            elif key not in params or str(params[key]) not in values:
                return False
        if not allow_extra and any(key not in allowed and key not in PROBE_TRANSPORT_NEUTRAL_KEYS for key in params):
            return False
        return self._probe_response_matches_series(api, path, pins, market, dispatch.response)

    def _probe_response_matches_series(self, api, path, pins, market, response):
        # CCXT's normalized rows omit these explicit selectors from the response.
        if self.exchange_name == 'bybit':
            result = response.get('result') if isinstance(response, dict) else None
            if not isinstance(result, dict):
                return False
            for key in ('symbol', 'category'):
                value = result.get(key)
                if not isinstance(value, str) or not value or value not in pins[key]:
                    return False
        elif self.exchange_name == 'bitstamp':
            data = response.get('data') if isinstance(response, dict) else None
            if isinstance(data, dict) and 'pair' in data:
                pair = data['pair']
                if not isinstance(pair, str) or not pair:
                    return False
                if pair.lower() == market['id'].lower():
                    return True
                info = market.get('info')
                name = info.get('name') if isinstance(info, dict) else None
                if name is None and market.get('spot') is True:
                    base, quote = market.get('baseId'), market.get('quoteId')
                    if isinstance(base, str) and base and isinstance(quote, str) and quote:
                        name = f'{base}/{quote}'
                return isinstance(name, str) and pair.lower() == name.lower()
        elif api == ('eapiPublic',) and path == 'klines':
            rows = ccxt.Exchange.to_array(response)
            if isinstance(rows, list):
                for row in rows:
                    if not isinstance(row, dict) or 'interval' not in row:
                        continue
                    interval = row['interval']
                    if not isinstance(interval, str) or not interval or interval not in pins['interval']:
                        return False
        return True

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
