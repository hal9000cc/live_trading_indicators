"""Bounded probes of raw candle pages, independent of the OHLCV cache."""

import logging

import numpy as np

from ..constants import TIME_TYPE_UNIT, ONE_MILLISECOND
from ..history_bounds import HistoryBounds
from ..timeframe import Timeframe

logger = logging.getLogger(__name__)

UNKNOWN = HistoryBounds('unknown')
EMPTY = HistoryBounds('empty')
BUDGET = 16
CACHE_TTL = np.timedelta64(1, 'h')
EPOCH = np.datetime64(0, TIME_TYPE_UNIT)
MILLISECOND = ONE_MILLISECOND


def as_milliseconds(time):
    return None if time is None else int(time.astype(np.int64))


def known(first, last):
    return HistoryBounds('known', first, last)


class Probe:
    def __init__(self, request, limit=BUDGET):
        self.request = request
        self.remaining = limit
        # A probe belongs to one instrument/series. Coarse discovery pages
        # must not contribute witnesses for a different native timeframe.
        self.extrema = {}

    def page(self, timeframe, start, end, limit, *, descending=False):
        if not self.remaining:
            logger.debug('History bounds: candle request budget exhausted')
            return None
        self.remaining -= 1

        rows = self.request(timeframe, as_milliseconds(start), as_milliseconds(end), limit)
        if not isinstance(rows, (list, tuple)) or len(rows) > limit:
            return None

        times = []
        for row in rows:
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
                    or (times and (t >= times[-1] if descending else t <= times[-1]))
                    or not np.isfinite(values).all() or min(values[:4]) <= 0
                    or values[4] < 0 or values[1] < max(values[0], values[3])
                    or values[2] > min(values[0], values[3])):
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


def binance_spot_bounds(probe, timeframe, begin, end, cache, key, observed_at):
    first_global = cache.get(key, observed_at)
    if begin is None or first_global is not None:
        if first_global is None:
            first_global = binance_global_left(probe, timeframe)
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
        first_global = binance_global_left(probe, timeframe)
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
            if binance_global_left(probe, timeframe) != first:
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


def bybit_global_left(probe, timeframe, end, limit):
    month = Timeframe.t1M
    coarse = probe.page(month, EPOCH, end, limit, descending=True)
    if not coarse:
        logger.debug('Bybit global left: no usable monthly candidate')
        return None

    candidate = coarse[-1]
    candidate_end = min(end, month.next_bar_time(candidate) - ONE_MILLISECOND)
    candidate_end = timeframe.begin_of_tf(candidate_end)
    verified = bybit_reverse(probe, timeframe, candidate, candidate_end, limit)
    if candidate == EPOCH:
        return verified[0] if verified else None

    earlier = bybit_reverse(probe, month, EPOCH, month.prev_bar_time(candidate), limit)
    if earlier is None:
        logger.debug('Bybit global left: candidate month %s, native verification %s, earlier coverage unproven',
                     candidate, verified)
        return None

    # Earlier monthly candles exist. They cannot be excluded based on the later
    # candidate. Verify the leading month at the requested resolution instead.
    earliest_end = timeframe.begin_of_tf(month.next_bar_time(EPOCH) - ONE_MILLISECOND)
    earliest = bybit_reverse(probe, timeframe, EPOCH, earliest_end, limit)
    return earliest[0] if earliest else None


def bybit_spot_bounds(probe, timeframe, begin, end, cache, key, observed_at, limit):
    floor = cache.get(key, observed_at)
    if begin is None:
        if floor is None:
            floor = bybit_global_left(probe, timeframe, end, limit)
            if floor is None:
                return UNKNOWN
            cache.put(key, observed_at, floor)
        if end < floor:
            return EMPTY
        right = probe.page(timeframe, None, timeframe.next_bar_time(end) - ONE_MILLISECOND, 1, descending=True)
        first = floor
        if not right and timeframe not in probe.extrema:
            cache.discard(key)
            return UNKNOWN
        return bybit_confirm_tail(probe, timeframe, first, end, limit)
    if floor is not None and end < floor:
        return EMPTY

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


def bybit_confirm_tail(probe, timeframe, first, end, limit):
    """Keep all native witnesses and examine only the unverified suffix.

    Repeating a clipped latest response is not proof that its right edge is
    final. Empty or unusable suffix pages are inconclusive for this API.
    """
    witnessed = probe.extrema.get(timeframe)
    if witnessed is None or witnessed[0] < first or witnessed[1] < first:
        return UNKNOWN
    last = witnessed[1]
    cutoff = timeframe.next_bar_time(end) - ONE_MILLISECOND
    while last < end:
        page = probe.page(timeframe, timeframe.next_bar_time(last), cutoff, limit, descending=True)
        if not page:
            return UNKNOWN
        last = probe.extrema[timeframe][1]
    return known(first, last) if last == end else UNKNOWN
