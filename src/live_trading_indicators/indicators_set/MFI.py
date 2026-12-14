"""MFI(period=14)
Money flow index."""
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output

# The money-flow window counts bars.
POSITIVE_WINDOW_SETTINGS = ('period',)

DRAWING = DrawingDeclaration({
    'mfi': Output(unit='index', scale='mfi', bounds=(0, 100)),
}, (
    {'kind': 'line', 'field': 'mfi'},
    {'kind': 'level', 'scale': 'mfi', 'value': 20},
    {'kind': 'level', 'scale': 'mfi', 'value': 80},
    {'kind': 'axis_limits', 'scale': 'mfi', 'min': 0, 'max': 100},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, period=14):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    n_bars = len(ohlcv)

    typical_price = (ohlcv.high + ohlcv.low + ohlcv.close) / 3
    mf = typical_price * ohlcv.volume
    mfz = np.sign(np.diff(typical_price, prepend=typical_price[0]))

    bx_p = mfz > 0
    mf_p = np.zeros(n_bars, dtype=float)
    mf_p[bx_p] = mf[bx_p]

    bx_m = mfz < 0
    mf_m = np.zeros(n_bars, dtype=float)
    mf_m[bx_m] = mf[bx_m]

    weights = np.ones(period, dtype=float)
    mf_sum_p = np.convolve(mf_p, weights)[: n_bars]
    mf_sum_m = np.convolve(mf_m, weights)[: n_bars]

    total_flow = mf_sum_p + mf_sum_m
    total_flow[total_flow == 0] = np.nan
    mfi = 100.0 * mf_sum_p / total_flow
    mfi[: period] = np.nan

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period},
        'name': 'MFI',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'mfi': mfi,
        'allowed_nan': True
    }, drawing=DRAWING)
