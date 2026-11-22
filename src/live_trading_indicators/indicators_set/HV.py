"""HV(period=10, bars_per_year=None)
Historical volatility of the close: one float64 row of annualized percent standard deviation with divisor N
over the last known logarithmic returns. Each bar divides its close by the previous close inside the raw
series before any gap filtering; the first bar and a pair with an unknown or nonpositive close give a NaN
return, while a return gap after the warmup keeps the last full window. hv = 100 * std * sqrt(bars_per_year),
drawn as a single line on its own percent panel. bars_per_year=None divides a 365-day year of a 24/7 market
by the bar duration in internal units (8760 for 1h, 365 for 1d, 365/7 for 1w) and maps the calendar 1M, 3M
and 1Y to 12, 4 and 1, independently of the loaded history length; an explicit number overrides it."""
import math
from fractions import Fraction
from numbers import Rational, Real
from types import SimpleNamespace

import numpy as np

from ..constants import TIME_UNITS_IN_ONE_DAY
from ..drawing_metadata import DrawingDeclaration, Output
from ..exceptions import *
from ..indicator_data import IndicatorData
from ..rolling_statistics import calc_std_deviations_skip_nan
from ..timeframe import Timeframe

# Validate each public request before the shared cache can match equal values of
# different types (True, 1.0 and 1 would otherwise collide on the cache key).
# The numerical calculation below still uses that cache.
no_cached = True

DRAWING = DrawingDeclaration({
    'hv': Output(unit='percent', scale='hv'),
}, (
    {'kind': 'line', 'field': 'hv', 'panel': 'HV'},
))
OUTPUT_SERIES = DRAWING.output_series()

_YEAR_IN_MS = 365 * TIME_UNITS_IN_ONE_DAY

# Calendar bars have no fixed duration, so the yearly observation count is
# declared directly; Timeframe.approx_value would give the rejected 30/91/365
# day approximation.
_CALENDAR_BARS_PER_YEAR = {Timeframe.t1M: 12.0, Timeframe.t3M: 4.0, Timeframe.t1Y: 1.0}


def _normalize_int(value, name):

    # Check the supplied object before int() can erase an unhashable subclass.
    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue(f'{name} must be hashable') from None
    if isinstance(value, np.integer) and value.dtype.kind in ('i', 'u'):
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int):
        raise LTIExceptionBadParameterValue(f'{name} must be an integer')
    return int(value)


def _normalize_bars_per_year(value):

    if value is None:
        return None

    try:
        hash(value)
    except TypeError:
        raise LTIExceptionBadParameterValue('bars_per_year must be hashable') from None

    if isinstance(value, bool) or not isinstance(value, Real):
        raise LTIExceptionBadParameterValue('bars_per_year must be a finite positive number')
    if isinstance(value, np.generic) and value.dtype.kind not in ('i', 'u', 'f'):
        raise LTIExceptionBadParameterValue('bars_per_year must be a finite positive number')

    if isinstance(value, Rational):
        if value <= 0:
            raise LTIExceptionBadParameterValue('bars_per_year must be a finite positive number')
        try:
            number = float(value)
        except OverflowError:
            return Fraction(value)
        # Subnormal conversion can discard a substantial fraction before sqrt.
        if number < np.finfo(np.float64).tiny:
            return Fraction(value)
    else:
        number = float(value)
        if isinstance(value, np.floating) and np.isfinite(value) and value > 0:
            if not math.isfinite(number) or number < np.finfo(np.float64).tiny:
                return Fraction(*value.as_integer_ratio())
    if not math.isfinite(number) or number <= 0:
        raise LTIExceptionBadParameterValue('bars_per_year must be a finite positive number') from None
    return number


def _auto_bars_per_year(timeframe):

    # A 365-day year of a 24/7 market divided by the bar duration in the same
    # internal unit, so the count never depends on the loaded history length.
    if timeframe.is_calendar:
        factor = _CALENDAR_BARS_PER_YEAR.get(timeframe)
        if factor is None:
            raise LTIExceptionBadTimeframeValue(timeframe)
        return factor
    return _YEAR_IN_MS / timeframe.value


def calc_hv(close, period, bars_per_year):

    # Numerical core over raw closes: `period` is a positive int and
    # `bars_per_year` a finite positive real, both validated by the public
    # entry. The adjacent ratios are taken before any gap filtering, and only
    # pairs of known positive closes produce a return.
    close = np.asarray(close, dtype=np.float64)
    returns = np.full(close.shape, np.nan, dtype=np.float64)

    if close.size > 1:
        pair = np.isfinite(close[:-1]) & np.isfinite(close[1:]) & (close[:-1] > 0) & (close[1:] > 0)
        # Keep ratio rounding on ordinary prices, especially nearly equal closes.
        # A finite logarithm can exist even when the ratio exceeds float64 range;
        # subnormal ratios also lose relative precision before taking the log.
        with np.errstate(over='ignore', under='ignore'):
            np.divide(close[1:], close[:-1], out=returns[1:], where=pair)
        regular = pair & np.isfinite(returns[1:]) & (returns[1:] >= np.finfo(np.float64).tiny)
        np.log(returns[1:], out=returns[1:], where=regular)
        exceptional = pair & ~regular
        returns[1:][exceptional] = np.log(close[1:][exceptional]) - np.log(close[:-1][exceptional])

    # The first bar is never a known return, so a period that long can never
    # fill a window. Guard huge Python integers before Numba conversion and
    # before any period-sized allocation.
    if period > close.size - 1:
        std = np.full(close.shape, np.nan, dtype=np.float64)
    else:
        std = calc_std_deviations_skip_nan(returns, period, 0)

    if isinstance(bars_per_year, Rational):
        # A finite rational may exceed float64 even when its square root and
        # final HV fit. Divide only after scaling the exact ratio near one.
        numerator = int(bars_per_year.numerator)
        denominator = int(bars_per_year.denominator)
        exponent = numerator.bit_length() - denominator.bit_length()
        exponent -= exponent % 2
        if exponent >= 0:
            mantissa = numerator / (denominator << exponent)
        else:
            mantissa = (numerator << -exponent) / denominator
        return np.ldexp(100.0 * std * math.sqrt(mantissa), exponent // 2)
    return 100.0 * std * math.sqrt(bars_per_year)


def get_indicator_out(indicators, symbol, timeframe, time_begin, time_end, period=10, bars_per_year=None):

    period = _normalize_int(period, 'period')
    if period < 1:
        raise LTIExceptionBadParameterValue('period must be a positive integer')

    bars_per_year = _normalize_bars_per_year(bars_per_year)

    return indicators.get_indicator_out_cached(
        'HV', _cached_calculation, symbol, timeframe,
        {'period': period, 'bars_per_year': bars_per_year}, time_begin, time_end)


def _calculate(indicators, symbol, timeframe, out_for_grow, period=10, bars_per_year=None):

    ohlcv = indicators.OHLCV.full_data(symbol, timeframe)

    factor = _auto_bars_per_year(timeframe) if bars_per_year is None else bars_per_year
    hv = calc_hv(ohlcv.data['close'], period, factor)
    assert hv.dtype == np.float64

    return IndicatorData({
        'indicators': indicators,
        'parameters': {'period': period, 'bars_per_year': bars_per_year},
        'name': 'HV',
        'output_series': OUTPUT_SERIES,
        'symbol': symbol,
        'timeframe': timeframe,
        'time': ohlcv.time,
        'hv': hv,
        'allowed_nan': True
    }, drawing=DRAWING)


_cached_calculation = SimpleNamespace(get_indicator_out=_calculate)
