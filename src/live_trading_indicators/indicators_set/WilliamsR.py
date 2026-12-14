"""WilliamsR(period=14)
Williams %R oscillator."""
import numpy as np
from numba import njit
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *

# The %R window counts bars.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'williams_r': Output(unit='index', scale='williams_r', bounds=(-100, 0)),
}, (
    {'kind': 'line', 'field': 'williams_r'},
    {'kind': 'level', 'scale': 'williams_r', 'value': -80},
    {'kind': 'level', 'scale': 'williams_r', 'value': -20},
    {'kind': 'axis_limits', 'scale': 'williams_r', 'min': -100, 'max': 0},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit
def calc_williams(high, low, close, period):

    n_bars = len(high)

    williams_r = np.empty(n_bars, dtype=float)

    williams_r[: period - 1] = np.nan
    for t in range(period - 1, n_bars):
        high_max = high[t - period + 1: t + 1].max()
        low_min = low[t - period + 1: t + 1].min()
        williams_r[t] = 0 if high_max == low_min else (close[t] - high_max) / (high_max - low_min) * 100

    return williams_r


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=14):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    data_len = len(ohlcv)
    if data_len < period:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {period}')

    williams_r = calc_williams(ohlcv.high, ohlcv.low, ohlcv.close, period)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period},
        'name': 'WilliamsR',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'williams_r': williams_r,
        'allowed_nan': True
    }, drawing=DRAWING)


