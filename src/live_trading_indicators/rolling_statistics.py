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


@nb.njit(inline="always")
def _centered_squared_sum(window, shift, mean_offset, start, stop):
    square0 = square1 = square2 = square3 = 0.0
    for j in range(start, stop, 4):
        deviation0 = (window[j] - shift) - mean_offset
        deviation1 = (window[j + 1] - shift) - mean_offset
        deviation2 = (window[j + 2] - shift) - mean_offset
        deviation3 = (window[j + 3] - shift) - mean_offset
        square0 += deviation0 * deviation0
        square1 += deviation1 * deviation1
        square2 += deviation2 * deviation2
        square3 += deviation3 * deviation3
    return (square0 + square1) + (square2 + square3)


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

    block_size = 256
    if stop <= block_size:
        squared_sum = _centered_squared_sum(window, shift, mean_offset, 0, stop)
    else:
        # Keep each partial sum short, then compensate across blocks so small
        # squares can accumulate even after a much larger block.
        squared_sum = correction = 0.0
        for start in range(0, stop, block_size):
            end = min(start + block_size, stop)
            delta = _centered_squared_sum(window, shift, mean_offset, start, end) - correction
            updated = squared_sum + delta
            correction = (updated - squared_sum) - delta
            squared_sum = updated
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
    if use_short_moments:
        short_stop = period - period % 4
        inverse_period = 1.0 / period
        inverse_divisor = 1.0 / divisor
    else:
        short_stop = 0
        inverse_period = inverse_divisor = 0.0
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
            # Center before accumulating moments, using two observations as
            # a cheap estimate of the level. Bound the subtraction error; a
            # poorly centered or non-finite window takes the two-pass path.
            shift = 0.5 * (window[0] + window[period - 1])
            total0 = total1 = total2 = total3 = 0.0
            square0 = square1 = square2 = square3 = 0.0
            for j in range(0, short_stop, 4):
                offset0 = window[j] - shift
                offset1 = window[j + 1] - shift
                offset2 = window[j + 2] - shift
                offset3 = window[j + 3] - shift
                total0 += offset0
                total1 += offset1
                total2 += offset2
                total3 += offset3
                square0 += offset0 * offset0
                square1 += offset1 * offset1
                square2 += offset2 * offset2
                square3 += offset3 * offset3
            total = (total0 + total1) + (total2 + total3)
            squared_sum = (square0 + square1) + (square2 + square3)
            for j in range(short_stop, period):
                offset = window[j] - shift
                total += offset
                squared_sum += offset * offset
            correction = total * (total * inverse_period)
            if correction <= squared_sum * 0.75:
                variance = (squared_sum - correction) * inverse_divisor
                if np.finfo(np.float64).tiny <= variance < math.inf:
                    result[i] = math.sqrt(variance)
                    continue

        result[i] = _window_standard_deviation(window, ddof)

    return result
