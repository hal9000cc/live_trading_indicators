import datetime as dt
import importlib
import numpy as np
import weakref
import logging
from .exceptions import *
from .constants import *
from .drawing_metadata import OHLCV_DRAWING, UNDECLARED_DRAWING

extra_modules = dict()


def extra_module(module_name):
    global extra_modules

    module = extra_modules.get(module_name)
    if module is None:
        module = importlib.import_module(module_name, package=__package__)
        extra_modules[module_name] = module

    return module


class _SeriesNames:
    """Keep the new method from shadowing an existing custom result field."""

    def __init__(self, method):
        self._method = method

    def __get__(self, result, result_type=None):
        if result is not None and 'series_names' in result.data:
            return result.data['series_names']
        return self._method.__get__(result, result_type)


class TimeframeData:

    _drawing = UNDECLARED_DRAWING
    _allow_empty = False

    def __init__(self, data_dict):

        self.data = data_dict
        self.__read_only = False

        assert 'time' in data_dict.keys()

        time_len = len(data_dict['time'])
        if time_len == 0 and not (self.is_live or self._allow_empty):
            raise LTIExceptionEmptyBarData()

        for key, value in data_dict.items():
            if key in ('open', 'high', 'low', 'close', 'volume'):
                assert len(value) == time_len

        self.first_bar_time = self.data['time'][0] if time_len else None
        self.end_bar_time = self.data['time'][-1] if time_len else None

    @staticmethod
    def get_copied_keys():
        return set()

    def __len__(self):
        return len(self.data['time'])

    def __getitem__(self, item):

        if type(item) != slice:
            raise NotImplementedError()

        if item == slice(None, None, None):
            return self

        if type(item.start) == np.datetime64 and type(item.stop) == np.datetime64 and item.step is None:
            return self.slice_by_datetime64(item.start, item.stop)

        if type(item.start) == np.datetime64 and item.stop is None and item.step is None:
            return self.slice_by_datetime64(item.start, item.stop)

        if type(item.start) == int and type(item.stop) == int and item.step is None:
            return self.slice_by_int(item.start, item.stop)

        if type(item.start) == int and item.stop is None and item.step is None:
            return self.slice_by_int(item.start, item.stop)

        if item.start is None and type(item.stop) == int and item.step is None:
            return self.slice_by_int(0, item.stop)

        if item.start is None and type(item.stop) == np.datetime64 and item.step is None:
            return self.slice_by_datetime64(None, item.stop)

        if type(item.start) == dt.datetime and type(item.stop) == dt.datetime and item.step is None:
            return self.slice_by_datetime(item.start, item.stop)

        if type(item.start) == dt.datetime and item.stop is None and item.step is None:
            return self.slice_by_datetime(item.start, item.stop)

        raise NotImplementedError()

    def __getattr__(self, item):
        return self.data[item]

    def drawing_metadata(self) -> dict:
        """Describe the numeric outputs already present on this result."""
        return self._drawing.project(self.data)

    @property
    def allowed_nan(self):
        return self.data.get('allowed_nan', False)

    @property
    def is_live(self):
        return self.data.get('is_live', False)

    def __deepcopy__(self, memodict={}):
        return self.copy()

    def __add__(self, other):

        new_data = {}
        for key, value in self.data.items():
            if type(value) == np.ndarray:
                new_data[key] = np.hstack((value, other.data[key]))
            else:
                if key not in ('symbol', 'name', 'timeframe', 'source'):
                    continue
                if value != other.data[key]:
                    raise ValueError(f'Data types do not match ({value} != {other.data[key]})')

                new_data[key] = value

        new_data['is_live'] = other.is_live

        return self._with_data(new_data)

    def str_period(self):
        if not len(self):
            return 'empty period'
        str_live = ', real time' if self.data.get('is_live') else ''
        return f'date: {self.time[0].astype("datetime64[m]")} - {self.time[-1].astype("datetime64[m]")} ' \
               f'(length: {len(self.time)}{str_live}) '

    def str_values(self):
        return f'Values: {", ".join(self.data_keys())}'

    def check_series(self, allowed_nan=False):

        n_bars = len(self.time)

        for key, value in self.data.items():
            if type(value) == np.ndarray:
                if len(value) != n_bars:
                    raise LTIException('Bad data length')
                if not allowed_nan and np.isnan(value).any():
                    raise LTIException('Bad data value (nan)')
                if np.isinf(value).any():
                    raise LTIException('Bad data value (inf)')

    def copy(self):

        new_data = {}
        for key, value in self.data.items():
            if type(value) == np.ndarray:
                new_data[key] = value.copy()
            else:
                new_data[key] = value

        return self._with_data(new_data)

    def _with_data(self, data):
        result = self.__class__(data)
        result._drawing = self._drawing
        return result

    def index_from_time(self, time):
        if time is None: return None
        return self.index_from_time64(np.datetime64(time, TIME_TYPE_UNIT).astype(TIME_TYPE))

    def index_from_time64(self, time):
        assert type(time) == np.datetime64 and time.dtype.name == TIME_TYPE
        if time is None: return None
        if self._allow_empty and not len(self):
            return 0
        if self.is_live or self.timeframe.is_calendar:
            return int(np.searchsorted(self.time, self.timeframe.begin_of_tf(time), side='left'))
        return int((time - self.first_bar_time).astype(np.int64) // self.timeframe.value)

    def slice_by_datetime(self, time_start, time_stop):

        i_start = self.index_from_time(time_start)
        i_stop = self.index_from_time(time_stop)

        if i_start == 0 and i_stop == len(self):
            return self

        if i_start > i_stop: raise ValueError
        if i_start < 0 or i_stop < 0: raise ValueError

        return self.slice_by_int(i_start, i_stop)

    def slice_by_datetime64(self, time_start, time_stop):

        i_start = 0 if time_start is None else self.index_from_time64(time_start)
        i_stop = self.index_from_time64(time_stop) if time_stop is not None else len(self) + 1

        if i_start == 0 and i_stop == len(self):
            return self

        if i_start > i_stop and not self.is_live:
            raise ValueError
        if i_start < 0 or i_stop < 0:
            raise ValueError

        return self.slice_by_int(i_start, i_stop)

    def slice_by_int(self, i_start, i_stop):

        slice_copied_keys = self.get_copied_keys()
        new_data = {}
        for key, value in self.data.items():
            if type(value) == np.ndarray:
                new_data[key] = value[i_start : i_stop]
            elif key in slice_copied_keys:
                new_data[key] = value

        new_indicator_data = self._with_data(new_data)
        if self.read_only:
            new_indicator_data.read_only = True

        return new_indicator_data

    def __eq__(self, other):

        if len(self) != len(other):
            raise ValueError(f'The length of data does not match: {len(self)} != {len(other)}')

        verifiable_keys_not_series = {'timeframe'}
        for key, value in self.data.items():
            if type(value) == np.ndarray:
                other_value = other.data.get(key)
                if type(other_value) != np.ndarray:
                    return False
                is_nan = np.isnan(value)
                if (np.isnan(other_value) != is_nan).any():
                    return False
                if (other_value[~is_nan] != value[~is_nan]).any():
                    return False
            else:
                if key in verifiable_keys_not_series and other.data.get(key) != value:
                    return False

        return True

    def __read_only_set(self, flag_value):

        if self.__read_only == flag_value: return

        for key, data_value in self.data.items():
            if type(data_value) == np.ndarray:
                data_value.setflags(write=not flag_value)

        self.__read_only = flag_value

    def __read_only_get(self):
        return self.__read_only

    read_only = property(__read_only_get, __read_only_set)

    def data_keys(self):
        return [key for key, value in self.data.items() if type(value) == np.ndarray]

    @_SeriesNames
    def series_names(self):
        """Names of the numeric arrays this result carries, in data order.

        The time axis is not a series. Undeclared fields of a custom indicator are listed like every
        other numeric field, and a slice or a copy describes its own result. An existing field named
        series_names retains attribute access; call type(result).series_names(result) in that case.
        """
        time_len = len(self.data['time'])
        return [name for name, values in self.data.items()
                if name != 'time' and isinstance(values, np.ndarray) and values.ndim in (1, 2)
                and len(values) == time_len and values.dtype.kind in 'iufc']

    def pandas(self):

        pandas = extra_module('pandas')

        pandas_series_names = set(self.data_keys())
        return pandas.DataFrame({key: value for key, value in self.data.items() if key in pandas_series_names})


class OHLCV_data(TimeframeData):

    _drawing = OHLCV_DRAWING

    def __init__(self, data_dict):
        super().__init__(data_dict)
        assert not {'timeframe', 'symbol', 'source'} - set(data_dict.keys())

    @staticmethod
    def get_copied_keys():
        return {'symbol', 'timeframe', 'source', 'is_live'}

    def __str__(self):

        info = [f'(OHLCV data) source: {self.source}, symbol: {self.symbol}, timeframe: {self.timeframe}', self.str_period()]

        if self.data.get('empty_bars_count') is not None:
            info.append(
                f'empty bars: count {self.empty_bars_count} ({self.empty_bars_fraction*100:.2f} %), max consecutive {self.empty_bars_consecutive}')

        info.append(self.str_values())

        return '\n'.join(info)

    def __repr__(self):
        return self.__str__()

    def fix_time(self, time_need):

        ix_time = np.searchsorted(time_need, self.time)
        if (ix_time >= len(time_need)).any() or (time_need[ix_time] != self.time).any():
            return False
        if (ix_time[1:] < ix_time[:-1]).any():
            return False

        logging.warning(f'fixing time for {self.symbol}, timeframe {self.timeframe!s}, date {self.time[0].astype("datetime64[D]")}')
        n_bars = len(time_need)
        tf_time = time_need
        tf_open = np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE)
        tf_high = np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE)
        tf_low = np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE)
        tf_close = np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE)
        tf_volume = np.full(n_bars, 0, dtype=PRICE_TYPE)

        tf_open[ix_time] = self.open
        tf_high[ix_time] = self.high
        tf_low[ix_time] = self.low
        tf_close[ix_time] = self.close
        tf_volume[ix_time] = self.volume

        self.data.update({
            'time': tf_time,
            'open': tf_open,
            'high': tf_high,
            'low': tf_low,
            'close': tf_close,
            'volume': tf_volume
        })

        return True

    def is_entire(self):
        return not np.isnan(self.close).any()

    def is_empty(self):
        return np.isnan(self.close).all()

    def suppliment(self, bar_data2):

        ix_for_restore = self.close == 0
        self.open[ix_for_restore] = bar_data2.open[ix_for_restore]
        self.high[ix_for_restore] = bar_data2.high[ix_for_restore]
        self.low[ix_for_restore] = bar_data2.low[ix_for_restore]
        self.close[ix_for_restore] = bar_data2.close[ix_for_restore]
        self.volume[ix_for_restore] = bar_data2.volume[ix_for_restore]

    def get_skips(self):

        n_bars = len(self.time)
        if n_bars == 0:
            raise LTIExceptionEmptyBarData()

        bx_empty_bars = np.isnan(self.close)
        n_empty_bars = bx_empty_bars.sum()

        empty_bars_fraction = n_empty_bars / n_bars

        ix_change = np.flatnonzero(np.diff(bx_empty_bars) != 0) + 1
        intervals = np.hstack((ix_change, n_bars)) - np.hstack((0, ix_change))

        empty_bars_cons_length = intervals[0 if bx_empty_bars[0] else 1 :: 2]
        empty_bars_consecutive = empty_bars_cons_length.max() if len(empty_bars_cons_length) > 0 else 0

        return n_empty_bars, empty_bars_fraction, empty_bars_consecutive

    def restore_bar_data(self):

        n_bars = len(self.time)

        bx_empty_bars = np.isnan(self.close)
        n_empty_bars = bx_empty_bars.sum()

        if n_empty_bars == 0:
            return

        if n_empty_bars == n_bars:
            raise LTIExceptionQuotationDataNotFound(self.symbol, self.first_bar_time)

        if n_bars < 2:
            raise LTIExceptionQuotationDataNotFound(self.symbol, self.first_bar_time)

        ix_change = np.hstack((
            np.zeros(1, dtype=int),
            np.flatnonzero(np.diff(bx_empty_bars)) + 1,
            np.array(n_bars)
        ))

        for i, point in enumerate(ix_change[:-1]):

            if not np.isnan(self.close[point]):
                continue

            if point == 0:
                #price = self.open[ix_change[i + 1]]
                price = np.nan
            else:
                price = self.close[point - 1]

            point_end = ix_change[i + 1]
            self.open[point: point_end] = price
            self.high[point: point_end] = price
            self.low[point: point_end] = price
            self.close[point: point_end] = price

    def plot(self):
        return extra_module('.plotting').indicator_data_plot(self)

    def show(self):
        fig = self.plot()
        fig.show()


