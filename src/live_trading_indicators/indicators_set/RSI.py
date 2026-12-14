"""RSI(period, ma_type='mma', value='close')
Relative strength index."""
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..constants import PRICE_TYPE
from ..move_average import ma_calculate, MA_Type

# The window counts price changes in both smoothed halves.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'rsi': Output(unit='index', scale='rsi', bounds=(0, 100)),
}, (
    {'kind': 'line', 'field': 'rsi'},
    {'kind': 'level', 'scale': 'rsi', 'value': 30},
    {'kind': 'level', 'scale': 'rsi', 'value': 70},
    {'kind': 'axis_limits', 'scale': 'rsi', 'min': 0, 'max': 100},
))
OUTPUT_SERIES = DRAWING.output_series()


def rsi_calculate(source_values, period, ma_type):

    U = np.diff(source_values)
    D = -U

    U[U < 0] = 0
    D[D < 0] = 0

    U_smooth = ma_calculate(U, period, ma_type)
    D_smooth = ma_calculate(D, period, ma_type)

    divider = U_smooth + D_smooth

    # Zero denominators keep 1.0 until scaling. The mask includes NaN
    # denominators, which preserve the warm-up NaNs through both operations.
    nonzero = divider != 0
    res = np.full(divider.shape, 1.0, dtype=np.float64)
    np.divide(U_smooth, divider, out=res, where=nonzero)
    res *= 100.0

    return np.hstack((np.nan, res))


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period, ma_type='mma', value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    if len(source_values) == 0:
        out = np.zeros(0, dtype=PRICE_TYPE)
    else:
        out = rsi_calculate(source_values, period, MA_Type.cast(ma_type))

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'ma_type': ma_type, 'value': value},
        'name': 'RSI',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'rsi': out,
        'allowed_nan': True
    }, drawing=DRAWING)

