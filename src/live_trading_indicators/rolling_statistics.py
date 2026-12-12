"""Shared rolling statistics kernels used by more than one indicator."""
import math

import numpy as np
import numba as nb


@nb.njit(cache=True)
def _scaled_window_standard_deviation(window, ddof):
    # Legacy Bands accepts multidimensional and strided windows; std() flattens them.
    count = window.size
    divisor = count - ddof
    if divisor <= 0:
        return np.nan

    # A common float64-component accumulator also accepts legacy boolean and
    # complex arrays. Convert before subtraction to avoid unsigned wraparound.
    # Keep the mean relative to a shift, so half an ulp of the price is retained.
    shift = np.complex128(window.flat[0])
    if not math.isfinite(shift.real) or not math.isfinite(shift.imag):
        return np.nan
    largest_offset = 0.0
    largest_value = max(abs(shift.real), abs(shift.imag))
    for j in range(count):
        value = np.complex128(window.flat[j])
        if not math.isfinite(value.real) or not math.isfinite(value.imag):
            return np.nan
        offset = value - shift
        largest_offset = max(largest_offset, abs(offset.real), abs(offset.imag))
        largest_value = max(largest_value, abs(value.real), abs(value.imag))
    if largest_offset == 0.0:
        return 0.0
    if not math.isfinite(largest_offset):
        # Opposite finite extremes can overflow the initial subtraction.
        shift = 0.0j
        largest_offset = largest_value

    # Power-of-two scaling is exact, including when the scale itself would
    # overflow/underflow. Squaring the normalized offsets keeps the norm finite;
    # restore its exponent only after taking the square root.
    _, exponent = math.frexp(largest_offset)
    total = 0.0j
    correction = 0.0j
    for j in range(count):
        difference = np.complex128(window.flat[j]) - shift
        offset = complex(math.ldexp(difference.real, -exponent),
                         math.ldexp(difference.imag, -exponent))
        delta = offset - correction
        updated = total + delta
        correction = (updated - total) - delta
        total = updated
    mean_offset = total / count

    squared_sum = 0.0
    correction = 0.0
    for j in range(count):
        difference = np.complex128(window.flat[j]) - shift
        offset = complex(math.ldexp(difference.real, -exponent),
                         math.ldexp(difference.imag, -exponent))
        deviation = offset - mean_offset
        # Complex variance uses squared magnitude; real inputs have zero imaginary part.
        delta = (deviation.real * deviation.real + deviation.imag * deviation.imag) - correction
        updated = squared_sum + delta
        correction = (updated - squared_sum) - delta
        squared_sum = updated
    return math.ldexp(math.sqrt(squared_sum / divisor), exponent)


def _float64_window_standard_deviation(window, ddof):
    count = len(window)
    divisor = count - ddof
    if divisor <= 0 or count == 0:
        return np.nan

    # Keep the mean relative to the shift to preserve sub-ulp differences.
    # Independent partial sums shorten the dependency chains in both passes.
    shift = window[0]
    stop = count - count % 4
    total0 = total1 = total2 = total3 = 0.0
    for j in range(0, stop, 4):
        total0 += window[j] - shift
        total1 += window[j + 1] - shift
        total2 += window[j + 2] - shift
        total3 += window[j + 3] - shift
    total = (total0 + total1) + (total2 + total3)
    for j in range(stop, count):
        total += window[j] - shift
    mean_offset = total / count

    square0 = square1 = square2 = square3 = 0.0
    for j in range(0, stop, 4):
        deviation0 = (window[j] - shift) - mean_offset
        deviation1 = (window[j + 1] - shift) - mean_offset
        deviation2 = (window[j + 2] - shift) - mean_offset
        deviation3 = (window[j + 3] - shift) - mean_offset
        square0 += deviation0 * deviation0
        square1 += deviation1 * deviation1
        square2 += deviation2 * deviation2
        square3 += deviation3 * deviation3
    squared_sum = (square0 + square1) + (square2 + square3)
    for j in range(stop, count):
        deviation = (window[j] - shift) - mean_offset
        squared_sum += deviation * deviation
    variance = squared_sum / divisor
    if np.finfo(np.float64).tiny <= variance < math.inf:
        return math.sqrt(variance)

    if squared_sum == 0.0:
        # Squaring tiny deviations can also produce zero.
        for j in range(1, count):
            if window[j] != shift:
                break
        else:
            return 0.0

    # The scaled path also handles non-finite observations and offset overflow.
    return _scaled_window_standard_deviation(window, ddof)


def _window_standard_deviation(window, ddof):
    """Shared variance arithmetic; callers choose which observations form a window."""
    return _scaled_window_standard_deviation(window, ddof)


@nb.extending.overload(_window_standard_deviation, inline='always')
def _select_window_standard_deviation(window, ddof):
    if window.ndim == 1 and window.dtype == nb.types.float64:
        return _float64_window_standard_deviation
    return _window_standard_deviation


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
    use_short_moments = 0 < period <= 16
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

        if use_short_moments:
            # A single pass suffices for short windows with a small mean, such
            # as log returns. Bound cancellation by retaining at least 7/8 of
            # the sum of squares. Near-flat prices use the centered path below.
            total = 0.0
            squared_sum = 0.0
            for j in range(period):
                observation = window[j]
                total += observation
                squared_sum += observation * observation
            correction = total * (total / period)
            if correction <= squared_sum * 0.125:
                variance = (squared_sum - correction) / divisor
                if np.finfo(np.float64).tiny <= variance < math.inf:
                    result[i] = math.sqrt(variance)
                    continue

        result[i] = _window_standard_deviation(window, ddof)

    return result
