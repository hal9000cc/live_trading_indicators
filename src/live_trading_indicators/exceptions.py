from contextvars import ContextVar as _ContextVar
from dataclasses import dataclass as _dataclass
from typing import Optional as _Optional

import numpy as _np

from .constants import TIME_TYPE_UNIT as _TIME_UNIT, TIME_UNITS_IN_ONE_DAY as _ONE_DAY


@_dataclass(frozen=True)
class OHLCVErrorDetails:
    reason: str
    side: _Optional[str]
    requested_start: _Optional[_np.datetime64]
    requested_end: _Optional[_np.datetime64]
    boundary_kind: _Optional[str]
    known_start: _Optional[_np.datetime64]
    known_end: _Optional[_np.datetime64]
    observed_first: _Optional[_np.datetime64]
    observed_last: _Optional[_np.datetime64]


_active_ohlcv_request = _ContextVar('active_ohlcv_request', default=None)


def _ohlcv_request(owner, symbol):
    request = _active_ohlcv_request.get()
    if request is not None and request.matches(owner, symbol):
        return request


def _utc_ms(value):
    if value is None:
        return None
    value = _np.datetime64(value, _TIME_UNIT)
    return None if _np.isnat(value) else value


class _OHLCVRequest:
    def __init__(self, indicators, symbol):
        self.indicators = indicators
        self.symbol = symbol
        self.timeframe = None
        self.start = self.end = None
        self.clear_observations()

    def clear_observations(self):
        self.first = self.last = None
        self.clock_time = None
        self.partial = False
        self.empty_windows = []
        self.empty_day_windows = []
        self.aggregate_days = []

    def matches(self, owner, symbol):
        return (owner is self.indicators or owner is self.indicators.source_data) and symbol == self.symbol

    def observe(self, timeframe, times):
        if self.start is None or self.end is None:
            return
        if timeframe != self.timeframe:
            if (timeframe != _ONE_DAY or self.timeframe is None
                    or (not self.timeframe.is_calendar and self.timeframe <= _ONE_DAY)):
                return
            if times.size:
                self.aggregate_days.append(times)
            # Daily rows before the first requested aggregate opening belong
            # to another candle, so cannot establish partial coverage here.
            first = self.timeframe.begin_of_tf(self.start)
            if first < self.start:
                first = self.timeframe.next_bar_time(first)
            times = times[times >= first]
        times = times[(times >= self.start) & (times <= self.end)]
        if times.size:
            self.partial = True
            if timeframe == self.timeframe:
                first, last = times.min(), times.max()
                self.first = first if self.first is None else min(self.first, first)
                self.last = last if self.last is None else max(self.last, last)

    @staticmethod
    def _covers(windows, first, last):
        next_start = first
        for start, end in sorted(windows):
            if start > next_start:
                return False
            if end >= last:
                return True
            next_start = max(next_start, end + _np.timedelta64(1, _TIME_UNIT))
        return False

    def confirms_empty_window(self):
        if self.start is None or self.end is None:
            return False
        if self._covers(self.empty_windows, self.start, self.end):
            return True
        if self.timeframe is None or (not self.timeframe.is_calendar and self.timeframe <= _ONE_DAY):
            return False
        # Absence of a synthetic candle requires all of its constituent days,
        # even when the public window ends part way through that candle.
        first = self.timeframe.begin_of_tf(self.start)
        if first < self.start:
            first = self.timeframe.next_bar_time(first)
        last = self.timeframe.begin_of_tf(self.end)
        return first <= last and self._covers(
            self.empty_day_windows, first,
            self.timeframe.next_bar_time(last) - _np.timedelta64(1, _TIME_UNIT))

    def annotate(self, error, reason='unknown', side=None, boundary_kind=None, known_start=None, known_end=None):
        error.details = OHLCVErrorDetails(
            reason, side, _utc_ms(self.start), _utc_ms(self.end),
            boundary_kind, _utc_ms(known_start), _utc_ms(known_end), _utc_ms(self.first), _utc_ms(self.last))
        return error

    def coverage_error(self, error, side=None, partial=False):
        if self.partial or partial:
            return self.annotate(error, 'incomplete_coverage', side)
        if self.confirms_empty_window():
            return self.annotate(error, 'no_data')
        return self.annotate(error)


