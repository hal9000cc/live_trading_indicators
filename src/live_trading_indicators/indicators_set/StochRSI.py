"""StochRSI(period_rsi=14, period_stoch=14, smooth_k=3, smooth_d=3, value='close')
Stochastic RSI: the position of Wilder RSI inside the range of its own consecutive
window, raw = 100 * (RSI - min) / (max - min); value_k = SMA(raw, smooth_k) and the
conditional value_d = SMA(value_k, smooth_d) over strict full windows. The result is
NaN before the first full window and on a flat window where the RSI range has no width."""
from types import SimpleNamespace

import numpy as np
from numba import njit

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from ..move_average import MA_Type
from . import RSI

# Validate every public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on one cache key).
# The numerical calculation below still uses that cache and the stock RSI.
no_cached = True

DRAWING = DrawingDeclaration({
    'value_k': Output(unit='index', scale='stoch_rsi', bounds=(0, 100)),
    'value_d': Output(unit='index', scale='stoch_rsi', bounds=(0, 100)),
}, (
    {'kind': 'line', 'field': 'value_d', 'stroke': 'dashed'},
    {'kind': 'line', 'field': 'value_k'},
    {'kind': 'level', 'scale': 'stoch_rsi', 'value': 20},
    {'kind': 'level', 'scale': 'stoch_rsi', 'value': 80},
    {'kind': 'axis_limits', 'scale': 'stoch_rsi', 'min': 0, 'max': 100},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


def _normalize_int(value, name, minimum):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise LTIExceptionBadParameterValue(f'{name} must be an integer >= {minimum}')
    return int(value)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period_rsi=14,
                      period_stoch=14, smooth_k=3, smooth_d=3, value='close'):

    period_rsi = _normalize_int(period_rsi, 'period_rsi', 1)
    period_stoch = _normalize_int(period_stoch, 'period_stoch', 1)
    smooth_k = _normalize_int(smooth_k, 'smooth_k', 1)
    smooth_d = _normalize_int(smooth_d, 'smooth_d', 0)

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    # `value` becomes part of the cached parameter dict like the periods: an unhashable
    # str subclass must be rejected before the cache key can be built.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    return indicators.get_indicator_out_cached(
        'StochRSI', _cached_calculation, symbol, timeframe,
        {'period_rsi': period_rsi, 'period_stoch': period_stoch, 'smooth_k': smooth_k,
         'smooth_d': smooth_d, 'value': value}, time_begin, time_end)


@njit(cache=True)
def raw_stoch_rsi(rsi_values, period):

    # The window is the last `period` consecutive bars, always including the current
    # one. Until the first full window, while a NaN bar is inside the window, and on
    # a flat window where the extremes coincide there is no range to normalize by:
    # the value stays NaN and is never replaced by zero, unlike the stock Stochastic.
    n = len(rsi_values)
    raw = np.full(n, np.nan, dtype=np.float64)

    for i in range(period - 1, n):
        v_min = np.inf
        v_max = -np.inf
        complete = True
        for j in range(i - period + 1, i + 1):
            v = rsi_values[j]
            if np.isnan(v):
                complete = False
                break
            if v < v_min:
                v_min = v
            if v > v_max:
                v_max = v
        if complete and v_max != v_min:
            raw[i] = (rsi_values[i] - v_min) / (v_max - v_min) * 100.0

    return raw


@njit(cache=True)
def strict_sma(values, period):

    # Full consecutive windows only: a NaN inside a window makes that window's average
    # NaN, and the next full window of finite values is calculated again. This is not
    # the stock MA behaviour of skipping or carrying NaN across the window.
    n = len(values)
    out = np.full(n, np.nan, dtype=np.float64)

    for i in range(period - 1, n):
        acc = 0.0
        complete = True
        for j in range(i - period + 1, i + 1):
            v = values[j]
            if np.isnan(v):
                complete = False
                break
            acc += v
        if complete:
            out[i] = acc / period

    return out


def _calculate(indicators, symbol, timeframe, out_for_grow, period_rsi=14, period_stoch=14,
               smooth_k=3, smooth_d=3, value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    n = len(ohlcv)

    # The stock RSI seeds the Wilder averages from `period_rsi` price changes, so a
    # history without that many bars has no value to normalize. Answer NaN over the
    # whole axis instead of letting the stock RSI raise, and keep every period that
    # no window can fill out of both the RSI call and the Numba argument marshalling.
    if n < period_rsi + 1 or n < period_stoch or n < smooth_k:
        value_k = np.full(n, np.nan, dtype=np.float64)
    else:
        # Reuse the stock Wilder calculation on this snapshot. Calling RSI.full_data
        # would read live OHLCV again and could see a changed candle or a new bar.
        rsi_values = RSI.rsi_calculate(ohlcv.data[value], period_rsi, MA_Type.mma)
        raw = raw_stoch_rsi(rsi_values, period_stoch)
        value_k = strict_sma(raw, smooth_k)

    result_data = {
        'indicators': indicators,
        'parameters': {'period_rsi': period_rsi, 'period_stoch': period_stoch,
                       'smooth_k': smooth_k, 'smooth_d': smooth_d, 'value': value},
        'name': 'StochRSI',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'value_k': value_k,
        'allowed_nan': True
    }

    if smooth_d > 0:
        if n < smooth_d:
            result_data['value_d'] = np.full(n, np.nan, dtype=np.float64)
        else:
            result_data['value_d'] = strict_sma(value_k, smooth_d)

    return IndicatorData(result_data, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
