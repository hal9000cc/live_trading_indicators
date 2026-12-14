"""ADL(ma_period=None, ma_type='sma')
Accumulation/distribution line.
Parameters:
    ma_period - moving average period (int) for adl_smooth value, it can be None if adl_smooth is not needed
    ma_type - moving average type for adl_smooth value
        (can be 'sma', 'ema', 'mma', 'ema0', 'mma0', 'wma', 'emaw', 'mmaw')"""

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..move_average import *

no_cached = True

# The smoothing window counts ADL bars whenever it is given; None keeps the row unsmoothed.
POSITIVE_WINDOW_SETTINGS = ('ma_period',)

DRAWING = DrawingDeclaration({
    'adl': Output(unit='volume', scale='adl'),
    'adl_smooth': Output(unit='volume', scale='adl'),
}, (
    {'kind': 'line', 'field': 'adl', 'group': 'adl'},
    {'kind': 'line', 'field': 'adl_smooth', 'group': 'adl', 'smooth_of': 'adl'},
))
OUTPUT_SERIES = DRAWING.output_series()


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, ma_period=None, ma_type='sma'):

    ohlcv = indicators.OHLCV.data(symbol, timeframe, time_begin, time_end)

    # Zero-height candles (high == low) make the CLV numerator and denominator both
    # zero: 0/0 is an expected condition masked on the next line, so only these two
    # operations run under a local policy. np.errstate captures the caller's complete
    # np.geterr() and returns it on success and on an escaping exception.
    with np.errstate(invalid='ignore'):
        hl_range = ohlcv.high - ohlcv.low
        clv = ((ohlcv.close - ohlcv.low) - (ohlcv.high - ohlcv.close)) / hl_range
    clv[hl_range == 0] = 0

    adl = np.cumsum(clv * ohlcv.volume)

    result_data = {
        'indicators': indicators,
        'parameters': {'ma_period': ma_period, 'ma_type': ma_type},
        'name': 'ADL',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'adl': adl,
        'allowed_nan': True
    }

    if ma_period is not None:
        result_data.update({'adl_smooth': ma_calculate(adl, ma_period, MA_Type.cast(ma_type))})

    return IndicatorData(result_data, drawing=DRAWING)
