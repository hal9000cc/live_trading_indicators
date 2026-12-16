import datetime as dt

import numpy as np
import pytest

from live_trading_indicators import Indicators
from live_trading_indicators.cast_input_params import cast_time
from live_trading_indicators.exceptions import LTIExceptionBadTimeParameter
from live_trading_indicators.timeframe import Timeframe


@pytest.mark.parametrize(('value', 'start', 'end'), [
    (20240229, '2024-02-29', '2024-02-29T23:59:59.999'),
    (dt.date(2024, 2, 29), '2024-02-29', '2024-02-29T23:59:59.999'),
    (dt.datetime(2024, 2, 29, 10, 0, 0, 123456), '2024-02-29T10:00:00.123', '2024-02-29T10:00:00.123'),
    ('2024', '2024-01-01', '2024-12-31T23:59:59.999'),
    ('2024-02', '2024-02-01', '2024-02-29T23:59:59.999'),
    ('2024-02-29T23:59:59', '2024-02-29T23:59:59', '2024-02-29T23:59:59.999'),
    ('2024-02-29T10:00:00.123456', '2024-02-29T10:00:00.123', '2024-02-29T10:00:00.122'),
    (np.datetime64('2024-02-29T10:00', '15m'), '2024-02-29T10:00', '2024-02-29T10:14:59.999'),
    (np.datetime64('2024-12', '3M'), '2024-10-01', '2024-12-31T23:59:59.999'),
    (np.datetime64('2025', '2Y'), '2024-01-01', '2025-12-31T23:59:59.999'),
    pytest.param(
        np.datetime64('1970-04-17T18:02:52.036', '1000000000ps'),
        '1970-04-17T18:02:52.036', '1970-04-17T18:02:52.036', id='picosecond-overflow-boundary',
    ),
    pytest.param(
        np.datetime64('2024-02-29T10:00', 'ms').astype('datetime64[1000000000ps]'),
        '2024-02-29T10:00', '2024-02-29T10:00', id='picosecond-leap-day',
    ),
])
def test_cast_time_preserves_input_step(value, start, end):
    for end_of_unit, expected in ((False, start), (True, end)):
        actual = cast_time(value, end_of_unit)
        assert type(actual) is np.datetime64
        assert actual.dtype == np.dtype('datetime64[ms]')
        assert actual == np.datetime64(expected, 'ms')


def test_indicators_time_end_preserves_picosecond_step():
    expected = np.datetime64('2024-02-29T10:00', 'ms')
    time_end = expected.astype('datetime64[1000000000ps]')
    indicators = Indicators('binance', '2024-02-29', time_end, print_log=False)
    assert indicators.time_end.dtype == expected.dtype
    assert indicators.time_end == expected


@pytest.mark.parametrize('module', ['live_trading_indicators.constants', 'live_trading_indicators'])
def test_internal_time_steps_are_excluded_from_star_import(module):
    namespace = {}
    exec(f'from {module} import *', namespace)
    assert not {'ONE_DAY', 'ONE_MILLISECOND'}.intersection(namespace)


@pytest.mark.parametrize('value', [np.datetime64('NaT', '15m'), 'NaT', 'nat', ''])
@pytest.mark.parametrize('end_of_unit', [False, True])
def test_cast_time_preserves_nat(value, end_of_unit):
    actual = cast_time(value, end_of_unit)
    assert actual.dtype == np.dtype('datetime64[ms]')
    assert np.isnat(actual)


def test_cast_time_validates_the_inclusive_end():
    value = np.datetime64('2099-12', '2Y')
    assert cast_time(value, True) == np.datetime64('2099-12-31T23:59:59.999', 'ms')
    with pytest.raises(LTIExceptionBadTimeParameter):
        cast_time(np.datetime64('2099-12', '3Y'), True)
    assert cast_time(None, True) is None


@pytest.mark.parametrize(('timeframe', 'inside', 'previous', 'begin', 'following'), [
    ('15m', '2024-02-29T23:59:59.999', '2024-02-29T23:30', '2024-02-29T23:45', '2024-03-01T00:00'),
    ('1w', '2024-01-01', '2023-12-25', '2024-01-01', '2024-01-08'),
    ('1M', '2024-02-29', '2024-01-01', '2024-02-01', '2024-03-01'),
    ('3M', '2024-03-31', '2023-10-01', '2024-01-01', '2024-04-01'),
    ('1Y', '2024-02-29', '2023-01-01', '2024-01-01', '2025-01-01'),
])
def test_timeframe_steps_keep_utc_anchors(timeframe, inside, previous, begin, following):
    step = Timeframe.cast(timeframe)
    for operation, expected in ((step.prev_bar_time, previous), (step.begin_of_tf, begin),
                                (step.next_bar_time, following)):
        actual = operation(np.datetime64(inside, 'ms'))
        assert actual.dtype == np.dtype('datetime64[ms]')
        assert actual == np.datetime64(expected, 'ms')
