"""Small deterministic OHLCV inputs; no LTI-derived expected values."""
import numpy as np
import pandas as pd

FIELDS = ('open', 'high', 'low', 'close', 'volume')
TIMEFRAMES = ('1m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d')
INDICATOR_PARAMS = {
    'BBW': {'highest_expansion_length': 3, 'lowest_contraction_length': 2},
    'CCI': {'period': 14}, 'EMA': {'period': 14}, 'MA': {'period': 21},
    'SMA': {'period': 14},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
    'RSI': {'period': 14}, 'TEMA': {'period': 21}, 'TRIX': {'period': 13},
    'VWMA': {'period': 14},
    # TASK-052 FibonacciRetracement entry for the shared catalog sweeps: the smallest legal
    # domain values (deviation 0.0 is an allowed finite nonnegative ATR multiplier;
    # pivot_legs 2 is the TASK-051 minimum) keep every one of the 11 level rows defined on
    # this short deterministic frame even when a pool computes on its own trimmed warmup.
    'FibonacciRetracement': {'deviation': 0.0, 'pivot_legs': 2},
}


def frame(rows=24, step_minutes=60):
    i = np.arange(rows)
    opening = 100.0 + i % 16
    closing = opening + np.where(i % 2, 0.5, -0.5)
    return pd.DataFrame({
        'time': np.datetime64('2022-07-01T00:00', 'ms') + i * np.timedelta64(step_minutes, 'm'),
        'open': opening, 'high': np.maximum(opening, closing) + 2,
        'low': np.minimum(opening, closing) - 2, 'close': closing,
        'volume': 10.0 + i % 7,
    })


def bar_dict(dataframe, timeframe):
    # Only adapts known input to the public OHLCV_data constructor.
    return {
        'source': 'local', 'symbol': 'fixture', 'timeframe': timeframe,
        'time': dataframe.time.to_numpy(dtype='datetime64[ms]', copy=True),
        **{field: dataframe[field].to_numpy(dtype=np.float64, copy=True) for field in FIELDS},
    }


def assert_quotes(out, dataframe):
    np.testing.assert_array_equal(out.time, dataframe.time.to_numpy(dtype='datetime64[ms]'))
    assert out.time.dtype == np.dtype('datetime64[ms]')
    assert set(out.data_keys()) == {'time', *FIELDS}
    for field in FIELDS:
        actual = out.data[field]
        assert actual.dtype == np.dtype('float64')
        np.testing.assert_array_equal(actual, dataframe[field].to_numpy(dtype=np.float64))
