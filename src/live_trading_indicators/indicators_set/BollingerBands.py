"""BollingerBands(period=20, deviation=2, ma_type='sma', value='close')
Bollinger bands."""
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type
from ..rolling_statistics import calc_std_deviations

DRAWING = DrawingDeclaration({
    'mid_line': Output(source_parameter='value', legacy_type='price'),
    'up_line': Output(source_parameter='value', legacy_type='price'),
    'down_line': Output(source_parameter='value', legacy_type='price'),
    'z_score': Output(unit='index', scale='z_score'),
}, (
    {'kind': 'line', 'field': 'mid_line', 'panel': 'price'},
    {'kind': 'line', 'field': 'up_line', 'panel': 'price'},
    {'kind': 'line', 'field': 'down_line', 'panel': 'price'},
    {'kind': 'line', 'field': 'z_score'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=20, deviation=2, ma_type='sma', value='close'):

    # check_input_parameter(period > 1, period, 'period must be greater than 1')
    # check_input_parameter(name_is_ohlc(value), value)

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    mid_line = ma_calculate(source_values, period, MA_Type.cast(ma_type))

    std_deviations = calc_std_deviations(source_values, period)
    deviations = std_deviations * deviation

    up_line = mid_line + deviations
    down_line = mid_line - deviations

    # A zero standard deviation over the window is an expected 0/0 or x/0 fixed by
    # the mask on the next line; np.errstate keeps the same suppression local to
    # this division and restores the caller's complete np.geterr() on any exit.
    with np.errstate(divide='ignore', invalid='ignore'):
        z_score = (source_values - mid_line) / std_deviations
    z_score[std_deviations == 0] = 0

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'deviation': deviation, 'ma_type': ma_type, 'value': value},
        'name': 'BollingerBands',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'mid_line': mid_line,
        'up_line': up_line,
        'down_line': down_line,
        'z_score': z_score,
        'allowed_nan': True
    }, drawing=DRAWING)

