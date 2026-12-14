"""Ichimoku(period_short=9, period_mid=26, period_long=52, offset_senkou=26, offset_chikou=26)
Ichimoku indicator."""
from numba import njit
import numpy as np
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, PRICE_OUTPUT
from ..constants import PRICE_TYPE

# The three line windows count bars; the two offsets keep their signed shift behavior.
POSITIVE_WINDOW_SETTINGS = ('period_short', 'period_mid', 'period_long')

DRAWING = DrawingDeclaration({
    'tenkan': PRICE_OUTPUT,
    'kijun': PRICE_OUTPUT,
    'senkou_a': PRICE_OUTPUT,
    'senkou_b': PRICE_OUTPUT,
    'chikou': PRICE_OUTPUT,
}, (
    {'kind': 'line', 'field': 'tenkan', 'group': 'ichimoku'},
    {'kind': 'line', 'field': 'kijun', 'group': 'ichimoku'},
    {'kind': 'line', 'field': 'chikou', 'group': 'ichimoku'},
    {'kind': 'line', 'field': 'senkou_a', 'group': 'ichimoku', 'stroke': 'dashed'},
    {'kind': 'line', 'field': 'senkou_b', 'group': 'ichimoku', 'stroke': 'dashed'},
    {'kind': 'cloud', 'a': 'senkou_a', 'b': 'senkou_b', 'group': 'ichimoku'},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def calc_av_min_max(high, low, period):

    n_bars = len(high)

    av_min_max = np.empty(n_bars, dtype=PRICE_TYPE)

    av_min_max[: period - 1] = np.nan
    for t in range(period - 1, n_bars):
        av_min_max[t] = (high[t - period + 1: t + 1].max() + low[t - period + 1: t + 1].min()) / 2

    return av_min_max


def offset_ahead(series, period):
    series[period:] = series[: -period]
    series[: period] = np.nan


def get_indicator_out(indicators, symbol, timeframe, out_for_grow,
                      period_short=9, period_mid=26, period_long=52, offset_senkou=26, offset_chikou=26):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    high = ohlcv.high
    low = ohlcv.low

    tenkan = calc_av_min_max(high, low, period_short)
    kijun = calc_av_min_max(high, low, period_mid)

    senkou_a = np.vstack((tenkan, kijun)).sum(0) / 2
    offset_ahead(senkou_a, offset_senkou)

    senkou_b = calc_av_min_max(high, low, period_long)
    offset_ahead(senkou_b, offset_senkou)

    chikou = np.empty(len(high), dtype=PRICE_TYPE)
    chikou[: -offset_chikou] = ohlcv.close[offset_chikou:]
    chikou[-offset_chikou:] = np.nan

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_short': period_short, 'period_mid': period_mid,
                       'period_long': period_long, 'offset_senkou': offset_senkou, 'offset_chikou': offset_chikou},
        'name': 'Ichimoku',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'tenkan': tenkan,
        'kijun': kijun,
        'senkou_a': senkou_a,
        'senkou_b': senkou_b,
        'chikou': chikou,
        'allowed_nan': True
    }, drawing=DRAWING)

