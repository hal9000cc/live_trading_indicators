"""ADX's DX smoothing length, checked against a raw-candle Wilder oracle."""

from fractions import Fraction

import numpy as np
import pandas as pd
import pytest

from live_trading_indicators import Indicators


PERIOD = 5
SMOOTHS = (2, PERIOD, 20)
PROBES = (24, 29, 37, 45)
ATOL = 1e-9


def candle_frame():
    # These first transitions exercise positive and negative DM, a tie, an
    # inside bar and a price gap. The rest alternate trends and volatility.
    high_low_close = [
        (102, 98, 100), (105, 101, 104), (103, 97, 100), (106, 94, 101),
        (105, 99, 103), (110, 107, 109), (109, 103, 105), (112, 104, 111),
    ]
    closes = (
        109, 108, 103, 98, 96, 101, 104, 113, 121, 117, 115, 118,
        109, 105, 101, 100, 104, 112, 119, 117, 111, 106, 101, 95,
        97, 96, 101, 111, 119, 121, 118, 114, 101, 103, 107, 113,
        111, 104, 96, 94,
    )
    high_low_close.extend(
        (close + 1 + (i % 4), close - 1 - (i % 3), close)
        for i, close in enumerate(closes)
    )
    high, low, close = np.array(high_low_close, dtype=float).T
    positions = np.arange(len(close))
    return pd.DataFrame({
        "time": pd.date_range("2024-03-01", periods=len(close), freq="h"),
        "open": close + np.where(positions % 2 == 0, 0.25, -0.25),
        "high": high, "low": low, "close": close, "volume": 30 + positions,
    })


def wilder(values, length):
    level = sum(values[:length]) / length
    levels = [level]
    for value in values[length:]:
        level += (value - level) / length
        levels.append(level)
    return levels


def directional_index(frame, period):
    candles = list(zip(frame.high, frame.low, frame.close))
    ranges, positive, negative = [], [], []
    for previous, current in zip(candles, candles[1:]):
        last_high, last_low, last_close = previous
        high, low, _ = current
        ranges.append(max(high, last_close) - min(low, last_close))
        up, down = high - last_high, last_low - low
        positive.append(up if up > max(down, 0) else 0)
        negative.append(down if down > max(up, 0) else 0)

    dx = []
    for tr, plus, minus in zip(*(wilder(seq, period) for seq in (ranges, positive, negative))):
        plus_di, minus_di = (100 * plus / tr, 100 * minus / tr) if tr else (0, 0)
        total = plus_di + minus_di
        dx.append(100 * abs(plus_di - minus_di) / total if total else 0)
    return dx


def expected_adx(frame, smooth):
    # A transition needs two bars. The first five transitions end at index 5;
    # the first smooth valid DX values end at index 5 + smooth - 1.
    dx = directional_index(frame, PERIOD)
    return np.array([np.nan] * (PERIOD + smooth - 1) + wilder(dx, smooth))


def test_wilder_hand_seed():
    frame = candle_frame().iloc[:8]
    # t=1..5: TR=(5,7,12,6,7), +DM=(3,0,0,0,5), -DM=(0,4,0,0,0).
    # t=6: (6,0,4) gives smoothed DM 32/25 and 36/25.
    # t=7: (8,3,0) gives smoothed DM 203/125 and 144/125.
    dx5, dx6, dx7 = Fraction(100, 3), Fraction(100, 17), Fraction(5900, 347)
    seed = (dx5 + dx6) / 2
    np.testing.assert_allclose(directional_index(frame, PERIOD), [float(x) for x in (dx5, dx6, dx7)],
                               rtol=0, atol=ATOL)
    expected = [np.nan] * 6 + [float(seed), float((seed + dx7) / 2)]
    np.testing.assert_allclose(expected_adx(frame, 2), expected, rtol=0, atol=ATOL)


@pytest.fixture
def adx_result(smooth):
    frame = candle_frame()
    result = Indicators(frame, print_log=False).ADX(period=PERIOD, smooth=smooth)
    return frame, result


@pytest.mark.parametrize("smooth", SMOOTHS)
def test_adx_axis(adx_result, record_property):
    frame, result = adx_result
    expected = frame.time.to_numpy(dtype="datetime64[ms]")
    record_property("expected_axis", str(expected.tolist()))
    record_property("actual_axis", str(result.time.tolist()))
    np.testing.assert_array_equal(result.time, expected, err_msg="ADX time axis")


@pytest.mark.parametrize("smooth", SMOOTHS)
def test_adx_validity(smooth, adx_result, record_property):
    frame, result = adx_result
    expected = expected_adx(frame, smooth)
    record_property("expected_finite_indices", str(np.flatnonzero(np.isfinite(expected)).tolist()))
    record_property("actual_finite_indices", str(np.flatnonzero(np.isfinite(result.adx)).tolist()))
    np.testing.assert_array_equal(np.isfinite(result.adx), np.isfinite(expected), err_msg="ADX finite mask")
    assert np.isnan(result.adx[: PERIOD + smooth - 1]).all(), "ADX warm-up must be NaN"


@pytest.mark.parametrize("smooth", SMOOTHS)
def test_adx_post_warmup_values(smooth, adx_result, record_property):
    frame, result = adx_result
    probes = list(PROBES)
    short, long = (expected_adx(frame, length)[probes] for length in (2, 20))
    assert np.isfinite([short, long]).all()
    assert (np.abs(short - long) > 100 * ATOL).all(), "DX smoothing probes must distinguish 2 vs 20"
    expected = expected_adx(frame, smooth)[probes]
    actual = result.adx[probes]
    record_property("probe_indices", str(PROBES))
    record_property("expected_adx", str(expected.tolist()))
    record_property("actual_adx", str(actual.tolist()))
    assert np.isfinite(actual).all(), f"ADX smooth={smooth}: nonfinite at probes {PROBES}: {actual}"
    np.testing.assert_allclose(actual, expected, rtol=0, atol=ATOL,
                               err_msg=f"ADX smooth={smooth}, positions {PROBES}")
