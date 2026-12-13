import importlib
import numbers

import numpy as np

import live_trading_indicators as lti
from live_trading_indicators.indicator_data import IndicatorData
from live_trading_indicators.timeframe import Timeframe


INDICATOR_MODULES = {
    'ADL', 'ADX', 'ATR', 'Aroon', 'Awesome', 'BollingerBands', 'CCI', 'Chandelier', 'EMA', 'Ichimoku', 'Keltner',
    'MA', 'MACD', 'MFI', 'OBV', 'OHLCVM', 'ParabolicSAR', 'ROC', 'RSI', 'SMA', 'Stochastic', 'Supertrend', 'TEMA',
    'TRIX', 'VWAP', 'VWMA', 'VolumeClusters', 'VolumeOsc', 'WilliamsR', 'ZigZag'
}


def test_output_series_constants_format():
    for module_name in INDICATOR_MODULES:
        module = importlib.import_module(f'live_trading_indicators.indicators_set.{module_name}')
        assert hasattr(module, 'OUTPUT_SERIES')
        assert isinstance(module.OUTPUT_SERIES, tuple)
        assert len(module.OUTPUT_SERIES) > 0

        for series in module.OUTPUT_SERIES:
            assert set(series.keys()) == {'name', 'type', 'range'}
            assert isinstance(series['name'], str)
            assert series['type'] in ('price', 'as_source', 'none')
            assert series['range'] is None or series['range'] == 'as_source' or isinstance(series['range'], dict)

            if isinstance(series['range'], dict):
                assert set(series['range'].keys()) == {'min', 'max'}
                assert isinstance(series['range']['min'], numbers.Real)
                assert isinstance(series['range']['max'], numbers.Real)
                assert series['range']['min'] <= series['range']['max']


def test_selected_output_series_metadata():
    bb = importlib.import_module('live_trading_indicators.indicators_set.BollingerBands')
    obv = importlib.import_module('live_trading_indicators.indicators_set.OBV')
    rsi = importlib.import_module('live_trading_indicators.indicators_set.RSI')
    sma = importlib.import_module('live_trading_indicators.indicators_set.SMA')

    assert bb.OUTPUT_SERIES == (
        {'name': 'mid_line', 'type': 'price', 'range': None},
        {'name': 'up_line', 'type': 'price', 'range': None},
        {'name': 'down_line', 'type': 'price', 'range': None},
        {'name': 'z_score', 'type': 'none', 'range': None},
    )
    assert obv.OUTPUT_SERIES == ({'name': 'obv', 'type': 'none', 'range': None},)
    assert rsi.OUTPUT_SERIES == ({'name': 'rsi', 'type': 'none', 'range': {'min': 0, 'max': 100}},)
    assert sma.OUTPUT_SERIES == ({'name': 'sma', 'type': 'as_source', 'range': 'as_source'},)


def test_indicator_data_output_series_and_slice():
    class DummyIndicators:
        datasource_id = 'test'

    output_series = ({'name': 'value', 'type': 'price', 'range': None},)
    indicator_data = IndicatorData({
        'indicators': DummyIndicators(),
        'name': 'TestIndicator',
        'output_series': output_series,
        'symbol': 'test',
        'timeframe': Timeframe.t1m,
        'time': np.array(['2024-01-01T00:00', '2024-01-01T00:01'], dtype='datetime64[s]'),
        'value': np.array([1.0, 2.0]),
    })

    assert indicator_data.output_series == output_series
    assert indicator_data[:1].output_series == output_series


def test_indicator_result_contains_output_series(local_frame):
    # Close 1, 3, 5 gives period-2 means 2, 4 and population std = 1.
    local_frame = local_frame.iloc[:3].copy()
    local_frame['open'] = [1., 3., 5.]
    local_frame['close'] = [1., 3., 5.]
    local_frame['high'] = [2., 4., 6.]
    local_frame['low'] = [0.5, 2., 4.]
    indicators = lti.Indicators(local_frame)
    out = indicators.BollingerBands(period=2, deviation=2)
    assert out.output_series == (
        {'name': 'mid_line', 'type': 'price', 'range': None},
        {'name': 'up_line', 'type': 'price', 'range': None},
        {'name': 'down_line', 'type': 'price', 'range': None},
        {'name': 'z_score', 'type': 'none', 'range': None},
    )
    expected = {
        'mid_line': [np.nan, 2., 4.], 'up_line': [np.nan, 4., 6.],
        'down_line': [np.nan, 0., 2.], 'z_score': [np.nan, 1., 1.],
    }
    assert set(out.data_keys()) == {'time', *expected}
    np.testing.assert_array_equal(out.time, local_frame.time.to_numpy(dtype='datetime64[ms]'))
    assert out.time.dtype == np.dtype('datetime64[ms]')
    for field, values in expected.items():
        assert out.data[field].dtype == np.dtype('float64')
        np.testing.assert_array_equal(out.data[field], values)
        np.testing.assert_array_equal(out[1:].data[field], values[1:])
    assert out[:2].output_series == out.output_series
    assert out[1:].output_series == out.output_series


def test_as_source_metadata_is_preserved(local_frame):
    indicators = lti.Indicators(local_frame)
    out = indicators.SMA(period=2, value='volume')
    assert out.output_series == ({'name': 'sma', 'type': 'as_source', 'range': 'as_source'},)
    assert out[1:].output_series == out.output_series
    # First volume window [10, 11] has mean 10.5, warmup is NaN.
    np.testing.assert_array_equal(out.sma[:3], [np.nan, 10.5, 11.5])


def test_bollinger_bands_composition_under_independent_sides(local_frame):
    # Same close 1, 3, 5 with population std 1: deviation_up=3 and deviation_down=1 move each
    # band by its own multiplier while the declared series composition and units stay as they were.
    local_frame = local_frame.iloc[:3].copy()
    local_frame['open'] = [1., 3., 5.]
    local_frame['close'] = [1., 3., 5.]
    local_frame['high'] = [2., 4., 6.]
    local_frame['low'] = [0.5, 2., 4.]
    indicators = lti.Indicators(local_frame)
    out = indicators.BollingerBands(period=2, deviation_up=3, deviation_down=1)
    assert out.output_series == (
        {'name': 'mid_line', 'type': 'price', 'range': None},
        {'name': 'up_line', 'type': 'price', 'range': None},
        {'name': 'down_line', 'type': 'price', 'range': None},
        {'name': 'z_score', 'type': 'none', 'range': None},
    )
    expected = {
        'mid_line': [np.nan, 2., 4.], 'up_line': [np.nan, 5., 7.],
        'down_line': [np.nan, 1., 3.], 'z_score': [np.nan, 1., 1.],
    }
    assert set(out.data_keys()) == {'time', *expected}
    for field, values in expected.items():
        assert out.data[field].dtype == np.dtype('float64')
        np.testing.assert_array_equal(out.data[field], values)
    assert out[1:].output_series == out.output_series
    assert dict(out.parameters)['deviation_up'] == 3
    assert dict(out.parameters)['deviation_down'] == 1
    assert dict(out.parameters)['deviation'] == 2
