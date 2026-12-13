"""BollingerBands(period=20, deviation=2, ma_type='sma', value='close', deviation_up=None, deviation_down=None)
Bollinger bands.

The upper and lower bands use independent multipliers of the rolling standard deviation. `deviation_up`
scales `up_line` and `deviation_down` scales `down_line`; each omitted (None) side inherits the general
`deviation`, so a call without them keeps the historical symmetric bands. A given multiplier must be a
finite positive number, and an invalid one is reported under its own argument name. `mid_line` and
`z_score` do not depend on the band multipliers."""
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import LTIExceptionBadParameterValue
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


def _check_side_multiplier(multiplier, name):

    # Only a given side is checked: None inherits the general deviation, and that shared
    # parameter keeps its historical behavior, including the zero multiplier BBW relies on.
    # A bool never reaches the arithmetic; a string or any other object is an error, never
    # a conversion. The value is kept as it was given; only its float image decides the
    # sign and finiteness, and it is never formatted into the message: a giant integer
    # can be undisplayable.
    if multiplier is None:
        return None

    forbidden = (bool, np.bool_)
    if isinstance(multiplier, forbidden) or not isinstance(multiplier, (int, float, np.integer, np.floating)):
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number')

    try:
        value = float(multiplier)
    except (OverflowError, ValueError):
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number') from None

    if not np.isfinite(value) or value <= 0.0:
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number')

    return multiplier


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=20, deviation=2, ma_type='sma',
                      value='close', deviation_up=None, deviation_down=None):

    # check_input_parameter(period > 1, period, 'period must be greater than 1')
    # check_input_parameter(name_is_ohlc(value), value)

    deviation_up = _check_side_multiplier(deviation_up, 'deviation_up')
    deviation_down = _check_side_multiplier(deviation_down, 'deviation_down')

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    mid_line = ma_calculate(source_values, period, MA_Type.cast(ma_type))

    # Each side takes its own multiplier, and an omitted side inherits the general deviation,
    # so a symmetric call repeats the historical arithmetic operand by operand.
    up_multiplier = deviation if deviation_up is None else deviation_up
    down_multiplier = deviation if deviation_down is None else deviation_down

    std_deviations = calc_std_deviations(source_values, period)

    up_line = mid_line + std_deviations * up_multiplier
    down_line = mid_line - std_deviations * down_multiplier

    # A zero standard deviation over the window is an expected 0/0 or x/0 fixed by
    # the mask on the next line; np.errstate keeps the same suppression local to
    # this division and restores the caller's complete np.geterr() on any exit.
    with np.errstate(divide='ignore', invalid='ignore'):
        z_score = (source_values - mid_line) / std_deviations
    z_score[std_deviations == 0] = 0

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'deviation': deviation, 'ma_type': ma_type, 'value': value,
                       'deviation_up': deviation_up, 'deviation_down': deviation_down},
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

