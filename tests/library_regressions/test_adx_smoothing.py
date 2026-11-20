import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti

from .helpers import FIELDS


PERIOD = 5
ATOL = 1e-10
PROBES = [31, 47, 65, 83]


@pytest.fixture
def adx_frame():
    steps = [3, 1, 4, -2, -5, -1, -3, 2, 5, -4, 1, 2, -2, 4, -1, -5, 3]
    moves = np.resize(steps, 100)
    close = 100.0 + np.cumsum(moves)
    open_ = close - moves
    return pd.DataFrame({
        "time": pd.date_range("2024-01-01", periods=len(close), freq="h"),
        "open": open_,
        "high": np.maximum(open_, close) + 1 + np.arange(len(close)) % 4,
        "low": np.minimum(open_, close) - 1 - np.arange(len(close)) % 3,
        "close": close,
        "volume": 10 + np.arange(len(close)) % 7,
    }, columns=FIELDS)


def wilder_means(values, length):
    # Use one full window for the initial mean, then replace 1/length of it per sample.
    value = sum(values[:length]) / length
    yield value
    for sample in values[length:]:
        value += (sample - value) / length
        yield value


def reference_adx(frame, period, smooth):
    tr, plus, minus = [], [], []
    rows = list(frame[["high", "low", "close"]].itertuples(index=False, name=None))
    for (prior_high, prior_low, prior_close), (high, low, _) in zip(rows, rows[1:]):
        tr.append(max(high - low, abs(high - prior_close), abs(low - prior_close)))
        up, down = high - prior_high, prior_low - low
        plus.append(up if up > max(0, down) else 0.0)
        minus.append(down if down > max(0, up) else 0.0)

    dx = []
    for atr, plus_dm, minus_dm in zip(
        wilder_means(tr, period), wilder_means(plus, period), wilder_means(minus, period)
    ):
        plus_di, minus_di = 100 * plus_dm / atr, 100 * minus_dm / atr
        total = plus_di + minus_di
        dx.append(100 * abs(plus_di - minus_di) / total if total else 0.0)

    # No previous close/high/low exists at row 0. The first DX is at row period;
    # the first ADX needs smooth DX observations, so it is at period + smooth - 1.
    expected = np.full(len(frame), np.nan)
    expected[period + smooth - 1:] = list(wilder_means(dx, smooth))
    return expected


@pytest.fixture
def adx_pool(adx_frame, clear_data):
    return lti.Indicators(adx_frame, **clear_data, print_log=False)


@pytest.fixture(params=[2, 20, PERIOD], ids=["smooth-2", "smooth-20", "smooth-equals-period"])
def smooth(request):
    return request.param


def test_adx_source_axis(adx_frame, adx_pool, smooth):
    actual = adx_pool.ADX(period=PERIOD, smooth=smooth, ma_type="mma")
    np.testing.assert_array_equal(actual.time, adx_frame.time.to_numpy(dtype="datetime64[ms]"))


def test_adx_wilder_validity_mask(adx_frame, adx_pool, smooth, request):
    expected = reference_adx(adx_frame, PERIOD, smooth)
    observed = np.isfinite(adx_pool.ADX(period=PERIOD, smooth=smooth, ma_type="mma").adx)
    request.node.user_properties.append(("first_finite_index", str(np.flatnonzero(observed)[:1].tolist())))
    np.testing.assert_array_equal(observed, np.isfinite(expected))


def test_adx_values_match_wilder(adx_frame, adx_pool, smooth):
    expected = reference_adx(adx_frame, PERIOD, smooth)
    observed = adx_pool.ADX(period=PERIOD, smooth=smooth, ma_type="mma").adx
    # Compare values after both requested windows have warmed up, independently of the mask test.
    start = PERIOD + 20 - 1
    np.testing.assert_allclose(observed[start:], expected[start:], rtol=0, atol=ATOL, equal_nan=False)


def test_adx_reference_separates_smoothing_windows(adx_frame, request):
    fast, slow = (reference_adx(adx_frame, PERIOD, smooth)[PROBES] for smooth in (2, 20))
    request.node.user_properties.extend([("reference_smooth_2", str(fast.tolist())),
                                         ("reference_smooth_20", str(slow.tolist()))])
    assert np.all(np.isfinite(fast) & np.isfinite(slow))
    assert np.all(np.abs(fast - slow) > ATOL)


def test_adx_smooth_changes_values(adx_pool):
    fast, slow = (adx_pool.ADX(period=PERIOD, smooth=smooth, ma_type="mma").adx[PROBES] for smooth in (2, 20))
    assert np.all(np.isfinite(fast) & np.isfinite(slow))
    assert np.all(np.abs(fast - slow) > ATOL), f"ADX at {PROBES}: smooth=2 {fast!r}, smooth=20 {slow!r}"