class LTIException(Exception):
    details = None


class LTIExceptionBadOfflineDataSource(Exception):
    def __init__(self, reason):
        super().__init__(f'Bad offline data source: {reason}')


class LTIExceptionBadTimeParameter(LTIException):
    def __init__(self, value):
        self.value = value
        super().__init__(f'Bad date or time value: {value}')


class LTIExceptionSymbolNotFound(LTIException):
    def __init__(self, symbol):
        self.symbol = symbol
        super().__init__(f'Symbol not found: {symbol}')


class LTIExceptionEmptyBarData(LTIException):
    def __init__(self):
        super().__init__('Empty bar data')


class LTIExceptionCacheMiss(LTIException):
    def __init__(self, symbol, timeframe, day):
        super().__init__(f'Local quotation cache is missing {symbol} {timeframe} data for {day} UTC')


class LTIExceptionBadTimeframeValue(LTIException):
    def __init__(self, value):
        self.value = value
        super().__init__(f'Bad timeframe value: {value}')


class LTIExceptionTimeBeginLaterTimeEnd(LTIException):
    def __init__(self, time_begin, time_end):
        self.time_begin = time_begin
        self.time_end = time_end
        # Keep the original objects in e.args (types and order); the readable
        # message is produced by __str__ so that args stay machine-checkable.
        super().__init__(time_begin, time_end)

    def __str__(self):
        return f'Time begin {self.time_begin} is later than time end {self.time_end}'


class LTIExceptionTooManyEmptyBars(LTIException):
    def __init__(self, source_name, symbol, timeframe, first_bar_time, end_bar_time, fraction, consecutive):
        self.source_name = source_name
        self.symbol = symbol
        self.timeframe = timeframe
        self.first_bar_time = first_bar_time
        self.end_bar_time = end_bar_time
        self.fraction = fraction
        self.consecutive = consecutive
        super().__init__(
            f'Too many empty bars: fraction {fraction}, consecutive {consecutive}. '
            f'Source {source_name}, symbol {symbol}, timeframe {timeframe!s}, date {first_bar_time} - {end_bar_time}.')


class LTIExceptionQuotationDataNotFound(LTIException):
    def __init__(self, symbol, date):
        self.symbol = symbol
        self.date = date
        super().__init__(f'Quotation data not found! Symbol {self.symbol}, date {self.date}.')


class LTIExceptionIndicatorNotSupported(LTIException):
    # Derived sources (Range Bars) reject the indicators that need lower timeframe candles
    # before any request for those candles; the message carries the public indicator name.
    def __init__(self, indicator_name):
        self.indicator_name = indicator_name
        super().__init__(f'{indicator_name} is not supported on Range Bars.')


class LTIExceptionIndicatorNotFound(LTIException, AttributeError):
    # AttributeError keeps dynamic attribute access (hasattr/getattr/copy) on the standard
    # Python protocol while explicit lookups still surface the domain class with its name.
    def __init__(self, indicator_name):
        self.indicator_name = indicator_name
        super().__init__(f'Indicator "{self.indicator_name}" not found.')


class LTIExceptionOutOfThePeriod(LTIException):
    def __init__(self):
        super().__init__('Time out of the work period')


class LTIExceptionBadDatasource(LTIException):
    def __init__(self, source, module_not_found_name=None):

        self.source = source

        if module_not_found_name == 'ccxt':
            message = f'Bad source: {source}. \nCCXT module not found. If you want to use CCXT sources, install the CCXT library.'
        else:
            message = f'Bad source: {source}'

        super().__init__(message)


class LTIExceptionBadParameterValue(LTIException):
    def __init__(self, reason):
        super().__init__(f'Bad parameter value: {reason}')


class LTIExceptionTooLittleData(LTIException):
    def __init__(self, reason):
        self.reason = reason
        # Keep the raw reason in e.args and e.reason; __str__ adds the prefix.
        super().__init__(reason)

    def __str__(self):
        return f'Too little data: {self.reason}'
