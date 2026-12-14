"""Aroon(period=14)
Aroon oscillator."""
import numpy as np
from numba import njit
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output

# The lookback window counts bars on both sides of the oscillator.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'up': Output(unit='index', scale='aroon', bounds=(0, 100)),
    'down': Output(unit='index', scale='aroon', bounds=(0, 100)),
    'oscillator': Output(unit='index', scale='aroon_oscillator', bounds=(-100, 100)),
}, (
    {'kind': 'line', 'field': 'up'},
    {'kind': 'line', 'field': 'down'},
    {'kind': 'line', 'field': 'oscillator'},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def calc_aroon(high, low, period):

    up = np.empty(len(high), dtype=float)
    down = np.empty(len(high), dtype=float)
    oscillator = np.empty(len(high), dtype=float)

    up[: period] = np.nan
    down[: period] = np.nan
    oscillator[: period] = np.nan

    for i in range(period, len(high)):
        i_max = period - high[i - period: i + 1].argmax()
        i_min = period - low[i - period: i + 1].argmin()
        up[i] = (period - i_max) / period * 100
        down[i] = (period - i_min) / period * 100
        oscillator[i] = up[i] - down[i]

    return up, down, oscillator


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=14):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    up, down, oscillator = calc_aroon(ohlcv.high, ohlcv.low, period)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period},
        'name': 'Aroon',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'up': up,
        'down': down,
        'oscillator': oscillator,
        'allowed_nan': True
    }, drawing=DRAWING)


