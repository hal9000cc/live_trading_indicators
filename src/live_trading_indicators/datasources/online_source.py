from abc import abstractmethod
from contextvars import ContextVar

import numpy as np

from ..constants import TIME_TYPE, TIME_UNITS_IN_ONE_DAY, ONE_MILLISECOND
from ..exceptions import LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound
from ..timeframe import Timeframe
from .history_bounds import Probe, UNKNOWN, exact_bounds, valid_candle_time, valid_ohlcv


_active_read = ContextVar('ohlcv_source_read', default=None)
_active_market_read = ContextVar('ohlcv_market_read', default=None)


class _MarketChanged(Exception):
    """Restart local planning before the first candle request."""


class _MarketRead:
    def __init__(self, source_data, original, resolved):
        self.source_data = source_data
        self.original = original
        self.symbol = original if resolved is None else resolved
        self.unresolved = resolved is None
        self.catalogue_failures = 0
        self.pending = True

    def matches(self, source_data, symbol):
        return self.source_data is source_data and self.symbol == symbol


def _valid_times(time, open_, high, low, close, volume, *, positive_low=False):
    # Nested fields can otherwise broadcast a two-dimensional mask over time.
    # Reject their shape so partial-page diagnostics can inspect scalar neighbours.
    if any(column.ndim != 1 or column.shape != time.shape
           for column in (time, open_, high, low, close, volume)):
        raise ValueError('OHLCV columns must be one-dimensional and equally sized')
    valid = valid_ohlcv(open_, high, low, close, volume, positive_low=positive_low)
    return time[valid & ~np.isnat(time)]


def strict_times(timeframe, time, *values):
    labels = _valid_times(time, *values, positive_low=True)
    unique, counts = np.unique(time, return_counts=True)
    labels = np.intersect1d(labels, unique[counts == 1])
    if timeframe.is_calendar or timeframe == Timeframe.t1w:
        return np.array([label for label in labels if timeframe.begin_of_tf(label) == label], dtype=TIME_TYPE)
    return labels[labels.astype(np.int64) % timeframe.value == 0]


