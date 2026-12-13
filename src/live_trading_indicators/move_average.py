import numpy as np
from numba import njit
from enum import Enum
from .constants import PRICE_TYPE
from .exceptions import *


class MA_Type(Enum):

    ema = 1
    sma = 2
    mma = 3
    ema0 = 4
    mma0 = 5
    wma = 6
    emaw = 7
    mmaw = 8

    @staticmethod
    def cast(str_value):

        if str_value == 'ema':
            return MA_Type.ema
        if str_value == 'sma':
            return MA_Type.sma
        if str_value == 'mma':
            return MA_Type.mma
        if str_value == 'ema0':
            return MA_Type.ema0
        if str_value == 'mma0':
            return MA_Type.mma0
        if str_value == 'wma':
            return MA_Type.wma
        if str_value == 'emaw':
            return MA_Type.emaw
        if str_value == 'mmaw':
            return MA_Type.mmaw

        raise ValueError(f'Unknown move average type: {str_value}')


@njit(cache=True)
def get_first_index_not_nan(values):

    for i, value in enumerate(values):
        if not np.isnan(values[i]):
            return i

    return len(values)


@njit(cache=True)
def ema_calculate(source_values, alpha, first_value=np.nan, start=0):

    alpha_n = 1.0 - alpha

    if np.isnan(first_value):
        # skip first nans
        for i, value in enumerate(source_values):
            ema_value = source_values[i]
            if not np.isnan(ema_value):
                start = i
                break
        else:
            ema_value = source_values[start]
    else:
        ema_value = first_value

    result = np.empty(len(source_values), dtype=float)
    result[: start] = np.nan
    result[start] = ema_value

    for i in range(start + 1, len(source_values)):
        ema_value = source_values[i] * alpha + ema_value * alpha_n
        result[i] = ema_value

    return result


def sma_calculate(source_values, period):

    if period == 1:
        return source_values

    data_len = len(source_values)
    if data_len < period:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {period}')

    weights = np.ones(period, dtype=source_values.dtype) / period

    out = np.convolve(source_values, weights)[:-period+1]
    out[:period - 1] = np.nan

    return out


def iema_calculate(source_values, period, alpha):

    start = get_first_index_not_nan(source_values)

    data_len = len(source_values)
    if data_len < start + period:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {start + period}')

    first_value = source_values[start: start + period].sum() / period
    return ema_calculate(source_values, alpha, first_value, start + period - 1)


@njit(cache=True)
def ema_warmup_init(source_values, period, start):

    # Sequential mean over the first `period` observations: at step i the new value gets
    # weight 1 / (i + 1). Bit-identical to pyita 9ab9f15, deliberately not a batch sum:
    # the two forms diverge on order-sensitive inputs.
    init_ema = source_values[start]

    for i in range(1, period):
        k = 1.0 / (i + 1)
        init_ema = source_values[start + i] * k + init_ema * (1.0 - k)

    return init_ema


def ema_warmup_calculate(source_values, period, alpha):

    start = get_first_index_not_nan(source_values)

    if start >= len(source_values):
        return np.full(len(source_values), np.nan, dtype=np.float64)

    data_len = len(source_values)
    if data_len < start + period:
        raise LTIExceptionTooLittleData(f'data length {data_len} < {start + period}')

    first_value = ema_warmup_init(source_values, period, start)
    return ema_calculate(source_values, alpha, first_value, start + period - 1)


def wma_calculate(source_values, period):

    # The window is the last `period` observations that are not NaN, never the last
    # `period` bars: oldest weight 1, newest weight `period`, divisor period(period+1)/2.
    # MA forwards NumPy integer scalars too. Promote before products, negative
    # steps or bounds can overflow in their narrow signed/unsigned dtype.
    if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
        period = int(period)
    assert period >= 1

    values = np.asarray(source_values, dtype=np.float64)
    data_len = len(values)

    # A history shorter than the period never warms up. Answer before building any
    # array whose length depends on the period, so a huge period allocates nothing.
    if data_len < period:
        return np.full(data_len, np.nan, dtype=np.float64)

    known = ~np.isnan(values)
    known_count = int(known.sum())
    if known_count < period:
        return np.full(data_len, np.nan, dtype=np.float64)

    # np.convolve pairs the first coefficient with the newest sample of every window,
    # so the weights 1..N in oldest-to-newest order are passed in reversed order.
    divisor = period * (period + 1) / 2
    reversed_weights = np.arange(period, 0, -1, dtype=np.float64)

    if known_count == data_len:
        out = np.empty(data_len, dtype=np.float64)
        out[:period - 1] = np.nan
        out[period - 1:] = np.convolve(values, reversed_weights, mode='valid') / divisor
        return out

    # NaN bars keep the window of the preceding observations: the sums run over the
    # compressed known series and each result is carried forward across the gaps.
    positions = np.flatnonzero(known)
    results = np.empty(known_count, dtype=np.float64)
    results[:period - 1] = np.nan
    results[period - 1:] = np.convolve(values[positions], reversed_weights, mode='valid') / divisor

    bar_results = np.full(data_len, np.nan, dtype=np.float64)
    bar_results[positions] = results
    carry = np.maximum.accumulate(np.where(np.isnan(bar_results), -1, np.arange(data_len)))
    return np.where(carry >= 0, bar_results[np.clip(carry, 0, None)], np.nan)


def ma_calculate(source_values, period, ma_type):

    if ma_type == MA_Type.sma:
        return sma_calculate(source_values, period)
    if ma_type == MA_Type.wma:
        return wma_calculate(source_values, period)
    if ma_type == MA_Type.ema0:
        alpha = 2.0 / (period + 1)
        return ema_calculate(source_values, alpha)
    if ma_type == MA_Type.mma0:
        alpha = 1.0 / period
        return ema_calculate(source_values, alpha)
    if ma_type == MA_Type.ema:
        alpha = 2.0 / (period + 1)
        return iema_calculate(source_values, period, alpha)
    if ma_type == MA_Type.mma:
        alpha = 1.0 / period
        return iema_calculate(source_values, period, alpha)
    if ma_type == MA_Type.emaw:
        if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
            period = int(period)
        alpha = 2.0 / (period + 1)
        return ema_warmup_calculate(source_values, period, alpha)
    if ma_type == MA_Type.mmaw:
        if isinstance(period, np.integer) and period.dtype.kind in ('i', 'u'):
            period = int(period)
        alpha = 1.0 / period
        return ema_warmup_calculate(source_values, period, alpha)

    raise ValueError(f'Bad ma_type value: {ma_type}')