class OHLCV_day(OHLCV_data):

    def __init__(self, data_dict):
        super().__init__(data_dict)

        if 'is_incomplete_day' not in self.data.keys():
            self.data['is_incomplete_day'] = False

    def check_day_data(self, symbol, timeframe, day_date, *, grid_start=None):

        self.check_series(True)

        error = None
        first_time = self.time[0]
        n_bars = self.expected_bars_count(day_date, grid_start=grid_start)
        if grid_start is None:
            grid_start = np.datetime64(day_date, TIME_TYPE_UNIT)

        if len(self.time) != n_bars:
            error = 'bad data length'

        if first_time != grid_start:
            error = 'bad first bar time'

        if (first_time + np.arange(n_bars) * timeframe.value != self.time).any():
            error = 'bad bars time'

        if (self.high < self.low).any():
            error = 'bad high/low values'

        if (self.open > self.high).any() or (self.open < self.low).any():
            error = 'bad open values'

        if (self.close > self.high).any() or (self.close < self.low).any():
            error = 'bad close values'

        if (self.volume < 0).any():
            error = 'bad volume values'

        nonzero_volume = self.volume > 0

        if (nonzero_volume & (self.open <= 0)).any():
            error = 'bad open values'

        if (nonzero_volume & (self.close <= 0)).any():
            error = 'bad close values'

        if error:
            raise LTIException(f'Timeframe data error: {error}')

    def expected_bars_count(self, date=None, time_end=None, *, grid_start=None):

        if self.is_incomplete_day:
            if time_end is None:
                time_end = self.time[-1]
            if date is None:
                date = time_end.astype('datetime64[D]')
        else:
            if grid_start is None:
                return TIME_UNITS_IN_ONE_DAY // self.timeframe.value
            time_end = (date + np.timedelta64(1, 'D')).astype(TIME_TYPE) - np.timedelta64(1, TIME_TYPE_UNIT)
        start = date.astype(TIME_TYPE) if grid_start is None else grid_start
        return (time_end - start).astype(np.int64) // self.timeframe.value + 1

    def fix_errors(self, date, time_end=None, *, grid_start=None):

        assert type(date) == np.datetime64 and date.dtype.name == 'datetime64[D]'

        if len(self.time) == 0:
            self.clear_day(date, time_end, grid_start=grid_start)
            return

        first_bar_time = date.astype(TIME_TYPE) if grid_start is None else grid_start
        n_bars = self.expected_bars_count(date, time_end, grid_start=grid_start)
        time_need = first_bar_time + np.arange(n_bars) * self.timeframe.value

        if (len(self.time) != len(time_need) or (self.time != time_need).any()) and not self.fix_time(time_need):
            self.clear_day(date, time_end, grid_start=grid_start)
            return

        bx_bad_bars = \
            (self.open <= 0) | \
            (self.close <= 0) | \
            (self.high < self.open) | \
            (self.high < self.close) | \
            (self.low > self.open) | \
            (self.low > self.close) | \
            (self.volume < 0)

        if bx_bad_bars.sum():
            self.data['volume'][bx_bad_bars] = 0
            for value_name in ('open', 'high', 'low', 'close'):
                self.data[value_name][bx_bad_bars] = UNKNOWN_PRICE

        self.first_bar_time = self.data['time'][0]
        self.end_bar_time = self.data['time'][-1]

    @staticmethod
    def empty_day(symbol, timeframe, source, date, is_incomplete_day, time_end=None, *, grid_start=None):
        assert type(date) == np.datetime64 and date.dtype.name == 'datetime64[D]'
        first_bar_time = date.astype(TIME_TYPE) if grid_start is None else grid_start
        if time_end is None:
            time_end = (date + np.timedelta64(1, 'D')).astype(TIME_TYPE) - np.timedelta64(1, TIME_TYPE_UNIT)
        n_bars = (time_end - first_bar_time).astype(np.int64) // timeframe.value + 1

        return OHLCV_day({
            'symbol': symbol,
            'timeframe': timeframe,
            'source': source,
            'is_incomplete_day': is_incomplete_day,
            'time': first_bar_time + np.arange(n_bars) * timeframe.value,
            'open': np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE),
            'high': np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE),
            'low': np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE),
            'close': np.full(n_bars, UNKNOWN_PRICE, dtype=PRICE_TYPE),
            'volume': np.full(n_bars, 0, dtype=VOLUME_TYPE)
        })

    def clear_day(self, date, time_end=None, *, grid_start=None):
        empty = self.empty_day(self.symbol, self.timeframe, self.source, date, self.is_incomplete_day, time_end,
                               grid_start=grid_start)
        self.data.update(empty.data)
        self.first_bar_time = empty.first_bar_time
        self.end_bar_time = empty.end_bar_time

    def closed_prefix(self, now):
        stop = int(np.searchsorted(self.time, self.timeframe.begin_of_tf(now)))
        if stop:
            prefix = self[:stop]
            prefix.data['is_incomplete_day'] = True
            return prefix

    def merge_live_day(self, previous):
        start = np.searchsorted(previous.time, self.first_bar_time)
        overlap = min(len(previous) - start, len(self))
        tail = slice(start, start + overlap)
        assert np.array_equal(previous.time[tail], self.time[:overlap])
        # A retry may fill a gap without re-serving the quotes on either side.
        missing = start + np.flatnonzero(np.isnan(self.close[:overlap]))
        data = {**self.data}
        for field in ('time', 'open', 'high', 'low', 'close', 'volume'):
            values = np.concatenate((previous.data[field][:start], self.data[field]))
            values[missing] = previous.data[field][missing]
            data[field] = values
        return OHLCV_day(data)


