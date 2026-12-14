"""Awesome(period_fast=5, period_slow=34, ma_type_fast='sma', ma_type_slow='sma', normalized=False)
Awesome oscillator. Requires period_fast < period_slow.
Invalid period pairs now raise LTIExceptionBadParameterValue."""
from types import SimpleNamespace

from ..exceptions import LTIExceptionBadParameterValue
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

no_cached = True

# Both windows count bars; the entry below keeps the order relation between them.
POSITIVE_WINDOW_SETTINGS = ('period_fast', 'period_slow')

DRAWING = DrawingDeclaration({
    'awesome': Output(scale='awesome'),
}, (
    {'kind': 'bars', 'field': 'awesome', 'color_by': 'increment'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_fast=5, period_slow=34, ma_type_fast='sma', ma_type_slow='sma', normalized=False):

    if not (period_fast < period_slow):
        raise LTIExceptionBadParameterValue(
            f'Awesome requires period_fast < period_slow (period_fast={period_fast}, period_slow={period_slow})')

    return indicators.get_indicator_out_cached(
        'Awesome', _cached_calculation, symbol, timeframe,
        {'period_fast': period_fast, 'period_slow': period_slow, 'ma_type_fast': ma_type_fast,
         'ma_type_slow': ma_type_slow, 'normalized': normalized},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow,
               period_fast=5, period_slow=34, ma_type_fast='sma', ma_type_slow='sma', normalized=False):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    median_price = (ohlcv.high + ohlcv.low) / 2
    ma_fast = ma_calculate(median_price, period_fast, MA_Type.cast(ma_type_fast))
    ma_slow = ma_calculate(median_price, period_slow, MA_Type.cast(ma_type_slow))
    awesome = ma_fast - ma_slow

    if normalized:
        awesome = awesome / median_price

    return IndicatorData({
        'indicators': indicators,
        'parameters': { 'period_fast': period_fast, 'period_slow': period_slow,
                        'ma_type_fast': ma_type_fast, 'ma_type_slow': ma_type_slow, 'normalized': normalized},
        'name': 'Awesome',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'awesome': awesome,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
# The indicator catalog inspects the calculation signature.
get_indicator_out.__wrapped__ = _calculate
