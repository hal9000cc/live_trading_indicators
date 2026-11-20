import numpy as np
import pytest
import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars, LTIExceptionQuotationDataNotFound
from .inputs import bar_dict, frame


@pytest.mark.parametrize('timeframe,minutes', [('1h', 60), ('2h', 120), ('4h', 240), ('6h', 360), ('8h', 480), ('12h', 720), ('1d', 1440)])
def test_check_bar_data(timeframe, minutes):
    tf = lti.Timeframe.cast(timeframe)
    data = frame(40, minutes)

    def fresh():
        return lti.OHLCV_data(bar_dict(data, tf))

    def check(out, count, longest):
        assert out.get_skips() == (count, count / 40, longest)

    out = fresh()
    check(out, 0, 0)
    out.close[:6] = np.nan
    check(out, 6, 6)
    out.close[-6:] = np.nan
    check(out, 12, 6)
    out = fresh()
    out.close[-6:] = np.nan
    check(out, 6, 6)
    out.close[20:32] = np.nan
    check(out, 18, 12)
    out.close[:6] = np.nan
    check(out, 24, 12)
    out = fresh()
    out.close[30:33] = np.nan
    check(out, 3, 3)
    out.close[-6:-3] = np.nan
    check(out, 6, 3)
    out.close[-6:] = np.nan
    check(out, 9, 6)


@pytest.mark.parametrize('config', [{'max_empty_bars_fraction': 0.24}, {'max_empty_bars_consecutive': 1}])
def test_public_empty_bar_limits(config):
    data = frame(8)
    data.loc[2:3, 'close'] = np.nan
    with pytest.raises(LTIExceptionTooManyEmptyBars) as error:
        lti.Indicators(data, **config)
    assert error.value.fraction == 0.25
    assert error.value.consecutive == 2


def test_public_empty_bar_limit_boundary():
    data = frame(8)
    data.loc[2:3, 'close'] = np.nan
    indicators = lti.Indicators(data, max_empty_bars_fraction=0.25, max_empty_bars_consecutive=2,
                                restore_empty_bars=False)
    out = indicators.OHLCV()
    assert out.get_skips() == (2, 0.25, 2)
    np.testing.assert_array_equal(out.close, data.close.to_numpy())


def test_public_pandas_restore_missing_bars():
    # Required success path. Currently exposes pandas 3 read-only arrays in
    # production init_offline_source; do not xfail or patch restore_bar_data.
    data = frame(8)
    data.loc[2:3, 'close'] = np.nan
    expected_close = data.close.to_numpy(copy=True)
    expected_close[2:4] = data.close.iloc[1]
    indicators = lti.Indicators(data, max_empty_bars_fraction=0.25, max_empty_bars_consecutive=2)
    out = indicators.OHLCV()
    np.testing.assert_array_equal(out.close, expected_close)
    assert out.is_entire()


@pytest.mark.parametrize('missing_indices', [
    pytest.param((0,), id='first'),
    pytest.param((-1,), id='last'),
    pytest.param((0, -1), id='both'),
])
def test_public_missing_endpoint(missing_indices):
    symbol = 'fixture'
    data = frame(8)
    expected_date = data.time.iloc[missing_indices[0]]
    data.loc[data.index[list(missing_indices)], 'close'] = np.nan

    with pytest.raises(LTIExceptionQuotationDataNotFound) as error:
        lti.Indicators(data, symbol=symbol, endpoints_required=True)

    assert error.value.symbol == symbol
    assert error.value.date == expected_date

    assert type(error.value) is LTIExceptionQuotationDataNotFound
    expected_date_ms = np.datetime64(expected_date, 'ms')
    expected_message = f'Quotation data not found! Symbol {symbol}, date {expected_date_ms}.'
    assert error.value.args == (expected_message,)
    assert str(error.value) == expected_message
