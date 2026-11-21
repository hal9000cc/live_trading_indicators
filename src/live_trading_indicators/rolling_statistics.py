"""Shared rolling statistics kernels used by more than one indicator."""
import math

import numpy as np
import numba as nb


@nb.njit(cache=True)
def calc_std_deviations(values, period):
    # Legacy BollingerBands rule: window over consecutive bars, a NaN inside any
    # containing window propagates NaN, divisor N. Moved here unchanged.

    values_len = len(values)

    result = np.empty(values_len)
    result[:period - 1] = np.nan
    for i in range(period, values_len + 1):
        result[i - 1] = values[i - period: i].std()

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

        # Two passes with a shift keep a small spread at a large level exact.
        shift = window[0]
        total = 0.0
        for j in range(period):
            total += window[j] - shift
        mean = shift + total / period

        squared_sum = 0.0
        for j in range(period):
            deviation = window[j] - mean
            squared_sum += deviation * deviation

        result[i] = math.sqrt(squared_sum / divisor)

    return result
