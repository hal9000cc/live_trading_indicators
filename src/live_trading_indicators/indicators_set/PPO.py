"""PPO(period_short=12, period_long=26, period_signal=9, ma_type='ema', ma_type_signal='ema', value='close')
Percentage Price Oscillator: the percent distance of the fast average of a selected OHLCV field from its slow
average, `100 * (fast - slow) / slow` normalized before any smoothing, with the signal average of the percent
row and the `ppo - signal` histogram on one percent scale. Every smoothing runs the chosen MA kernel over the
maximal runs of defined values: a gap bar keeps the smoothed value NaN and the next run repeats the warmup of
that type, taking precedence over the carry or poisoning of a single whole-row call. Runs shorter than a full
window stay NaN (ema0/mma0 seed from the first known bar instead), and a zero slow average yields NaN."""
from types import SimpleNamespace

import numpy as np

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from ..move_average import ma_calculate, ema_calculate, MA_Type

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'ppo': Output(unit='percent', scale='ppo'),
    'signal': Output(unit='percent', scale='ppo'),
    'hist': Output(unit='percent', scale='ppo'),
}, (
    {'kind': 'line', 'field': 'ppo'},
    {'kind': 'line', 'field': 'signal'},
    {'kind': 'bars', 'field': 'hist'},
    {'kind': 'level', 'scale': 'ppo', 'value': 0},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


def _period(name, value, positive):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or (value < 1 if positive else value < 0):
        raise LTIExceptionBadParameterValue(f'{name} must be {"a positive" if positive else "a nonnegative"} '
                                            f'integer')

    # A plain Python int keeps signed and unsigned NumPy inputs exact and keeps a
    # huge value out of the cache key as an exotic hashable subclass.
    return int(value)


def _ma_on_runs(values, period, ma_type):

    # Smooth each maximal run of finite values with the standard kernel and leave
    # gap bars NaN. A run shorter than a full window stays NaN without the
    # TooLittleData of the kernels that require one. Huge periods are compared as
    # Python ints, so nothing reaches Numba or an allocation sized by the period.
    values = np.asarray(values, dtype=np.float64)
    n = values.shape[0]
    result = np.full(n, np.nan, dtype=np.float64)
    if n == 0:
        return result

    known = np.isfinite(values)
    if known.all():
        bounds = (0, n)
    else:
        edges = np.flatnonzero(known[1:] != known[:-1]) + 1
        bounds = np.concatenate(([0], edges, [n]))

    for start, stop in zip(bounds[:-1], bounds[1:]):
        if not known[start]:
            continue

        if ma_type in (MA_Type.ema0, MA_Type.mma0):
            # The first-known-seed averages need no window: any nonempty run warms
            # up on its own first bar. Only a period longer than the whole run
            # needs the alpha of the standard kernel computed without float casts,
            # because exact integer division rounds such an alpha to zero instead
            # of overflowing the float conversion inside ma_calculate. The factors
            # match ma_calculate: ema uses 2/(period+1), mma uses 1/period.
            if period <= stop - start:
                result[start:stop] = ma_calculate(values[start:stop], period, ma_type)
            elif ma_type is MA_Type.ema0:
                result[start:stop] = ema_calculate(values[start:stop], 2 / (period + 1))
            else:
                result[start:stop] = ema_calculate(values[start:stop], 1 / period)
        elif period <= stop - start:
            result[start:stop] = ma_calculate(values[start:stop], period, ma_type)

    return result


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_short=12, period_long=26, period_signal=9,
                      ma_type='ema', ma_type_signal='ema', value='close'):

    period_short = _period('period_short', period_short, True)
    period_long = _period('period_long', period_long, True)
    if period_long <= period_short:
        raise LTIExceptionBadParameterValue('period_long must be greater than period_short')
    period_signal = _period('period_signal', period_signal, False)

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    # Unknown average kinds are rejected at the public boundary, before the
    # numeric cache is consulted; MA_Type.cast keeps its standard message.
    for name, kind in (('ma_type', ma_type), ('ma_type_signal', ma_type_signal)):
        if not isinstance(kind, str):
            raise LTIExceptionBadParameterValue(f'{name} must be an MA type name')
        try:
            hash(kind)
        except TypeError:
            raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
        MA_Type.cast(kind)

    return indicators.get_indicator_out_cached(
        'PPO', _cached_calculation, symbol, timeframe,
        {'period_short': period_short, 'period_long': period_long, 'period_signal': period_signal,
         'ma_type': ma_type, 'ma_type_signal': ma_type_signal, 'value': value},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow,
               period_short=12, period_long=26, period_signal=9,
               ma_type='ema', ma_type_signal='ema', value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)
    source_values = ohlcv.data[value]

    ma_type_enum = MA_Type.cast(ma_type)
    fast = _ma_on_runs(source_values, period_short, ma_type_enum)
    slow = _ma_on_runs(source_values, period_long, ma_type_enum)

    # Normalize once, on the raw averages and before any smoothing. A zero slow
    # average or an undefined fast/slow bar has no percent and stays NaN; the
    # context manager restores the caller's error policy even when a dependency
    # overwrites it globally.
    defined = np.isfinite(fast) & np.isfinite(slow) & (slow != 0)
    ppo = np.full(slow.shape, np.nan, dtype=np.float64)
    with np.errstate(divide='ignore', invalid='ignore'):
        # Divide before scaling so a representable percentage does not overflow
        # merely because the price difference times 100 exceeds float64.
        np.divide(fast - slow, slow, out=ppo, where=defined)
        ppo *= 100.0
    assert ppo.dtype == np.float64

    data = {
        'indicators': indicators,
        'parameters': {'period_short': period_short, 'period_long': period_long, 'period_signal': period_signal,
                       'ma_type': ma_type, 'ma_type_signal': ma_type_signal, 'value': value},
        'name': 'PPO',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'ppo': ppo,
        'allowed_nan': True
    }

    # A zero period_signal switches the signal row off: no extra arrays, no
    # layers and no metadata series for it. While it is positive, all three
    # rows are present even when every value is NaN.
    if period_signal > 0:
        signal = _ma_on_runs(ppo, period_signal, MA_Type.cast(ma_type_signal))
        data['signal'] = signal
        data['hist'] = ppo - signal

    return IndicatorData(data, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
