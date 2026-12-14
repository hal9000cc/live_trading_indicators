"""CCI(period=20)
Commodity channel index."""
import numpy as np
from numba import njit
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

# The channel window counts bars for the mean and the mean absolute deviation.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'cci': Output(scale='cci'),
}, (
    {'kind': 'line', 'field': 'cci'},
    {'kind': 'level', 'scale': 'cci', 'value': -100},
    {'kind': 'level', 'scale': 'cci', 'value': 100},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def calc_mad(typical_price, sma_typical_price, period):

    values_len = len(sma_typical_price)

    mad = np.empty(values_len)
    mad[:period - 1] = 0
    for i in range(period, values_len + 1):
        mad[i - 1] = np.abs(typical_price[i - period: i] - sma_typical_price[i - 1]).sum() / period

    return mad


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=20):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    typical_price = (ohlcv.high + ohlcv.low + ohlcv.close) / 3
    sma_typical_price = ma_calculate(typical_price, period, MA_Type.sma)
    mad = calc_mad(typical_price, sma_typical_price, period)

    # A flat window has zero mean absolute deviation: the 0/0 there is expected and
    # is masked on the next line, so only this division runs under a local policy;
    # np.errstate returns the caller's complete np.geterr() on any exit.
    with np.errstate(invalid='ignore'):
        cci = (typical_price - sma_typical_price) / mad / 0.015
    cci[mad == 0] = 0

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period},
        'name': 'CCI',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'cci': cci,
        'allowed_nan': True
    }, drawing=DRAWING)

