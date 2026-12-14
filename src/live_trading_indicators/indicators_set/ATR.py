"""ATR(smooth=14, ma_type='mma')
Average true range."""
import numpy as np
from ..constants import PRICE_TYPE
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import ma_calculate, MA_Type

# The smoothing window counts true-range bars.
POSITIVE_WINDOW_SETTINGS = ('smooth',)

DRAWING = DrawingDeclaration({
    'tr': Output(unit='price', scale='atr', legacy_type='none'),
    'atr': Output(unit='price', scale='atr', legacy_type='none'),
    'atrp': Output(unit='percent', scale='atrp'),
}, (
    {'kind': 'line', 'field': 'tr'},
    {'kind': 'line', 'field': 'atr'},
    {'kind': 'line', 'field': 'atrp'},
))
OUTPUT_SERIES = DRAWING.output_series()


def calc_true_range(high, low, close):

    range_current = high - low
    range_prev_high = np.hstack((np.zeros(1, dtype=PRICE_TYPE), np.abs(close[: -1] - high[1:])))
    range_prev_low = np.hstack((np.zeros(1, dtype=PRICE_TYPE), np.abs(close[: -1] - low[1:])))
    return np.vstack((range_current, range_prev_low, range_prev_high)).max(0)


def get_indicator_out(indicators, symbol, timeframe, out_for_grow, smooth=14, ma_type='mma'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    tr = calc_true_range(ohlcv.high, ohlcv.low, ohlcv.close)
    atr = ma_calculate(tr, smooth, MA_Type.cast(ma_type))

    atrp = atr / ohlcv.close * 100

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'smooth': smooth, 'ma_type': ma_type},
        'name': 'ATR',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'tr': tr,
        'atr': atr,
        'atrp': atrp,
        'allowed_nan': True
    }, drawing=DRAWING)
