"""RSI(period=, ma_type='mma', value='close')
Relative strength index."""
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..constants import PRICE_TYPE
from ..move_average import ma_calculate, MA_Type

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

    # A flat series has both smoothed legs at zero, so the vector division is issued
    # only for non-zero denominators and the expected 0/0 never happens: no errstate
    # suppression is needed and foreign floating point conditions still surface.
    # A NaN divider (warmup) is non-zero, divides into NaN as before, and every
    # divided position scales after dividing, exactly as the previous formula did.
    nonzero = divider != 0
    res = np.full(divider.shape, 100.0, dtype=np.float64)
    res[nonzero] = U_smooth[nonzero] / divider[nonzero] * 100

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