class _SourceRead:
    def __init__(self, adapter, request, symbol, timeframe, proof=None, cutoff=None):
        self.adapter = adapter
        self.request = request
        self.symbol = symbol
        self.timeframe = timeframe
        self.pages = []
        self.empty_windows = []
        self.has_rows = False
        self.observed_pages = []
        self.cacheable = True
        self.proof = proof
        self.cutoff = cutoff
        self.source_rows = None

    def run(self, start, end):
        self.start, self.end = start, end
        token = _active_read.set(self)
        try:
            bars = self.adapter.bars_online_request(self.symbol, self.timeframe, start, end)
        except (_MarketChanged, LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound):
            raise
        except Exception as error:
            self.record_partial_pages()
            if self.request is not None:
                self.request.annotate(error, 'read_failed')
            raise
        finally:
            _active_read.reset(token)
        self.has_rows = bars is not None and len(bars[0]) > 0
        windows = None
        if self.request is None:
            return bars
        if self.timeframe == self.request.timeframe:
            windows = self.request.empty_windows
        elif self.timeframe == TIME_UNITS_IN_ONE_DAY:
            windows = self.request.empty_day_windows
        if windows is not None:
            for left, right in self.empty_windows:
                left, right = max(left, start), min(right, end)
                if left <= right:
                    windows.append((left, right))
        return bars

    def record_source_rows(self, rows, begin, end, *, returned):
        if self.source_rows is None:
            self.source_rows = {}
        decoded = {}
        for row in rows:
            opening = valid_candle_time(row, self.timeframe, begin, end)
            if opening is None or row[0] not in returned:
                continue
            values = tuple(float(value) for value in row[1:6])
            decoded[opening] = None if opening in decoded else values
        for opening, values in decoded.items():
            previous = self.source_rows.setdefault(opening, values)
            if previous != values:
                self.source_rows[opening] = None

    def reconcile_start_before_prefix(self):
        if self.proof is None or self.proof.key is None:
            return
        labels = self.observed_times(None, min(self.cutoff, self.proof.observed_at))
        if len(labels):
            self.proof.observe(labels[0])
            self.proof.save(publish=False)

    def observed_times(self, bars, cutoff):
        if self.source_rows is not None:
            labels = np.array(sorted(time for time, data in self.source_rows.items() if data is not None),
                              dtype=TIME_TYPE)
            if bars is not None:
                labels = np.intersect1d(labels, strict_times(self.timeframe, *bars))
        elif self.observed_pages:
            labels, counts = np.unique(np.concatenate(self.observed_pages), return_counts=True)
            labels = labels[counts == 1]
            if bars is not None:
                labels = np.intersect1d(labels, strict_times(self.timeframe, *bars))
        elif bars is not None:
            labels = strict_times(self.timeframe, *bars)
        else:
            return np.empty(0, dtype=TIME_TYPE)
        return labels[(labels >= self.start) & (labels <= min(self.end, cutoff))]

    def record_surveyed_page(self, start, end, time, *values):
        # Only bounded pages whose capacity holds the entire grid can call this.
        # Malformed or duplicate rows leave the absence of other bars uncertain.
        try:
            labels = _valid_times(time, *values)
        except ValueError:
            # Unusable columns prove nothing; keep the paginator's own outcome.
            return
        if (len(labels) != len(time) or self.timeframe.is_calendar
                or np.any(time.astype(np.int64) % self.timeframe.value)
                or np.any(time < start) or np.any(time > end)
                or np.any(time[1:] <= time[:-1])):
            return
        gap_starts = np.r_[start, time + self.timeframe.timedelta64()]
        gap_ends = np.r_[time - ONE_MILLISECOND, end]
        self.empty_windows.extend(zip(gap_starts[gap_starts <= gap_ends],
                                      gap_ends[gap_starts <= gap_ends]))

    def record_partial_pages(self):
        # These pages reached the paginator before a later read failed.
        if self.request is None:
            return
        for page_start, page_end, rows in self.pages:
            rows = list(rows)
            try:
                time, *values = (np.asarray(field, dtype=dtype)
                                 for field, dtype in zip(zip(*rows), (TIME_TYPE,) + (float,) * 5))
                labels = _valid_times(time, *values)
            except (TypeError, ValueError, OverflowError):
                # Keep the vectorized path for normal pages. A malformed row
                # must not erase independently valid neighbours or mask the read error.
                labels = []
                for row in rows:
                    try:
                        if len(row) < 6:
                            continue
                        time = np.asarray([row[0]], dtype=TIME_TYPE)
                        values = [np.asarray([value], dtype=float) for value in row[1:6]]
                        labels.extend(_valid_times(time, *values))
                    except (TypeError, ValueError, OverflowError, IndexError, KeyError):
                        continue
                labels = np.asarray(labels, dtype=TIME_TYPE)
            labels = labels[(labels >= max(self.start, page_start)) & (labels <= min(self.end, page_end))]
            if not self.timeframe.is_calendar:
                labels = labels[labels.astype(np.int64) % self.timeframe.value == 0]
            self.request.observe(self.timeframe, labels)

    def accept_day(self, day, cutoff):
        if self.has_rows and self.request is not None:
            labels = _valid_times(day.time, day.open, day.high, day.low, day.close, day.volume)
            self.request.observe(self.timeframe, labels[(labels >= self.start) & (labels <= cutoff)])


class OnlineSource:

    def history_bounds(self, symbol, timeframe, time_begin, time_end, *, observed_at, series):
        """Optional proof hook, using aligned inclusive source opening times."""
        request = getattr(self, '_history_bounds_page', None)
        if request is None:
            return UNKNOWN
        probe = Probe(lambda tf, start, end, limit: request(symbol, tf, start, end, limit))
        return exact_bounds(probe, timeframe, time_begin, time_end)

    @staticmethod
    @abstractmethod
    def datasource_name():
        pass

    @abstractmethod
    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        pass

    def _current_read(self, symbol, timeframe):
        read = _active_read.get()
        if read is not None and read.adapter is self and read.symbol == symbol and read.timeframe == timeframe:
            return read

    def _confirm_empty_window(self, symbol, timeframe, start, end):
        """Record a fully surveyed inclusive interval with no quotes."""
        read = self._current_read(symbol, timeframe)
        if read is not None:
            read.empty_windows.append((start, end))
