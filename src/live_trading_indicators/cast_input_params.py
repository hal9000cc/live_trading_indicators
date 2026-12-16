import numpy as np
import datetime as dt
from . import exceptions
from . import timeframe
from .constants import TIME_TYPE, TIME_TYPE_UNIT, ONE_DAY, ONE_MILLISECOND


def cast_time(time_parameter, end_of_unit=False):

    if time_parameter is None:
        return None

    if type(time_parameter) == int:
        time = np.datetime64(
            dt.datetime(time_parameter // 10000, time_parameter % 10000 // 100, time_parameter % 100), TIME_TYPE_UNIT)
        if end_of_unit:
            time += ONE_DAY - ONE_MILLISECOND

    elif type(time_parameter) == np.datetime64:
        if end_of_unit:
            unit, step = np.datetime_data(time_parameter.dtype)
            if unit == 'generic':
                time = time_parameter.astype(TIME_TYPE)
            else:
                tick = np.timedelta64(1, f'{step}{unit}')
                time = (time_parameter + tick).astype(TIME_TYPE) - ONE_MILLISECOND
        else:
            time = time_parameter.astype(TIME_TYPE)

    elif type(time_parameter) == dt.date:
        if end_of_unit:
            time = np.datetime64(time_parameter, TIME_TYPE_UNIT) + ONE_DAY - ONE_MILLISECOND
        else:
            time = np.datetime64(time_parameter, TIME_TYPE_UNIT)

    elif type(time_parameter) == dt.datetime:
        time = np.datetime64(time_parameter, TIME_TYPE_UNIT)

    elif type(time_parameter) == str:
        if not time_parameter or time_parameter.lower() == 'nat':
            time = np.datetime64('NaT', TIME_TYPE_UNIT)
        else:
            time = cast_time(np.datetime64(time_parameter), end_of_unit)

    else:
        raise exceptions.LTIExceptionBadTimeParameter(time_parameter)

    if time < np.datetime64('1900-01-01') or time >= np.datetime64('2100-01-01'):
        raise exceptions.LTIExceptionBadTimeParameter(f'{time_parameter} -> {time}')

    return time


