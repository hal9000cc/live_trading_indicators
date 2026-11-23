"""Shared pivot confirmation core extracted from the accepted TASK-051 ZigZag.

The corner and move tests below implement the TradingView/ZigZag confirmation order for the
window k = max(2, pivot_legs // 2): a corner at bar `j` is confirmed on bar `j + k`, the high
corner is handled before the low one so a single wide candle can keep both prices, and a
stronger corner of the same kind moves the last pivot while an opposite corner needs a move of
at least `threshold` from the last price (units stay fractions of the price).

ZigZag keeps its constant `delta` and its accepted pivot rows. FibonacciRetracement reuses the
same confirmation primitives with a per-bar threshold in fractions, deviation * ATR(10)[t] /
close[t], and reads the last two accepted pivots A/B on the confirmation bar. A NaN threshold
(while ATR is warming up) makes the opposite corner fail the minimum move, exactly as Pine
ta.atr returns na there, while the first pivot and same-kind moves remain unaffected.
"""

import numpy as np
from numba import njit


@njit(cache=True)
def pivot_legs_corner(series, j, k, want_high):

    # NaN in the candidate or in either window rejects the corner.
    price = series[j]
    for i in range(j - k, j):
        if want_high:
            if not (price > series[i]):
                return False
        elif not (price < series[i]):
            return False

    for i in range(j + 1, j + k + 1):
        if want_high:
            if not (price >= series[i]):
                return False
        elif not (price <= series[i]):
            return False

    return True


@njit(cache=True)
def pivot_legs_enough_move(price, base, want_type, delta):

    # Reference move of TradingView/ZigZag for a nonzero base: (price - base) / abs(base).
    if base != 0.0:
        change = (price - base) / abs(base)
    elif price != base:
        change = np.inf if price > base else -np.inf
    else:
        change = 0.0

    return change >= delta if want_type > 0 else change <= -delta


@njit(cache=True)
def pivot_legs_take(price, has_point, last_type, last_price, want_type, delta):

    if not has_point:
        return True

    if last_type == want_type:
        return price > last_price if want_type > 0 else price < last_price

    return pivot_legs_enough_move(price, last_price, want_type, delta)


@njit(cache=True)
def confirm_last_two_pivots(high, low, k, thresholds, a_price, b_price):

    # One pass over history. On the confirmation bar t the loop keeps the last accepted pivot B
    # and, once an opposite pivot has been accepted, the pivot A that starts the last segment.
    # `a_price` and `b_price` are written only when both points are known, so every row before
    # the second accepted point stays NaN; between events the same A and B are carried forward.
    # `thresholds[t]` may be NaN while ATR is not ready, which keeps the opposite corner out.
    n_bars = len(high)
    has_point = False
    last_type = 0
    last_price = 0.0
    has_a = False
    a = 0.0

    for t in range(2 * k, n_bars):
        j = t - k
        threshold = thresholds[t]

        if pivot_legs_corner(high, j, k, True):
            price = high[j]
            if pivot_legs_take(price, has_point, last_type, last_price, 1, threshold):
                if has_point and last_type == -1:
                    a = last_price
                    has_a = True
                last_type = 1
                last_price = price
                has_point = True

        if pivot_legs_corner(low, j, k, False):
            price = low[j]
            if pivot_legs_take(price, has_point, last_type, last_price, -1, threshold):
                if has_point and last_type == 1:
                    a = last_price
                    has_a = True
                last_type = -1
                last_price = price
                has_point = True

        if has_a:
            a_price[t] = a
            b_price[t] = last_price
