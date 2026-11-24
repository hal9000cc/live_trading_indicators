"""TASK-053 mandatory catalog smoke: every public indicator name on a Range series.

Parametrization is dynamic over lti.indicators_list() of the tested revision; no
name is subtracted, skipped, or xfailed, and expectations are not derived from
the implementation. Exactly two names have an agreed negative outcome
(VolumeClusters, OHLCVM) with an exact public exception class and message;
everything else must really compute through the series instance.
"""

import numpy as np
import pytest

import live_trading_indicators as lti

DAY = '2022-07-01'
M = np.timedelta64(1, 'm')
SYMBOL = 'btcusdt'
RANGE_SIZE = 1.0

INDICATOR_NAMES = lti.indicators_list()
UNSUPPORTED_ON_RANGE_BARS = {'VolumeClusters', 'OHLCVM'}

# Valid explicit parameters per name, mirroring the accepted offline core suite
# (defaults are valid for the remaining catalog names there).
PARAMS = {
    'BBW': {'highest_expansion_length': 3, 'lowest_contraction_length': 2},
    'CCI': {'period': 14}, 'EMA': {'period': 14}, 'MA': {'period': 21},
    'SMA': {'period': 14},
    'MACD': {'period_short': 12, 'period_long': 26, 'period_signal': 9},
    'RSI': {'period': 14}, 'TEMA': {'period': 21}, 'TRIX': {'period': 13},
    'VWMA': {'period': 14},
}

INT8_CATEGORY_FIELDS = {('ParabolicSAR', 'signal'), ('ZigZag', 'pivot_types')}


def candle_rows():
    """Deterministic multi-day swings: thousands of range bars, duplicate stamps.

    Price keeps oscillating in both directions; each candle completes several
    range bars, so warmup periods up to 52 rows and daily pivots are covered.
    """
    rows = []
    for day in range(4):
        first_ms = np.datetime64(f'2022-07-0{1 + day}', 'ms') + np.timedelta64(1, 'h')
        for i in range(110):
            base = 100.0 + (i % 5) * 0.25
            if i % 2 == 0:
                prices = (base, base + 2.6, base - 1.7, base - 1.5, 4.0)
            else:
                prices = (base, base + 1.7, base - 2.6, base - 1.5, 4.0)
            rows.append((first_ms + i * M, *prices))
    return rows


def make_series(pools, local_source):
    minutes = candle_rows()
    daily = []
    for start in range(0, len(minutes), 110):
        group = minutes[start:start + 110]
        daily.append((group[0][0].astype('datetime64[D]').astype('datetime64[ms]'),
                      group[0][1], max(row[2] for row in group), min(row[3] for row in group),
                      group[-1][4], sum(row[5] for row in group)))
    source = local_source([{(SYMBOL, '1m'): minutes, (SYMBOL, '1d'): daily}])
    pool = pools('2022-07-01', '2022-07-05')
    return source, pool.range_bars(SYMBOL, range_size=RANGE_SIZE)


def test_catalog_is_not_empty():
    names = lti.indicators_list()
    assert isinstance(names, list) and len(names) > 0
    assert {'OHLCV', 'SMA', 'ZigZag', 'VolumeClusters', 'OHLCVM'} <= set(names)


@pytest.mark.parametrize('name', INDICATOR_NAMES)
def test_indicator_on_range_bars_series(name, clock, local_source, pools):
    source, series = make_series(pools, local_source)
    if name in UNSUPPORTED_ON_RANGE_BARS:
        from live_trading_indicators.exceptions import (LTIException,
                                                        LTIExceptionIndicatorNotSupported)
        assert issubclass(LTIExceptionIndicatorNotSupported, LTIException)
        requests_before = len(source.requests)
        with pytest.raises(LTIExceptionIndicatorNotSupported) as excinfo:
            getattr(series, name)()
        assert str(excinfo.value) == f'{name} is not supported on Range Bars.'
        assert len(source.requests) == requests_before, (
            f'{name} requested candles before the agreed rejection')
        return

    bars = series.OHLCV()
    assert len(bars) > 60, 'range series must be long enough for warmup'
    out = getattr(series, name)(**PARAMS.get(name, {}))
    assert out is not None
    n = len(out)
    assert n == len(bars), f'{name}: row count must follow the range bar rows'
    assert n > 0
    np.testing.assert_array_equal(np.asarray(out.time), np.asarray(bars.time))
    assert out.time.dtype == np.dtype('datetime64[ms]')
    fields = set(out.data_keys()) - {'time', 'available_at'}
    assert fields, f'{name}: no output fields'
    for field in fields:
        values = out.data[field]
        assert values.shape == (n,), f'{name}.{field}: wrong dimensionality'
        if (name, field) in INT8_CATEGORY_FIELDS:
            assert values.dtype == np.dtype('int8')
            assert set(np.unique(values)) <= {-1, 0, 1}
            continue
        assert values.dtype == np.dtype('float64'), f'{name}.{field}: {values.dtype}'
        assert not np.isinf(values).any(), f'{name}.{field}: inf present'
        assert np.isfinite(values).any(), f'{name}.{field}: no finite value after warmup'
    if name == 'OHLCV':
        assert set(out.data_keys()) >= {'time', 'open', 'high', 'low', 'close', 'volume',
                                        'available_at'}
        assert out.available_at.dtype == np.dtype('datetime64[ms]')
        assert len(out.available_at) == n
        widths = np.asarray(out.high, dtype='float64') - np.asarray(out.low, dtype='float64')
        assert np.allclose(widths, RANGE_SIZE, rtol=0, atol=1e-6)
