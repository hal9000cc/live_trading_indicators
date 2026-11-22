"""Shared rolling statistics kernels used by more than one indicator."""
import math

import numpy as np
import numba as nb


@nb.njit(cache=True)
def _window_standard_deviation(window, ddof):
    """Shared variance arithmetic; callers choose which observations form a window."""
    count = len(window)
    divisor = count - ddof
    if divisor <= 0:
        return np.nan

    # Keep the mean in shifted coordinates: adding the price level back can
    # round away half an ulp when two adjacent float64 values form the window.
    shift = window[0]
    total = 0.0
    correction = 0.0
    for j in range(count):
        delta = (window[j] - shift) - correction
        updated = total + delta
        correction = (updated - total) - delta
        total = updated
    mean_offset = total / count

    squared_sum = 0.0
    correction = 0.0
    for j in range(count):
        deviation = (window[j] - shift) - mean_offset
        delta = deviation * deviation - correction
        updated = squared_sum + delta
        correction = (updated - squared_sum) - delta
        squared_sum = updated
    return math.sqrt(squared_sum / divisor)


@nb.njit(cache=True)
def calc_std_deviations(values, period):
    # Legacy BollingerBands rule: window over consecutive bars, a NaN inside any
    # containing window propagates NaN, divisor N.

    values_len = len(values)

    result = np.empty(values_len)
    result[:period - 1] = np.nan
    for i in range(period, values_len + 1):
        result[i - 1] = _window_standard_deviation(values[i - period: i], 0)

    return result


@nb.njit(cache=True)
def calc_std_deviations_skip_nan(values, period, ddof):
    # Pine-like rule: the window holds the last `period` non-NaN observations up
    # to the bar inclusive, so a NaN on the current bar keeps window and result.
    # Divisor is N - ddof; zero observations below N yield NaN.

    values_len = len(values)
    result = np.empty(values_len)

    divisor = period - ddof
    if divisor <= 0:
        # period == 1 with ddof == 1 divides by zero on every bar.
        result[:] = np.nan
        return result

    window = np.empty(period)
    count = 0
    oldest = 0  # Ring position of the oldest observation, replaced by the next one.
    for i in range(values_len):
        value = values[i]
        if not np.isnan(value):
            window[oldest] = value
            oldest += 1
            if oldest == period:
                oldest = 0
            if count < period:
                count += 1

        if count < period:
            result[i] = np.nan
            continue

        result[i] = _window_standard_deviation(window, ddof)

    return result
