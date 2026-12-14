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

# Public result fields pinned independently of the indicator modules. A new
# catalog name still runs and requires an explicit contract here.
EXPECTED_FIELDS = {
    'AC': {'ac'},
    'ADL': {'adl', 'adl_smooth'},
    'ADX': {'adx', 'p_di', 'm_di'},
    'ATR': {'tr', 'atr', 'atrp'},
    'Aroon': {'up', 'down', 'oscillator'},
    'Awesome': {'awesome'},
    'BBTrend': {'bbtrend'},
    'BBW': {'bbw', 'highest_expansion', 'lowest_contraction'},
    'BollingerBands': {'mid_line', 'up_line', 'down_line', 'z_score'},
    'CCI': {'cci'},
    'CHOP': {'chop'},
    'CMF': {'cmf'},
    'Chandelier': {'exit_short', 'exit_long'},
    'DonchianChannels': {'up_line', 'down_line', 'mid_line'},
    'EMA': {'ema'},
    'FibonacciRetracement': {
        'level_0', 'level_0_236', 'level_0_382', 'level_0_5', 'level_0_618', 'level_0_786',
        'level_1', 'level_1_618', 'level_2_618', 'level_3_618', 'level_4_236',
    },
    'HV': {'hv'},
    'Ichimoku': {'tenkan', 'kijun', 'senkou_a', 'senkou_b', 'chikou'},
    'Keltner': {'mid_line', 'up_line', 'down_line', 'width'},
    'MA': {'move_average'},
    'MACD': {'macd', 'signal', 'hist'},
    'MFI': {'mfi'},
    'MOM': {'mom'},
    'OBV': {'obv'},
    'OHLCV': {'open', 'high', 'low', 'close', 'volume'},
    'PPO': {'ppo', 'signal', 'hist'},
    'ParabolicSAR': {'sar', 'signal'},
    'PivotPoints': {'p', 'r1', 'r2', 'r3', 'r4', 'r5', 's1', 's2', 's3', 's4', 's5'},
    'ROC': {'roc', 'smooth_roc'},
    'RSI': {'rsi'},
    'SMA': {'sma'},
    'StdDev': {'stddev'},
    'StochRSI': {'value_k', 'value_d'},
    'Stochastic': {'oscillator', 'value_k', 'value_d'},
    'Supertrend': {'supertrend', 'supertrend_mid'},
    'TEMA': {'tema'},
    'TRIX': {'trix'},
    'UO': {'uo'},
    'VWAP': {'vwap'},
    'VWMA': {'vwma'},
    'VolumeOsc': {'osc'},
    'WMA': {'wma'},
    'WilliamsR': {'williams_r'},
    'ZigZag': {'pivots', 'pivot_types'},
}

# Valid explicit parameters per name. ADL enables its optional smoothed field.
PARAMS = {
    'ADL': {'ma_period': 14},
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
    assert len(names) == len(set(names))
    assert set(names) == EXPECTED_FIELDS.keys() | UNSUPPORTED_ON_RANGE_BARS
    assert not EXPECTED_FIELDS.keys() & UNSUPPORTED_ON_RANGE_BARS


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
    fields = EXPECTED_FIELDS[name]
    axes = {'time', 'available_at'} if name == 'OHLCV' else {'time'}
    assert set(out.data_keys()) == axes | fields, f'{name}: wrong output fields'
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
    if name == 'ADL':
        unsmoothed = series.ADL()
        assert set(unsmoothed.data_keys()) == {'time', 'adl'}
        assert unsmoothed.adl.dtype == np.dtype('float64')
        np.testing.assert_array_equal(unsmoothed.time, out.time)
        np.testing.assert_array_equal(unsmoothed.adl, out.adl)
    if name == 'OHLCV':
        assert out.available_at.dtype == np.dtype('datetime64[ms]')
        assert len(out.available_at) == n
        np.testing.assert_array_equal(out.available_at, bars.available_at)
        widths = np.asarray(out.high, dtype='float64') - np.asarray(out.low, dtype='float64')
        assert np.allclose(widths, RANGE_SIZE, rtol=0, atol=1e-6)


def zigzag_replay_series(local_source, pools, lti_environment, tag_first, tag_second):
    """Two independent pools over one local candle source; each builds its own range series."""
    minutes = candle_rows()
    daily = []
    for start in range(0, len(minutes), 110):
        group = minutes[start:start + 110]
        daily.append((group[0][0].astype('datetime64[D]').astype('datetime64[ms]'),
                      group[0][1], max(row[2] for row in group), min(row[3] for row in group),
                      group[-1][4], sum(row[5] for row in group)))
    local_source([{(SYMBOL, '1m'): minutes, (SYMBOL, '1d'): daily}])
    first_pool = pools('2022-07-01', '2022-07-05',
                       quotation_database=str(lti_environment.work / f'zigzag-replay-{tag_first}.sqlite'))
    second_pool = pools('2022-07-01', '2022-07-05',
                        quotation_database=str(lti_environment.work / f'zigzag-replay-{tag_second}.sqlite'))
    return first_pool.range_bars(SYMBOL, range_size=RANGE_SIZE), \
        second_pool.range_bars(SYMBOL, range_size=RANGE_SIZE)


@pytest.mark.parametrize('arguments', [
    {},
    {'type': 'close'},
    {'pivot_legs': 10},
    {'type': 'close', 'pivot_legs': 10},
])
def test_zigzag_settings_replay_on_an_independent_range_series(arguments, clock, local_source,
                                                               pools, lti_environment):
    # The established TASK-053 range scenario must also repeat from out.parameters: the dictionary
    # carries every catalog setting, and a second pool answers **out.parameters row for row.
    series_first, series_second = zigzag_replay_series(local_source, pools, lti_environment, 'a', 'b')

    first = series_first.ZigZag(**arguments)
    assert set(first.parameters) == set(lti.metadata('ZigZag')['parameters'])

    again = series_second.ZigZag(**dict(first.parameters))
    assert again is not first
    assert dict(again.parameters) == dict(first.parameters)
    assert again.series_names() == first.series_names()
    np.testing.assert_array_equal(np.asarray(again.time), np.asarray(first.time))
    for field in first.series_names():
        left, right = np.asarray(first.data[field]), np.asarray(again.data[field])
        assert right.shape == left.shape and right.dtype == left.dtype, field
        np.testing.assert_array_equal(np.isnan(right), np.isnan(left), err_msg=f'{field}: NaN masks differ')
        np.testing.assert_array_equal(right, left, err_msg=field)
    assert int(np.isfinite(first.pivots).sum()) > 0, 'the scenario must produce real corners'


def test_zigzag_range_types_stay_distinguishable_on_the_range_axis(clock, local_source, pools,
                                                                   lti_environment):
    # The control for the replay above: on these range bars the close and the high_low answers
    # differ in both modes, so a replay that dropped `type` could not pass it unchanged.
    series_first, _ = zigzag_replay_series(local_source, pools, lti_environment, 'hl-a', 'hl-b')

    for pivot_legs in (None, 10):
        high_low = series_first.ZigZag(pivot_legs=pivot_legs)
        close = series_first.ZigZag(type='close', pivot_legs=pivot_legs)
        assert int(np.isfinite(close.pivots).sum()) > 0
        assert not np.array_equal(close.pivots, high_low.pivots, equal_nan=True), \
            f'type=close must move the corners in the pivot_legs={pivot_legs} mode'

