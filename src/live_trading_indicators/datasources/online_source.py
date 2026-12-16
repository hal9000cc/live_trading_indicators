from abc import abstractmethod
from contextvars import ContextVar

import numpy as np

from ..constants import TIME_TYPE, TIME_UNITS_IN_ONE_DAY, ONE_MILLISECOND
from ..exceptions import LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound
from .history_bounds import Probe, UNKNOWN, exact_bounds


_active_read = ContextVar('ohlcv_source_read', default=None)


def _valid_times(time, open_, high, low, close, volume):
    # Nested fields can otherwise broadcast a two-dimensional mask over time.
    # Reject their shape so partial-page diagnostics can inspect scalar neighbours.
    if any(column.ndim != 1 or column.shape != time.shape
           for column in (time, open_, high, low, close, volume)):
        raise ValueError('OHLCV columns must be one-dimensional and equally sized')
    valid = (np.isfinite(open_) & np.isfinite(high) & np.isfinite(low) & np.isfinite(close)
             & np.isfinite(volume) & (open_ > 0) & (close > 0) & (volume >= 0)
             & (high >= open_) & (high >= close) & (low <= open_) & (low <= close))
    return time[valid & ~np.isnat(time)]


class _SourceRead:
    def __init__(self, adapter, request, symbol, timeframe):
        self.adapter = adapter
        self.request = request
        self.symbol = symbol
        self.timeframe = timeframe
        self.pages = []
        self.empty_windows = []
        self.has_rows = False

    def run(self, start, end):
        self.start, self.end = start, end
        token = _active_read.set(self)
        try:
            bars = self.adapter.bars_online_request(self.symbol, self.timeframe, start, end)
        except (LTIExceptionBadParameterValue, LTIExceptionSymbolNotFound):
            raise
        except Exception as error:
            self.record_partial_pages()
            self.request.annotate(error, 'read_failed')
            raise
        finally:
            _active_read.reset(token)
        self.has_rows = bars is not None and len(bars[0]) > 0
        windows = None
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
        if self.has_rows:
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
