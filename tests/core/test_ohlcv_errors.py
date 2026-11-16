import numpy as np
import pytest
import live_trading_indicators as lti
from .inputs import FIELDS, frame, bar_dict, assert_quotes

DAY = np.datetime64('2022-07-01', 'D')


def day_data(data=None):
    return lti.OHLCV_day(bar_dict(frame() if data is None else data, lti.Timeframe.t1h))


def test_bar_data_fix_ok():
    data = frame()
    out = day_data(data)
    out.fix_errors(DAY)
    assert_quotes(out, data)
    out.check_day_data('fixture', lti.Timeframe.t1h, DAY)


@pytest.mark.parametrize('index', [0, -1, 3])
@pytest.mark.parametrize('seconds', [-1, 1])
def test_bar_data_fix_bad(index, seconds):
    out = day_data()
    out.time[index] += np.timedelta64(seconds, 's')
    out.fix_errors(DAY)
    assert out.is_empty()
    np.testing.assert_array_equal(out.time, frame().time.to_numpy(dtype='datetime64[ms]'))
    for field in ('open', 'high', 'low', 'close'):
        assert np.isnan(out.data[field]).all()
    np.testing.assert_array_equal(out.volume, np.zeros(24))


@pytest.mark.parametrize('skips', [[0, 2, 3], [1, 2], [3], [0, 5, 6], [5, 6], [-1], [0, -1]])
def test_bar_data_fix_skips(skips):
    data = frame()
    keep = np.ones(24, dtype=bool)
    keep[skips] = False
    out = day_data(data.iloc[keep])
    out.fix_errors(DAY)
    expected = data.copy()
    for field in FIELDS:
        expected.loc[~keep, field] = 0 if field == 'volume' else np.nan
    assert not out.is_empty()
    assert_quotes(out, expected)
    out.restore_bar_data()
    # A missing leading bar stays NaN; subsequent holes use last known close.
    last_close = np.nan
    for i in range(24):
        if keep[i]:
            last_close = data.close.iloc[i]
        else:
            for field in ('open', 'high', 'low', 'close'):
                expected.loc[i, field] = last_close
    assert_quotes(out, expected)
    if 0 in skips:
        assert not np.isnan(out.close[1:]).any()
    else:
        assert out.is_entire()


def test_repeated_time_is_collapsed():
    data = frame()
    # Repeating an identical quotation must not shift later bars or their values.
    duplicate = data.iloc[[0, 1, 1, *range(2, 24)]]
    out = day_data(duplicate)
    out.fix_errors(DAY)
    assert_quotes(out, data)


def test_unsorted_time_clears_day():
    out = day_data(frame().iloc[[1, 0, *range(2, 24)]])
    out.fix_errors(DAY)
    assert out.is_empty()
    np.testing.assert_array_equal(out.volume, np.zeros(24))


@pytest.mark.parametrize('field,value', [('open', 0), ('close', 0), ('high', 1), ('low', 1000), ('volume', -1)])
def test_invalid_quotation_is_marked_then_restored(field, value):
    data = frame()
    out = day_data(data)
    out.data[field][2] = value
    out.fix_errors(DAY)
    for price in ('open', 'high', 'low', 'close'):
        assert np.isnan(out.data[price][2])
    assert out.volume[2] == 0
    out.restore_bar_data()
    for price in ('open', 'high', 'low', 'close'):
        expected = data[price].to_numpy(copy=True)
        expected[2] = data.close.iloc[1]
        np.testing.assert_array_equal(out.data[price], expected)
