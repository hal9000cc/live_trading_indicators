"""Bounded probes of raw candle pages, independent of the OHLCV cache."""

import logging

import numpy as np

from ..constants import TIME_TYPE_UNIT, ONE_MILLISECOND
from ..history_bounds import HistoryBounds
from .ccxt_capabilities import SelectionOrder

logger = logging.getLogger(__name__)

UNKNOWN = HistoryBounds('unknown')
EMPTY = HistoryBounds('empty')
BUDGET = 16
CACHE_TTL = np.timedelta64(1, 'h')
EPOCH = np.datetime64(0, TIME_TYPE_UNIT)
MILLISECOND = ONE_MILLISECOND

_ABSENT = object()


def as_milliseconds(time):
    if time is None:
        return None
    if isinstance(time, (int, np.integer)):
        return int(time)
    return int(time.astype(np.int64))


def known(first, last):
    return HistoryBounds('known', first, last)


class HistoryRequestBudgetExhausted(Exception):
    pass


def binary_search_limit(range_seconds):
    """Call limit for a global binary search over the full original range.

    The approved budget divides a one-second grid of the whole range up to the
    UTC cutoff, adds a 20% margin and never falls below the base limit. One
    binary division per level is the worst case, and the base budget is not
    added on top. N is the number of one-second positions, so the grid is only
    a limit formula and no candle array is ever built.
    """
    positions = int(range_seconds)
    if positions <= 1:
        return BUDGET
    divisions = (positions - 1).bit_length()  # ceil(log2(N))
    return max(BUDGET, (6 * divisions + 4) // 5)  # ceil(1.2 * divisions)


class FetchBudget:
    """One limit on actual ``exchange.fetch`` calls of a bounds operation.

    Market loading, market lookups, every page and every CCXT retry that
    re-enters the fetch seam pay into the same counter. Redirect hops and
    transport repeats below a single fetch are not counted. A refused call
    never starts, and a global binary search only raises the limit once;
    already-spent calls count against the raised limit.
    """

    def __init__(self, limit=BUDGET):
        self.limit = limit
        self.used = 0
        self.exhausted = False

    def widen(self, limit):
        self.limit = max(self.limit, limit)

    def reserve(self):
        if self.used >= self.limit:
            self.exhausted = True
            logger.debug('History bounds: exchange.fetch budget exhausted')
            raise HistoryRequestBudgetExhausted()
        self.used += 1

    def install(self, exchange):
        """Wrap the exchange.fetch seam; the result must go to restore()."""
        previous = vars(exchange).get('fetch', _ABSENT)
        real_fetch = exchange.fetch
        budget = self

        def counted_fetch(*args, **kwargs):
            budget.reserve()
            return real_fetch(*args, **kwargs)

        exchange.fetch = counted_fetch
        return previous

    @staticmethod
    def restore(exchange, previous):
        if previous is _ABSENT:
            exchange.__dict__.pop('fetch', None)
        elif previous is not None:
            exchange.fetch = previous


def valid_candle_time(row, timeframe, start, end):
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    stamp = row[0]
    if not isinstance(stamp, (str, int, np.integer)) or isinstance(stamp, bool):
        return None
    try:
        t = np.datetime64(int(stamp), TIME_TYPE_UNIT)
        values = [np.nan if field is None else float(field) for field in row[1:6]]
    except (TypeError, ValueError, OverflowError):
        return None
    if (np.isnat(t) or timeframe.begin_of_tf(t) != t
            or (start is not None and t < start) or (end is not None and t > end)
            or not np.isfinite(values).all() or min(values[:4]) <= 0
            or values[4] < 0 or values[1] < max(values[0], values[3])
            or values[2] > min(values[0], values[3])):
        return None
    return t


class Probe:
    def __init__(self, request, limit=BUDGET, budget=None, prefix_request=None):
        self.request = request
        self.prefix_request = prefix_request
        # A probe with a shared FetchBudget counts calls at the exchange.fetch
        # seam instead of a private page counter, so a global binary search is
        # never cut at the base budget.
        self.budget = budget
        self.remaining = limit
        # A probe belongs to one instrument/series. Coarse discovery pages
        # must not contribute witnesses for a different native timeframe.
        self.extrema = {}

    def select_binary_budget(self, end):
        if self.budget is not None:
            self.budget.widen(binary_search_limit(as_milliseconds(end) // 1000))

    def page(self, timeframe, start, end, limit, *, descending=False, full_prefix=False):
        if self.budget is None:
            if not self.remaining:
                logger.debug('History bounds: candle request budget exhausted')
                return None
            self.remaining -= 1

        request = self.prefix_request if full_prefix and self.prefix_request is not None else self.request
        rows = request(timeframe, as_milliseconds(start), as_milliseconds(end), limit)
        if not isinstance(rows, (list, tuple)) or len(rows) > limit:
            return None
        if start is not None:
            start = np.datetime64(as_milliseconds(start), TIME_TYPE_UNIT)
        if end is not None:
            end = np.datetime64(as_milliseconds(end), TIME_TYPE_UNIT)

        times = []
        for row in rows:
            t = valid_candle_time(row, timeframe, start, end)
            if t is None or (times and (t >= times[-1] if descending else t <= times[-1])):
                return None
            times.append(t)
        if times:
            previous = self.extrema.get(timeframe, (times[0], times[0]))
            self.extrema[timeframe] = (min(previous[0], min(times)),
                                       max(previous[1], max(times)))
        return times

    def exact(self, timeframe, time, *, descending=False):
        cutoff = timeframe.next_bar_time(time) - ONE_MILLISECOND
        return self.page(timeframe, time, cutoff, 1, descending=descending) == [time]


def exact_bounds(probe, timeframe, begin, end, *, descending=False):
    if begin is None:
        return UNKNOWN
    first = probe.exact(timeframe, begin, descending=descending)
    last = first if begin == end else probe.exact(timeframe, end, descending=descending)
    if first and last:
        return known(begin, end)
    return UNKNOWN


class GlobalLeftCache:
    """Per-adapter proof cache. Failures and interval-local edges are excluded."""

    def __init__(self):
        self._entries = {}

    def __bool__(self):
        return bool(self._entries)

    def matching_floors(self, prefix, observed_at):
        for key in tuple(self._entries):
            if key[:len(prefix)] == prefix:
                floor = self.get(key, observed_at)
                if floor is not None:
                    yield key, floor

    def get(self, key, observed_at):
        entry = self._entries.get(key)
        if entry is not None:
            timestamp, checked_at = entry
            if checked_at <= observed_at < checked_at + CACHE_TTL:
                return timestamp
            self._entries.pop(key, None)
        return None

    def put(self, key, observed_at, timestamp):
        self._entries[key] = (timestamp, observed_at)

    def discard(self, key):
        self._entries.pop(key, None)


def refuted_floor(probe, timeframe, begin, floor):
    """True when the bounded window shows a valid candle strictly before the
    cached floor. A correct empty list over the whole gap refutes nothing; an
    unusable response cannot confirm the floor either, and the caller stops."""
    earlier = probe.page(timeframe, begin, floor - ONE_MILLISECOND, 1)
    if earlier is None:
        return None
    return bool(earlier)


def binance_global_left(probe, timeframe):
    page = probe.page(timeframe, EPOCH, None, 1)
    if not page:
        return None
    first = page[0]
    if first == EPOCH:
        return first

    # The forward candidate must be present at the same reverse cutoff, and
    # there must be no predecessor in the independently directed request.
    if (probe.page(timeframe, None, first, 1) == [first]
            and probe.page(timeframe, None, timeframe.prev_bar_time(first), 1) == []):
        return first
    return None


def binary_global_left(probe, timeframe, end):
    """Locate the first available opening T by existence probes on the source
    timeframe, then prove the whole scale below T with one full-prefix query.

    Existence over ``[left..middle]`` is monotone, so each answer halves the
    remaining range; an empty single point never excludes an earlier range
    because every probe surveys a full interval. The search re-enters when a
    still-earlier candle surfaces and spends no more than the shared fetch
    budget; exhaustion raises and nothing is stored.
    """
    first_slot = timeframe.begin_of_tf(EPOCH)
    if first_slot < EPOCH:
        first_slot = timeframe.next_bar_time(first_slot)
    if end < first_slot:
        return None

    right = end
    while True:
        left = first_slot
        while left < right:
            midpoint = as_milliseconds(left) + (as_milliseconds(right) - as_milliseconds(left)) // 2
            middle = max(left, timeframe.begin_of_tf(midpoint))
            half = probe.page(timeframe, left, middle, 1)
            if half is None:
                return None
            if half:
                right = half[0]
            else:
                left = timeframe.next_bar_time(middle)

        # Pin the candidate independently of the range that located it.
        if probe.page(timeframe, right, right, 1) != [right]:
            return None
        if right == EPOCH:
            return right

        prefix = probe.page(timeframe, EPOCH, right - ONE_MILLISECOND, 1, full_prefix=True)
        if prefix is None:
            return None
        if not prefix:
            logger.debug('History bounds: verified empty full prefix strictly before %s', right)
            return right
        # The prefix itself located an earlier candle. Refine within budget.
        right = prefix[0]


def global_left(probe, timeframe, end, capabilities):
    """First available opening for a global search, or None when unproven.

    A direct market lookup answers the forward order; the backward order uses
    the binary search with the full empty-prefix proof. Without a fitting
    full-range record the global start stays unproven.
    """
    if capabilities is None or not capabilities.full_range:
        return None
    if capabilities.order is SelectionOrder.BACKWARD:
        return binary_global_left(probe, timeframe, end)
    return binance_global_left(probe, timeframe)


def binance_spot_bounds(probe, timeframe, begin, end, cache, key, observed_at, capabilities=_ABSENT):
    # The direct BinanceSource has a native strategy with its own proofs.
    # An explicit None comes from CCXT and means the market has no declaration.
    def find_first():
        if capabilities is _ABSENT:
            return binance_global_left(probe, timeframe)
        if capabilities is not None and capabilities.full_range and capabilities.order is SelectionOrder.BACKWARD:
            probe.select_binary_budget(end)
        return global_left(probe, timeframe, end, capabilities)

    first_global = cache.get(key, observed_at)
    if begin is None or first_global is not None:
        if first_global is None:
            first_global = find_first()
            if first_global is None:
                return UNKNOWN
            cache.put(key, observed_at, first_global)
        if end < first_global:
            # Check the historical cutoff even for a cached floor.
            if probe.page(timeframe, None, end, 1) == []:
                return EMPTY
            cache.discard(key)
            return UNKNOWN
        if begin is None or begin <= first_global:
            page = probe.page(timeframe, None, end, 1)
            if page and page[0] >= first_global:
                if page[0] < end:
                    after = probe.page(timeframe, timeframe.next_bar_time(page[0]), None, 1)
                    if after is None or (after and after[0] <= end):
                        return UNKNOWN
                return known(first_global, page[0])
            cache.discard(key)
            return UNKNOWN

    first_page = probe.page(timeframe, max(begin, EPOCH), None, 1)
    last_page = probe.page(timeframe, None, end, 1)
    if first_page is None or last_page is None:
        return UNKNOWN
    if not last_page:
        first_global = find_first()
        if first_global is not None and end < first_global and first_page == [first_global]:
            cache.put(key, observed_at, first_global)
            return EMPTY
        return UNKNOWN

    last = last_page[0]
    if last < begin:
        if first_page and first_page[0] > end:
            return EMPTY
        return UNKNOWN
    if not first_page:
        return UNKNOWN
    first = first_page[0]
    if first > last:
        return UNKNOWN
    if first > begin:
        before = probe.page(timeframe, None, timeframe.prev_bar_time(first), 1)
        if before is None or (before and before[0] >= begin):
            return UNKNOWN
        if not before and first_global != first:
            if find_first() != first:
                return UNKNOWN
            cache.put(key, observed_at, first)
    if last < end:
        after = probe.page(timeframe, timeframe.next_bar_time(last), None, 1)
        if after is None or (after and after[0] <= end):
            return UNKNOWN
    return known(first, last)


def bybit_reverse(probe, timeframe, begin, end, limit):
    """Walk backwards from the cutoff. Missing or stalled pages end the proof."""
    right = None
    cursor = end
    while cursor >= begin:
        cutoff = timeframe.next_bar_time(cursor) - ONE_MILLISECOND
        page = probe.page(timeframe, begin, cutoff, limit, descending=True)
        if not page:
            logger.debug('Bybit reverse: no usable page for %s through %s', begin, cursor)
            return None
        if right is None:
            right = page[0]
        # An earlier exact probe may already have proved this left edge.
        # Leave the remaining budget for the still unverified right tail.
        if page[-1] == begin or probe.extrema[timeframe][0] == begin:
            return begin, right

        cursor = timeframe.prev_bar_time(page[-1])
    return None


def bybit_spot_bounds(probe, timeframe, begin, end, cache, key, observed_at, limit, capabilities=None):
    floor = cache.get(key, observed_at)
    if begin is None:
        cold = floor is None
        if cold:
            if capabilities is None or not capabilities.full_range:
                return UNKNOWN
            if capabilities.order is SelectionOrder.BACKWARD:
                probe.select_binary_budget(end)
            existence = probe.page(timeframe, EPOCH, end, 1)
            if existence is None:
                logger.debug('Bybit global start unproved: unusable full-scale coverage response')
                return UNKNOWN
            if not existence:
                logger.debug('Bybit global start unproved: no candidate in the full-scale survey')
                return UNKNOWN
            floor = global_left(probe, timeframe, end, capabilities)
            if floor is None:
                logger.debug('Bybit global start unproved: the prefix survey on %s '
                             'did not settle coverage of the full scale', timeframe)
                return UNKNOWN
        if end < floor:
            return EMPTY
        right = probe.page(timeframe, None, timeframe.next_bar_time(end) - ONE_MILLISECOND, 1, descending=True)
        if not right or right[0] < floor:
            if right or right == []:
                cache.discard(key)
            logger.debug('Bybit global bounds unverified: independent right edge unavailable')
            return UNKNOWN
        result = bybit_confirm_tail(probe, timeframe, floor, end, limit, last=right[0])
        if result.status == 'known' and cold:
            cache.put(key, observed_at, floor)
        if result.status == 'unknown':
            logger.debug('Bybit global bounds unverified: unproved right edge after tail survey')
        return result
    if floor is not None and end < floor:
        return EMPTY
    if floor is not None and begin < floor:
        earlier = refuted_floor(probe, timeframe, begin, floor)
        if earlier is None:
            return UNKNOWN
        if earlier:
            # The find alone does not set a new first label; the bounded
            # search re-proves the edges without the refuted cache entry.
            cache.discard(key)
            floor = None

    begin = max(begin, floor) if floor is not None else begin
    probe.exact(timeframe, begin, descending=True)
    if begin != end:
        probe.exact(timeframe, end, descending=True)
    if probe.extrema.get(timeframe) == (begin, end):
        return known(begin, end)

    bybit_reverse(probe, timeframe, begin, end, limit)
    witnessed = probe.extrema.get(timeframe)
    # A missing page cannot erase the exact left witness from an earlier page.
    if witnessed is None or witnessed[0] != begin:
        return UNKNOWN
    return bybit_confirm_tail(probe, timeframe, begin, end, limit)


def bybit_confirm_tail(probe, timeframe, first, end, limit, *, last=None):
    """Keep all native witnesses and examine only the unverified suffix.

    Repeating a clipped latest response is not proof that its right edge is
    final. Empty or unusable suffix pages are inconclusive for this API.
    """
    witnessed = probe.extrema.get(timeframe)
    if witnessed is None or witnessed[0] < first or witnessed[1] < first:
        return UNKNOWN
    if last is None:
        last = witnessed[1]
    cutoff = timeframe.next_bar_time(end) - ONE_MILLISECOND
    while last < end:
        page = probe.page(timeframe, timeframe.next_bar_time(last), cutoff, limit, descending=True)
        if not page:
            return UNKNOWN
        last = page[0]
    return known(first, last) if last == end else UNKNOWN