class IndicatorData(TimeframeData):

    def __init__(self, data_dict, *, drawing=None, _allow_empty=None):
        if drawing is not None:
            self._drawing = drawing

        data_dict_keys = set(data_dict.keys())
        assert not {'timeframe', 'name', 'indicators'} - data_dict_keys

        indicators = data_dict['indicators']
        if _allow_empty is None:
            owner = indicators() if isinstance(indicators, weakref.ReferenceType) else indicators
            _allow_empty = getattr(type(owner), '_allow_empty_indicator_data', False)
        self._allow_empty = _allow_empty

        if not isinstance(indicators, weakref.ReferenceType):
            data_dict['indicators'] = weakref.ref(indicators)
            if 'source' not in data_dict_keys:
                data_dict['source'] = indicators.datasource_id
        else:
            assert 'source' in data_dict_keys

        super().__init__(data_dict)

        self.check_series(self.allowed_nan)

    def _with_data(self, data):
        return self.__class__(data, drawing=self._drawing, _allow_empty=self._allow_empty)

    @staticmethod
    def get_copied_keys():
        return {'symbol', 'timeframe', 'name', 'allowed_nan', 'source', 'indicators', 'parameters', 'output_series'}

    def __str__(self):

        symbol = self.data.get('symbol')
        symbol_info = f'symbol: {symbol}'
        nan_info = 'allowed nan' if self.allowed_nan else 'not allowed nan'

        info = [f'(IndicatorData) source: {self.source}, name: {self.name}, {symbol_info}, '
                f'timeframe: {self.timeframe!s}, {nan_info}',
                self.str_period(),
                self.str_values()]

        return '\n'.join(info)

    def __repr__(self):
        return self.__str__()

    def source_ohlcv(self):

        indicators = self.indicators()
        if indicators is None:
            raise LTIException('Can\'t get the prices. The Indicators object has been destroyed.')

        return indicators.OHLCV.data(self.symbol, self.timeframe, self.first_bar_time, self.end_bar_time)

    def plot(self):
        return extra_module('.plotting').indicator_data_plot(self)

    def show(self):
        fig = self.plot()
        fig.show()

