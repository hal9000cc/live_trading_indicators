import numpy as np
import pandas as pd
import pytest
import live_trading_indicators as lti
from .inputs import frame, assert_quotes

# Every original ohlcv_set group: three instrument/market labels, minute/hour,
# single first day, single second day, concatenation. No exchange comparison.
DATASETS = [
    (symbol, minutes, part)
    for symbol, minutes in [('cm/btcusd_perp', 1), ('um/btcusdt', 1), ('ethusdt', 1), ('um/btcusdt', 60), ('btcusdt', 60)]
    for part in ('first', 'second', 'concat')
]


@pytest.mark.parametrize('symbol,minutes,part', DATASETS)
@pytest.mark.parametrize('time_format', ['datetime', 'milliseconds'])
def test_offline_source(symbol, minutes, part, time_format):
    rows = 192 if minutes == 1 else 24
    data = frame(rows * 2 if part == 'concat' else rows, minutes)
    if part == 'second':
        data['time'] += np.timedelta64(1, 'D')
    original = data.copy(deep=True)
    if time_format == 'milliseconds':
        data['time'] = data.time.to_numpy(dtype='datetime64[ms]').astype(np.int64)
    supplied = data.copy(deep=True)
    indicators = lti.Indicators(data, symbol=symbol)
    out = indicators.OHLCV()
    assert_quotes(out, original)
    assert out.symbol == symbol
    assert out.source == 'pandas'
    assert out.timeframe == lti.Timeframe.cast(minutes * 60000)
    trim = 60 // minutes
    begin, end = original.time.iloc[trim].to_datetime64(), original.time.iloc[-trim - 1].to_datetime64()
    sliced = indicators.OHLCV(begin.astype('datetime64[ms]'), end.astype('datetime64[ms]'))
    assert_quotes(sliced, original.iloc[trim:-trim])
    exported = out.pandas()
    assert list(exported.columns) == ['time', 'open', 'high', 'low', 'close', 'volume']
    assert pd.api.types.is_datetime64_any_dtype(exported.time)
    for field in exported:
        np.testing.assert_array_equal(exported[field], original[field])
    # A second Indicators object reads the unchanged input, without a user cache.
    assert_quotes(lti.Indicators(data, symbol=symbol).OHLCV(), original)
    pd.testing.assert_frame_equal(data, supplied)
    if len(sliced) > 60:
        macd = indicators.MACD(period_short=15, period_long=26, period_signal=9)
        result = macd[50:].pandas()
        assert len(result) > 0
        assert set(result.columns) == {'time', 'macd', 'signal', 'hist'}
        np.testing.assert_array_equal(result.time, original.time.iloc[50:])
        assert np.isfinite(result[['macd', 'signal', 'hist']]).all().all()
