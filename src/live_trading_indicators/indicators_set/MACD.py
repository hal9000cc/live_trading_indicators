"""MACD(period_short, period_long, period_signal, ma_type='ema', ma_type_signal='sma', value='close')
Moving Average Convergence/Divergence. Requires period_short < period_long.
Invalid period pairs now raise LTIExceptionBadParameterValue."""
from types import SimpleNamespace

from ..exceptions import LTIExceptionBadParameterValue
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

no_cached = True

# All three windows count bars; the entry below keeps the order relation between them.
POSITIVE_WINDOW_SETTINGS = ('period_short', 'period_long', 'period_signal')

DRAWING = DrawingDeclaration({
    'macd': Output(scale='macd'),
    'signal': Output(scale='macd'),
    'hist': Output(scale='macd'),
}, (
    {'kind': 'line', 'field': 'macd'},
    {'kind': 'line', 'field': 'signal'},
    {'kind': 'bars', 'field': 'hist'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_short, period_long, period_signal, ma_type='ema', ma_type_signal='sma', value='close'):

    if not (period_short < period_long):
        raise LTIExceptionBadParameterValue(
            f'MACD requires period_short < period_long (period_short={period_short}, period_long={period_long})')

    return indicators.get_indicator_out_cached(
        'MACD', _cached_calculation, symbol, timeframe,
        {'period_short': period_short, 'period_long': period_long, 'period_signal': period_signal,
         'ma_type': ma_type, 'ma_type_signal': ma_type_signal, 'value': value},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period_short, period_long, period_signal,
               ma_type='ema', ma_type_signal='sma', value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    ma_type_enum = MA_Type.cast(ma_type)
    ema_short = ma_calculate(source_values, period_short, ma_type_enum)
    ema_long = ma_calculate(source_values, period_long, ma_type_enum)

    macd = ema_short - ema_long

    signal = ma_calculate(macd, period_signal, MA_Type.cast(ma_type_signal))

    macd_hist = macd - signal

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_short': period_short, 'period_long': period_long, 'period_signal': period_signal,
                      'ma_type': ma_type, 'ma_type_signal': ma_type_signal,
                      'value': value},
        'name': 'MACD',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'macd': macd,
        'signal': signal,
        'hist': macd_hist,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
# The indicator catalog inspects the calculation signature.
get_indicator_out.__wrapped__ = _calculate
