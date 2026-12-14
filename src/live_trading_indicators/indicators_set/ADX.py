"""ADX(period=14, smooth=None, ma_type='mma')
Average directional movement index.

period: Window for directional movement and DX.
smooth: Positive integer window for the final moving average of DX. Defaults to period.
ma_type: Moving average type.
"""
from types import SimpleNamespace

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import *

# Validate each public request before the shared cache can match equal values
# of different types. The numerical calculation still uses that cache below.
no_cached = True

# period is the directional-movement window. A substituted smooth keeps its own
# positive guard in the entry below, so only the original argument is declared here.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'adx': Output(unit='index', scale='adx', bounds=(0, 100)),
    'p_di': Output(unit='index', scale='adx', bounds=(0, 100)),
    'm_di': Output(unit='index', scale='adx', bounds=(0, 100)),
}, (
    {'kind': 'line', 'field': 'adx'},
    {'kind': 'line', 'field': 'p_di'},
    {'kind': 'line', 'field': 'm_di'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=14, smooth=None, ma_type='mma'):

    if smooth is None:
        smooth = period
    if isinstance(smooth, np.integer) and smooth.dtype.kind in ('i', 'u'):
        smooth = int(smooth)
    if isinstance(smooth, bool) or not isinstance(smooth, int) or smooth < 1:
        raise LTIExceptionBadParameterValue('smooth must be a positive integer')
    smooth = int(smooth)

    return indicators.get_indicator_out_cached(
        'ADX', _cached_calculation, symbol, timeframe,
        {'period': period, 'smooth': smooth, 'ma_type': ma_type}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=14, smooth=None, ma_type='mma'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    atr = indicators.ATR.full_data(symbol, timeframe, smooth=period)

    bars_count = min(len(ohlcv), len(atr))
    ohlcv = ohlcv[:bars_count]
    atr = atr[:bars_count]

    data_len = len(ohlcv)
    if data_len < period:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {period}')

    ma_type_enum = MA_Type.cast(ma_type)

    high = ohlcv.high
    low = ohlcv.low

    p_dm = np.hstack([np.nan, np.diff(high)])
    m_dm = np.hstack([np.nan, -np.diff(low)])

    bx_zero_p_dm = (p_dm <= m_dm) | (p_dm < 0)
    bx_zero_m_dm = (m_dm <= p_dm) | (m_dm < 0)
    p_dm[bx_zero_p_dm] = 0
    m_dm[bx_zero_m_dm] = 0

    p_di = 100 * ma_calculate(p_dm, period, ma_type_enum) / atr.atr
    m_di = 100 * ma_calculate(m_dm, period, ma_type_enum) / atr.atr

    dxi = 100 * abs(p_di - m_di) / (p_di + m_di)
    dxi[p_di + m_di == 0] = 0

    adx = ma_calculate(dxi, smooth, ma_type_enum)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'smooth': smooth, 'ma_type': ma_type},
        'name': 'ADX',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'adx': adx,
        'p_di': p_di,
        'm_di': m_di,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
