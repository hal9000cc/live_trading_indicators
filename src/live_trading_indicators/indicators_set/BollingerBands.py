"""BollingerBands(period=20, deviation=2, ma_type='sma', value='close', deviation_up=None, deviation_down=None)
Bollinger bands.

The upper and lower bands use independent multipliers of the rolling standard deviation. `deviation_up`
scales `up_line` and `deviation_down` scales `down_line`; each omitted (None) side inherits the general
`deviation`, so a call without them keeps the historical symmetric bands. A given multiplier must be a
finite positive number, and an invalid one is reported under its own argument name. `mid_line` and
`z_score` do not depend on the band multipliers."""
from types import SimpleNamespace

import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import LTIExceptionBadParameterValue
from ..move_average import ma_calculate, MA_Type
from ..rolling_statistics import calc_std_deviations

# Validate each public request before the shared cache can match equal values of
# different types (True, np.bool_(True), 1+0j and 1 collide on the cache key), before
# an unhashable container fails as a bare TypeError inside that key, and before a
# duration reaches the numeric guard. The numerical calculation still uses the cache.
no_cached = True

# The band window counts bars; the deviations and the side multipliers keep their own rules.
POSITIVE_WINDOW_SETTINGS = ('period',)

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
    # A bool never reaches the arithmetic; a duration is an np.integer in NumPy but is not
    # a real multiplier; a string or any other object is an error, never a conversion. The
    # value is kept as it was given; only its float image decides the sign and finiteness,
    # and it is never formatted into the message: a giant integer can be undisplayable.
    if multiplier is None:
        return None

    forbidden = (bool, np.bool_, np.timedelta64)
    if isinstance(multiplier, forbidden) or not isinstance(multiplier, (int, float, np.integer, np.floating)):
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number')

    try:
        value = float(multiplier)
    except (OverflowError, ValueError):
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number') from None

    if not np.isfinite(value) or value <= 0.0:
        raise LTIExceptionBadParameterValue(f'{name} must be a positive finite number')

    try:
        hash(multiplier)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None

    return multiplier


def get_indicator_out(indicators, symbol, timeframe, *tail, **kwargs):

    # The pool protocol passes the two window bounds positionally right after the timeframe,
    # a None or a np.datetime64 each (range_bars passes (None, None) for the full history).
    # Every other call form: the historical direct out_for_grow order, the named forms and
    # the BBTrend snapshot's single None over the captured OHLCV: goes to the calculation
    # unchanged. The snapshot must never be routed through a cache lookup: its __getattr__
    # delegates the cached call to the owner pool and another history.
    if len(tail) == 2 and all(x is None or isinstance(x, np.datetime64) for x in tail):
        # Validate both sides before the cache can match hash-equal values of different
        # types or raise its own TypeError on an unhashable one; pass the original kwargs
        # through without reordering, defaults or substituting the general deviation.
        _check_side_multiplier(kwargs.get('deviation_up'), 'deviation_up')
        _check_side_multiplier(kwargs.get('deviation_down'), 'deviation_down')
        return indicators.get_indicator_out_cached(
            'BollingerBands', _cached_calculation, symbol, timeframe, kwargs, *tail)

    return _calculate(indicators, symbol, timeframe, *tail, **kwargs)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=20, deviation=2, ma_type='sma',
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


# inspect.signature and the help catalog keep reporting the historical calculation signature.
get_indicator_out.__wrapped__ = _calculate

_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)

