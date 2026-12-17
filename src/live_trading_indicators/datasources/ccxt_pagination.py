"""CCXT page windows and the endpoint rules that determine their capacity."""

from dataclasses import dataclass
from typing import Callable


_UNKNOWN_RIGHT = object()
_DAY_MS = 86_400_000


@dataclass(frozen=True)
class PageWindow:
    left_key: str
    native_right: str
    default_fields: tuple[str, ...]
    capacity: int | Callable
    inclusive: bool = True
    unified_right: str = 'until'
    right_alias: str | None = None
    forward_unified: bool = True
    adjust: Callable | None = None

    def user_right(self, exchange, params):
        if self.left_key in params:
            # The native left edge can move the wire window away from since.
            return _UNKNOWN_RIGHT
        if params.get(self.native_right) is not None:
            value = exchange.safe_integer(params, self.native_right)
            return _UNKNOWN_RIGHT if value is None else (value, self.native_right, False)
        if params.get(self.unified_right) is None and (
                self.right_alias is None or params.get(self.right_alias) is None):
            return None
        resolver = getattr(exchange, 'safe_integer_2', None)
        if self.right_alias is not None and callable(resolver):
            value = resolver(params, self.unified_right, self.right_alias)
        else:
            value = exchange.safe_integer(params, self.unified_right)
            if value is None and self.right_alias is not None:
                value = exchange.safe_integer(params, self.right_alias)
        return _UNKNOWN_RIGHT if value is None else (value, self.unified_right, True)


class PagePlanner:
    def __init__(self, exchange, market, window, page_size, params):
        self.exchange = exchange
        self.market = market
        self.window = window
        self.page_size = page_size
        self.params = params
        self.right = _UNKNOWN_RIGHT

        resolver = getattr(exchange, 'handle_option_bool_and_params', None)
        if window is not None and callable(resolver):
            # Delegated pagination keeps the original params for the fetch.
            # Only the planner uses the copy cleaned by CCXT's option resolver.
            paginate, self.params = resolver(dict(params), 'fetchOHLCV', 'paginate', False)
            if paginate is not True:
                self.right = window.user_right(exchange, self.params)

    @property
    def user_end(self):
        return None if self.right is _UNKNOWN_RIGHT or self.right is None else self.right[0]

    def page(self, timeframe, timeframe_ccxt, since, window_limit):
        # A first-N page makes no claim about the window it surveyed.
        limit = min(window_limit, self.page_size)
        if self.right is _UNKNOWN_RIGHT:
            return limit, (), None, False

        window = self.window
        bound, field, unified = (None, None, False) if self.right is None else self.right
        fields = window.default_fields if field is None else (field,)
        if unified and not window.forward_unified:
            # CCXT sizes the wire window from since and limit.
            fields = ()
        capacity = window.capacity(self.params) if callable(window.capacity) else window.capacity
        inclusive = window.inclusive
        if window.adjust is not None:
            capacity, inclusive, fields, bound = window.adjust(
                self.exchange, self.market, timeframe, timeframe_ccxt, since, self.params,
                capacity, inclusive, fields, bound, unified)

        limit = min(limit, capacity)
        if bound is not None:
            exclusive = bound + int(inclusive)
            if exclusive <= since:
                return None
            limit = min(limit, (exclusive - since - 1) // timeframe + 1)
        if inclusive:
            edge = since + (limit - 1) * timeframe
        else:
            edge = since + limit * timeframe
            if bound is not None:
                edge = min(edge, bound)
        return limit, fields, edge, inclusive


def okx_capacity(params):
    return 100 if params.get('price') in ('mark', 'index') else 300


def bitget_uta_mode(exchange, params):
    # With credentials and no explicit flag, CCXT may discover the mode during the fetch.
    resolver = getattr(exchange, 'handle_option_and_params', None)
    if not callable(resolver):
        return None
    value, _ = resolver(dict(params), 'fetchOHLCV', 'uta')
    if value is None:
        return None if exchange.check_required_credentials(False) else False
    return exchange.safe_bool([value], 0) is True


def bitget_window(exchange, market, timeframe, timeframe_ccxt, since, params,
                  capacity, inclusive, fields, bound, unified):
    options = exchange.safe_dict(getattr(exchange, 'options', None) or {}, 'fetchOHLCV', {})
    recent_days = exchange.safe_integer(exchange.safe_dict(options, 'maxRecentDaysPerTimeframe', {}), timeframe_ccxt)
    history = exchange.safe_bool(params, 'useHistoryEndpoint', False) is True or (
        recent_days is not None and since <= exchange.milliseconds() - (recent_days - 1) * _DAY_MS)

    per_timeframe = None
    if market is not None:
        family = 'spot' if market['spot'] else 'swap'
        limits = exchange.safe_dict(exchange.safe_dict(options, family, {}), 'maxLimitPerTimeframe', {})
        per_timeframe = exchange.safe_integer(limits, timeframe_ccxt)

    if history:
        # Plan for the smaller history endpoint when CCXT may discover UTA during the fetch.
        capacity = 200 if bitget_uta_mode(exchange, params) is False else 100
        if per_timeframe is not None:
            capacity = min(capacity, per_timeframe)
        capacity = max(1, min(capacity, 90 * _DAY_MS // timeframe))
        inclusive = False
        if fields == ('endTime',):
            # CCXT derives the history start from until, then overwrites end with endTime.
            fields = ('until', 'endTime')
    elif per_timeframe is not None:
        capacity = min(capacity, per_timeframe)

    if unified and bound is not None:
        bound = min(bound, exchange.milliseconds())
    return capacity, inclusive, fields, bound
