import numpy as np

from live_trading_indicators.constants import TIME_TYPE, TIME_TYPE_UNIT


def assert_bounds(result, status, first=None, last=None):
    assert result.status == status, result
    for actual, label in ((result.first_available_time, first),
                          (result.last_available_time, last)):
        if label is None:
            assert actual is None
        else:
            assert isinstance(actual, np.datetime64)
            assert actual.dtype == np.dtype(TIME_TYPE)
            assert actual == np.datetime64(label, TIME_TYPE_UNIT)
