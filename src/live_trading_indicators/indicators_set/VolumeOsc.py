"""VolumeOsc(period_short=5, period_long=10, ma_type='ema')
Volume oscillator. Requires period_short < period_long.
Invalid period pairs now raise LTIExceptionBadParameterValue."""
from types import SimpleNamespace

from ..exceptions import LTIExceptionBadParameterValue
from ..move_average import ma_calculate, MA_Type
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output

no_cached = True

# Both volume windows count bars; the entry below keeps the order relation between them.
POSITIVE_WINDOW_SETTINGS = ('period_short', 'period_long')

DRAWING = DrawingDeclaration({
    'osc': Output(unit='percent', scale='volume_osc'),
})
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_short=5, period_long=10, ma_type='ema'):

    if not (period_short < period_long):
        raise LTIExceptionBadParameterValue(
            f'VolumeOsc requires period_short < period_long (period_short={period_short}, period_long={period_long})')

    return indicators.get_indicator_out_cached(
        'VolumeOsc', _cached_calculation, symbol, timeframe,
        {'period_short': period_short, 'period_long': period_long, 'ma_type': ma_type},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period_short=5, period_long=10, ma_type='ema'):

    ma_type_enum = MA_Type.cast(ma_type)

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    vol_short = ma_calculate(ohlcv.volume, period_short, ma_type_enum)
    vol_long = ma_calculate(ohlcv.volume, period_long, ma_type_enum)
    osc = (vol_short - vol_long) / vol_long * 100

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_short': period_short, 'period_long': period_long, 'ma_type': ma_type},
        'name': 'VolumeOsc',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'osc': osc,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
# The indicator catalog inspects the calculation signature.
get_indicator_out.__wrapped__ = _calculate
