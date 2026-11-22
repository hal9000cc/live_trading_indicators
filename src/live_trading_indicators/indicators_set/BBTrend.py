"""BBTrend(period_short=20, period_long=50, deviation=2.0, value='close')
Bollinger Band Trend: 100 * (abs(short_low - long_low) - abs(short_up - long_up)) / short_middle, in percent."""
from copy import copy
from numbers import Rational, Real
from types import SimpleNamespace

import numpy as np

from ..indicator_data import IndicatorData
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'bbtrend': Output(unit='percent', scale='bbtrend'),
}, (
    {'kind': 'bars', 'field': 'bbtrend'},
    {'kind': 'level', 'scale': 'bbtrend', 'value': 0},
))
OUTPUT_SERIES = DRAWING.output_series()

_VALUE_FIELDS = ('open', 'high', 'low', 'close', 'volume')


def _period(name, value):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise LTIExceptionBadParameterValue(f'{name} must be a positive integer')

    # A plain Python int keeps signed and unsigned NumPy inputs exact and keeps a
    # huge value out of the cache key as an exotic hashable subclass.
    return int(value)


def _deviation(name, value):

    # One finite real multiplier for both band pairs, from 0.001 on, like the
    # built-in BBTrend. Strings and other objects are never converted; bool and
    # exotic hash-equal types are separated before the numeric cache is consulted.
    # A huge integer that no float64 can hold is not a finite real here either.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, bool) or isinstance(value, np.bool_):
        raise LTIExceptionBadParameterValue(f'{name} must be a finite real number')
    if isinstance(value, np.timedelta64) or not isinstance(value, (Real, np.floating)):
        raise LTIExceptionBadParameterValue(f'{name} must be a finite real number')
    if isinstance(value, Rational):
        numerator, denominator = int(value.numerator), int(value.denominator)
    else:
        if not np.isfinite(value):
            raise LTIExceptionBadParameterValue(f'{name} must be a finite real number')
        numerator, denominator = value.as_integer_ratio()
    if numerator * 1000 < denominator:
        raise LTIExceptionBadParameterValue(f'{name} must be at least 0.001')
    try:
        number = float(value)
    except OverflowError:
        raise LTIExceptionBadParameterValue(f'{name} must be a finite real number') from None
    if not np.isfinite(number) or number < 0.001:
        raise LTIExceptionBadParameterValue(f'{name} must be a finite real number of at least 0.001')

    return number


class _BandSnapshot:
    """Run the existing Bands proxy against one captured history, without touching the shared pool."""

    def __init__(self, owner, ohlcv):
        self.owner = owner
        self.OHLCV = SimpleNamespace(full_data=lambda *args, **kwargs: ohlcv)
        self.BollingerBands = copy(owner.BollingerBands)
        self.BollingerBands.indicators = self

    def __getattr__(self, name):
        return getattr(self.owner, name)

    def get_indicator_out(self, name, module, symbol, timeframe, kwargs, time_begin, time_end):
        return module.get_indicator_out(self, symbol, timeframe, None, **kwargs)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end,
                      period_short=20, period_long=50, deviation=2.0, value='close'):

    period_short = _period('period_short', period_short)
    period_long = _period('period_long', period_long)
    deviation = _deviation('deviation', deviation)

    if not isinstance(value, str) or value not in _VALUE_FIELDS:
        raise LTIExceptionBadParameterValue(f"value must be one of {', '.join(_VALUE_FIELDS)}")
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('value must be hashable') from None

    return indicators.get_indicator_out_cached(
        'BBTrend', _cached_calculation, symbol, timeframe,
        {'period_short': period_short, 'period_long': period_long, 'deviation': deviation, 'value': value},
        time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow,
               period_short=20, period_long=50, deviation=2.0, value='close'):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    # A window longer than the whole history has no defined pair of bands: the
    # row stays all NaN of the same length and an oversized period never reaches
    # the kernels of the nested BollingerBands.
    if len(ohlcv) < period_short or len(ohlcv) < period_long:
        time = ohlcv.time
        bbtrend = np.full(len(ohlcv), np.nan, dtype=np.float64)
    else:
        snapshot = _BandSnapshot(indicators, ohlcv)
        # BollingerBands sets np.seterr and does not restore it. np.errstate captures
        # the caller's complete np.geterr() on entry and returns it even when the
        # dependency overwrites the global state or raises; it also quiets the band
        # gaps and the percent division, whose non-finite outcomes are NaN by rule.
        with np.errstate(divide='ignore', invalid='ignore', over='ignore', under='ignore'):
            # The two published BollingerBands are the only band source: each runs
            # its own SMA and population standard deviation over the full history
            # for one shared value and deviation.
            short_bands = snapshot.BollingerBands.full_data(
                symbol, timeframe, period=period_short, deviation=deviation, ma_type='sma', value=value)
            long_bands = snapshot.BollingerBands.full_data(
                symbol, timeframe, period=period_long, deviation=deviation, ma_type='sma', value=value)

            bars_count = len(ohlcv)
            time = ohlcv.time
            lower_short = short_bands.down_line[:bars_count]
            upper_short = short_bands.up_line[:bars_count]
            middle_short = short_bands.mid_line[:bars_count]
            lower_long = long_bands.down_line[:bars_count]
            upper_long = long_bands.up_line[:bars_count]

            # A zero short middle line or any undefined band edge has no percent;
            # identical bands over a nonzero middle line divide to exactly zero.
            defined = (np.isfinite(lower_short) & np.isfinite(upper_short) & np.isfinite(middle_short)
                       & np.isfinite(lower_long) & np.isfinite(upper_long) & (middle_short != 0))
            bbtrend = np.full(bars_count, np.nan, dtype=np.float64)
            # Divide before scaling so a representable percent does not overflow
            # merely because the difference of the two gaps times 100 exceeds float64.
            np.divide(np.abs(lower_short - lower_long) - np.abs(upper_short - upper_long),
                      middle_short, out=bbtrend, where=defined)
            bbtrend *= 100.0

            # Finite opposite-sign edges can overflow their subtraction. Halving
            # first bounds both distances; frexp keeps percent scaling until the
            # final rounding, even for a very small or very large denominator.
            exceptional = defined & ~np.isfinite(bbtrend)
            if exceptional.any():
                gap = (np.abs(lower_short[exceptional] * 0.5 - lower_long[exceptional] * 0.5)
                       - np.abs(upper_short[exceptional] * 0.5 - upper_long[exceptional] * 0.5))
                nm, ne = np.frexp(gap)
                dm, de = np.frexp(middle_short[exceptional])
                bbtrend[exceptional] = np.ldexp((nm / dm) * 200.0, ne - de)

        # Gaps that overflow the finite band inputs are not a defined percent
        # either: only finite rows are published, everything else stays NaN.
        bbtrend[~np.isfinite(bbtrend)] = np.nan

    assert bbtrend.dtype == np.float64

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period_short': period_short, 'period_long': period_long,
                       'deviation': deviation, 'value': value},
        'name': 'BBTrend',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': time,
        'bbtrend': bbtrend,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
