"""ParabolicSAR(start=0.02, maximum=0.2, increment=0.02)
Parabolic SAR. Requires start <= maximum.
Invalid acceleration pairs now raise LTIExceptionBadParameterValue."""
from types import SimpleNamespace

import numpy as np
from numba import njit
from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output, PRICE_OUTPUT
from ..exceptions import LTIExceptionBadParameterValue, LTIExceptionTooLittleData
from ..constants import PRICE_TYPE

no_cached = True

DRAWING = DrawingDeclaration({
    'sar': PRICE_OUTPUT,
    'signal': Output(scale='sar_signal', bounds=(-1, 1)),
}, (
    {'kind': 'line', 'field': 'sar'},
    {'kind': 'line', 'field': 'signal'},
))
OUTPUT_SERIES = DRAWING.output_series()


@njit(cache=True)
def calc_paraboic(highs, lows, start, maximum, increment):

    sars = np.empty(len(highs), dtype=PRICE_TYPE)
    #sars[0] = np.nan
    signals = np.zeros(len(highs), dtype=np.int8)

    is_bullish = True
    acceleration_factor = start
    sar = lows[0]
    extreme = highs[0]

    for i in range(1, len(highs)):

        sar += acceleration_factor * (extreme - sar)

        if is_bullish:

            if i > 1:
                sar = min(sar, lows[i - 1], lows[i - 2])

            if lows[i] < sar:
                is_bullish = False
                signals[i] = -1
                sar = extreme
                acceleration_factor = start
                extreme = lows[i]
            else:
                if highs[i] > extreme:
                    extreme = highs[i]
                    acceleration_factor = min(acceleration_factor + increment, maximum)

        else:

            if i > 1:
                sar = max(sar, highs[i - 1], highs[i - 2])

            if highs[i] > sar:
                is_bullish = True
                signals[i] = 1
                sar = extreme
                acceleration_factor = start
                extreme = highs[i]
            else:
                if lows[i] < extreme:
                    extreme = lows[i]
                    acceleration_factor = min(acceleration_factor + increment, maximum)

        sars[i] = sar

    for i, signal in enumerate(signals):
        sars[i] = np.nan
        signals[i] = 0
        if signal != 0:
            break

    return sars, signals


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      start=0.02, maximum=0.2, increment=0.02):

    if not (start <= maximum):
        raise LTIExceptionBadParameterValue(
            f'ParabolicSAR requires start <= maximum (start={start}, maximum={maximum})')

    return indicators.get_indicator_out_cached(
        'ParabolicSAR', _cached_calculation, symbol, timeframe,
        {'start': start, 'maximum': maximum, 'increment': increment},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, start=0.02, maximum=0.2, increment=0.02):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    data_len = len(ohlcv)
    min_data_len = 3
    if len(ohlcv) < min_data_len:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {min_data_len}')

    parabolic_sar, signals = calc_paraboic(ohlcv.high, ohlcv.low, start, maximum, increment)

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'start': start, 'maximum': maximum, 'increment': increment},
        'name': 'ParabolicSAR',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'sar': parabolic_sar,
        'signal': signals,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
# The indicator catalog inspects the calculation signature.
get_indicator_out.__wrapped__ = _calculate
