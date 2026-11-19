"""Public ADX regression on the two changing-direction inputs from TASK-014.

Provenance for both inputs and the scalar Wilder seed/recurrence:
9facb4213ddc4a612757af4e772013d077faaba0, tests/library_regressions/
  test_adx_smoothing.py:15-61 (100 bars, original atol 1e-10)
  test_independent_adx.py:18-89 (48 bars, original atol 1e-9 and hand seed)
"""

from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

from live_trading_indicators import Indicators
from live_trading_indicators.exceptions import LTIExceptionBadParameterValue


WINDOWS = [(2, 6), (5, 9), (20, 24)]
SERIES = ("adx", "p_di", "m_di")


def trend_steps_frame():
    steps = [3, 1, 4, -2, -5, -1, -3, 2, 5, -4, 1, 2, -2, 4, -1, -5, 3]
    moves = np.resize(steps, 100)
    close = 100.0 + np.cumsum(moves)
    open_ = close - moves
    positions = np.arange(len(close))
    return pd.DataFrame({
        "time": pd.date_range("2024-01-01", periods=len(close), freq="h"),
        "open": open_,
        "high": np.maximum(open_, close) + 1 + positions % 4,
        "low": np.minimum(open_, close) - 1 - positions % 3,
        "close": close,
        "volume": 10 + positions % 7,
    })


def mixed_candles_frame():
    # The first transitions include both DM directions, a tie, an inside
    # bar and a gap. Subsequent candles change trend and volatility.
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
        (close + 1 + i % 4, close - 1 - i % 3, close)
        for i, close in enumerate(closes)
    )
    high, low, close = np.array(high_low_close, dtype=float).T
    positions = np.arange(len(close))
    return pd.DataFrame({
        "time": pd.date_range("2024-03-01", periods=len(close), freq="h"),
        "open": close + np.where(positions % 2 == 0, 0.25, -0.25),
        "high": high, "low": low, "close": close, "volume": 30 + positions,
    })


@pytest.fixture(params=[
    pytest.param((trend_steps_frame, 1e-10), id="trend-steps"),
    pytest.param((mixed_candles_frame, 1e-9), id="mixed-candles"),
])
def candles(request):
    frame, atol = request.param
    return frame(), atol


def wilder(samples, length):
    level = sum(samples[:length]) / length
    means = [level]
    for sample in samples[length:]:
        level += (sample - level) / length
        means.append(level)
    return means


def rolling_mean(samples, length):
    return [sum(samples[end - length:end]) / length
            for end in range(length, len(samples) + 1)]


def directional_samples(frame):
    rows = list(zip(frame.high, frame.low, frame.close))
    high0, low0, _ = rows[0]
    tr, plus, minus = [high0 - low0], [], []
    for (prior_high, prior_low, prior_close), (high, low, _) in zip(rows, rows[1:]):
        tr.append(max(high, prior_close) - min(low, prior_close))
        up, down = high - prior_high, prior_low - low
        plus.append(up if up > max(down, 0) else 0)
        minus.append(down if down > max(up, 0) else 0)
    return tr, plus, minus


def direction_and_strength(frame, period, mean):
    tr, plus, minus = directional_samples(frame)
    plus_dm, minus_dm = mean(plus, period), mean(minus, period)
    # ATR uses bar 0 and reaches its seed one bar before DM. Align it with
    # the first DM mean at bar period. The common ATR denominator cancels in DX.
    atr = wilder(tr, period)[1:]
    p_di = [100 * dm / span for dm, span in zip(plus_dm, atr)]
    m_di = [100 * dm / span for dm, span in zip(minus_dm, atr)]
    dx = [100 * abs(up - down) / (up + down) if up + down else 0
          for up, down in zip(plus_dm, minus_dm)]
    return p_di, m_di, dx


def reference(frame, period, smooth, mean=wilder):
    p_di, m_di, dx = direction_and_strength(frame, period, mean)
    return {
        "adx": padded(mean(dx, smooth), period + smooth - 1),
        "p_di": padded(p_di, period),
        "m_di": padded(m_di, period),
    }


def padded(values, first):
    return np.array([np.nan] * first + values)


def assert_mask(actual, expected, label):
    np.testing.assert_array_equal(np.isnan(actual), np.isnan(expected), err_msg=f"{label} NaN mask")
    np.testing.assert_array_equal(np.isfinite(actual), np.isfinite(expected), err_msg=f"{label} finite mask")


def assert_series(actual, expected, label, atol):
    assert_mask(actual, expected, label)
    finite = np.isfinite(expected)
    np.testing.assert_allclose(actual[finite], expected[finite], rtol=0, atol=atol, err_msg=label)


def assert_axis(actual, frame):
    np.testing.assert_array_equal(actual, frame.time.to_numpy(dtype="datetime64[ms]"))


def assert_parameters(actual, period, smooth, ma_type="mma"):
    assert {key: actual.get(key) for key in ("period", "smooth", "ma_type")} == {
        "period": period, "smooth": smooth, "ma_type": ma_type,
    }


def test_hand_seed():
    frame = mixed_candles_frame().iloc[:8]
    # Bars 1..5: TR=(5,7,12,6,7), +DM=(3,0,0,0,5), -DM=(0,4,0,0,0).
    # ATR seed at bar 4 includes TR[0]=4, so ATR[5]=171/25.
    # DM seed at bar 5 is 8/5 and 4/5. DX at bars 5..7 is as below.
    dx5, dx6, dx7 = Fraction(100, 3), Fraction(100, 17), Fraction(5900, 347)
    seed = (dx5 + dx6) / 2
    expected = reference(frame, 5, 2)
    _, _, dx = direction_and_strength(frame, 5, wilder)
    np.testing.assert_allclose(dx, [float(dx5), float(dx6), float(dx7)], rtol=0, atol=1e-10)
    assert_series(expected["adx"],
                  padded([float(seed), float((seed + dx7) / 2)], 6), "hand ADX", 1e-10)
    assert expected["p_di"][5] == pytest.approx(float(Fraction(4000, 171)), rel=0, abs=1e-10)
    assert expected["m_di"][5] == pytest.approx(float(Fraction(2000, 171)), rel=0, abs=1e-10)


@pytest.mark.parametrize(("smooth", "first"), WINDOWS)
def test_wilder_warmup(candles, smooth, first, record_property):
    frame, _ = candles
    result = Indicators(frame, print_log=False).ADX(period=5, smooth=smooth, ma_type="mma")
    actual = np.flatnonzero(np.isfinite(result.adx))
    record_property("expected_first_finite", first)
    record_property("actual_first_finite", str(actual[:1].tolist()))
    assert actual[:1].tolist() == [first]
    assert_mask(result.adx, reference(frame, 5, smooth)["adx"], "ADX")


@pytest.mark.parametrize("smooth", [2, 5, 20])
def test_wilder_values(candles, smooth, record_property):
    frame, atol = candles
    result = Indicators(frame, print_log=False).ADX(period=5, smooth=smooth, ma_type="mma")
    expected = reference(frame, 5, smooth)["adx"]
    # Diagnose wrong smoothing even if the warm-up is also wrong, on the
    # suffix where all three windows should already produce finite values.
    common = 24
    record_property("actual_adx_at_24", float(result.adx[common]))
    record_property("expected_adx_at_24", float(expected[common]))
    np.testing.assert_allclose(result.adx[common:], expected[common:], rtol=0, atol=atol, equal_nan=False)
    assert_series(result.adx, expected, "ADX including seed", atol)


@pytest.mark.parametrize("windows", [(2, 5, 20), (20, 5, 2)], ids=["short-first", "long-first"])
def test_shared_and_independent_pools(candles, windows, lti_environment, record_property):
    frame, atol = candles
    shared = Indicators(frame, print_log=False)
    pooled = {smooth: shared.ADX(period=5, smooth=smooth) for smooth in windows}
    # This node also serves as the preflight through the accepted bootstrap.
    for name in (Indicators.__module__, f"{Indicators.__module__}.ADX"):
        path = Path(sys.modules[name].__file__).resolve()
        record_property(name, str(path))
        record_property(f"{name}.sha256", sha256(path.read_bytes()).hexdigest())
    record_property("adx_help", sys.modules[f"{Indicators.__module__}.ADX"].__doc__)
    record_property("isolated_case_root", str(lti_environment.root))
    record_property("fixture_sha256", sha256(frame.to_csv(index=False).encode()).hexdigest())
    for smooth in windows:
        fresh = Indicators(frame.copy(), print_log=False).ADX(period=5, smooth=smooth)
        again = shared.ADX(period=5, smooth=smooth)
        expected = reference(frame, 5, smooth)
        for result in (pooled[smooth], fresh, again):
            assert_axis(result.time, frame)
            assert_parameters(result.parameters, 5, smooth)
            for name in ("p_di", "m_di"):
                assert_series(getattr(result, name), expected[name], name, atol)
                np.testing.assert_array_equal(getattr(result, name), getattr(pooled[5], name))
        for name in SERIES:
            np.testing.assert_array_equal(getattr(again, name), getattr(pooled[smooth], name))
            np.testing.assert_array_equal(getattr(again, name), getattr(fresh, name))


@pytest.mark.parametrize("kwargs,period,smooth", [
    pytest.param({}, 14, 14, id="omitted-both"),
    pytest.param({"period": 5}, 5, 5, id="omitted-smooth"),
    pytest.param({"period": 5, "smooth": 14}, 5, 14, id="explicit-14"),
])
def test_effective_window(candles, kwargs, period, smooth):
    frame, atol = candles
    pool = Indicators(frame, print_log=False)
    same_window = pool.ADX(period=period, smooth=period)
    result = pool.ADX(**kwargs)
    explicit = pool.ADX(period=period, smooth=smooth)
    expected = reference(frame, period, smooth)
    for output in (result, explicit):
        assert_axis(output.time, frame)
        for name in ("p_di", "m_di"):
            assert_series(getattr(output, name), expected[name], name, atol)
            np.testing.assert_array_equal(getattr(output, name), getattr(same_window, name))
        assert_parameters(output.parameters, period, smooth)
        assert_series(output.adx, expected["adx"], "effective ADX", atol)
    np.testing.assert_array_equal(result.adx, explicit.adx)
    if period != smooth:
        common = np.isfinite(result.adx) & np.isfinite(same_window.adx)
        assert np.any(np.abs(result.adx[common] - same_window.adx[common]) > atol)


def test_explicit_window_uses_selected_ma(candles):
    frame, atol = candles
    pool = Indicators(frame, print_log=False)
    control = pool.ADX(period=5, smooth=5, ma_type="sma")
    actual = pool.ADX(period=5, smooth=2, ma_type="sma")
    assert_axis(actual.time, frame)
    assert_parameters(actual.parameters, 5, 2, "sma")
    for name in ("p_di", "m_di"):
        np.testing.assert_array_equal(getattr(actual, name), getattr(control, name))
    assert_series(actual.adx, reference(frame, 5, 2, rolling_mean)["adx"], "SMA ADX", atol)


@pytest.mark.parametrize("smooth", [5, 20])
def test_public_time_slice_keeps_prior_history(candles, smooth):
    frame, atol = candles
    start, stop = 22, 34
    time = frame.time.to_numpy(dtype="datetime64[ms]")
    sliced = Indicators(frame, print_log=False).ADX(
        time_begin=time[start], time_end=time[stop - 1],
        period=5, smooth=smooth,
    )
    expected = reference(frame, 5, smooth)
    assert_axis(sliced.time, frame.iloc[start:stop])
    assert_parameters(sliced.parameters, 5, smooth)
    for name in SERIES:
        assert_series(getattr(sliced, name), expected[name][start:stop], name, atol)


def test_comparators_reject_corrupted_public_result(candles):
    frame, atol = candles
    control = Indicators(frame, print_log=False).ADX(period=5, smooth=5)
    expected = reference(frame, 5, 5)
    assert_axis(control.time, frame)
    with pytest.raises(AssertionError):
        assert_axis(control.time[1:], frame)
    for name in SERIES:
        observed = getattr(control, name)
        assert_series(observed, expected[name], name, atol)
        shifted_seed = observed.copy()
        shifted_seed[np.flatnonzero(np.isfinite(observed))[0]] = np.nan
        with pytest.raises(AssertionError, match="NaN mask"):
            assert_series(shifted_seed, expected[name], name, atol)
        corrupted_value = observed.copy()
        corrupted_value[-1] += 0.125
        with pytest.raises(AssertionError, match=name):
            assert_series(corrupted_value, expected[name], name, atol)
    assert_parameters(control.parameters, 5, 5)
    with pytest.raises(AssertionError):
        assert_parameters(dict(control.parameters, smooth=14), 5, 5)


def test_negative_smoothing_window_rejected(candles):
    frame, _ = candles
    with pytest.raises(LTIExceptionBadParameterValue, match="smooth.*positive integer"):
        Indicators(frame, print_log=False).ADX(period=5, smooth=-1)


@pytest.mark.parametrize("smooth", [0, 1.5, True, np.bool_(True), "2"])
def test_non_positive_integer_smoothing_rejected(candles, smooth):
    frame, _ = candles
    with pytest.raises(LTIExceptionBadParameterValue, match="smooth.*positive integer"):
        Indicators(frame, print_log=False).ADX(period=5, smooth=smooth)


@pytest.mark.parametrize("smooth", [1, np.int64(1)], ids=["python-int", "numpy-int"])
def test_smoothing_window_one(candles, smooth):
    frame, atol = candles
    pool = Indicators(frame, print_log=False)
    result = pool.ADX(period=5, smooth=smooth)
    control = pool.ADX(period=5, smooth=5)
    assert_axis(result.time, frame)
    assert_parameters(result.parameters, 5, 1)
    assert np.flatnonzero(np.isfinite(result.adx))[0] == 5
    for name in SERIES:
        assert_series(getattr(result, name), reference(frame, 5, 1)[name], name, atol)
    for name in ("p_di", "m_di"):
        np.testing.assert_array_equal(getattr(result, name), getattr(control, name))


@pytest.mark.parametrize("smooth,ma_type", [
    (np.int8(127), "ema0"), (np.uint8(2), "sma"),
    (np.int64(2), "mma"), (np.uint64(2), "mma"),
])
def test_numpy_window_matches_python_integer(candles, smooth, ma_type):
    frame, _ = candles
    expected = Indicators(frame.copy(), print_log=False).ADX(
        period=5, smooth=int(smooth), ma_type=ma_type)
    actual = Indicators(frame.copy(), print_log=False).ADX(
        period=5, smooth=smooth, ma_type=ma_type)
    assert type(actual.parameters["smooth"]) is int
    assert_axis(actual.time, frame)
    for name in SERIES:
        np.testing.assert_array_equal(getattr(actual, name), getattr(expected, name))


@pytest.mark.parametrize("valid,invalid", [(1, True), (1, np.bool_(True)), (2, 2.0)])
def test_cached_window_does_not_accept_invalid_type(candles, valid, invalid):
    frame, _ = candles
    fresh = Indicators(frame.copy(), print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue, match="smooth.*positive integer"):
        fresh.ADX(period=5, smooth=invalid)
    assert not fresh.cache
    warm = Indicators(frame.copy(), print_log=False)
    expected = warm.ADX(period=5, smooth=valid)
    before = dict(warm.cache)
    with pytest.raises(LTIExceptionBadParameterValue, match="smooth.*positive integer"):
        warm.ADX(period=5, smooth=invalid)
    assert before.keys() == warm.cache.keys()
    assert all(warm.cache[key] is value for key, value in before.items())
    again = warm.ADX(period=5, smooth=valid)
    for name in SERIES:
        np.testing.assert_array_equal(getattr(again, name), getattr(expected, name))


def test_timedelta_window_rejected_before_dependencies(candles):
    frame, _ = candles
    pool = Indicators(frame, print_log=False)
    with pytest.raises(LTIExceptionBadParameterValue, match="smooth.*positive integer"):
        pool.ADX(period=5, smooth=np.timedelta64(1, "D"), ma_type="review-invalid")
    assert not pool.cache


def test_valid_window_reuses_calculation_cache(candles, monkeypatch):
    from live_trading_indicators.indicators_set import ADX

    frame, _ = candles
    calculate = ADX._cached_calculation.get_indicator_out
    calls = []

    def counted(*args, **kwargs):
        calls.append(kwargs["smooth"])
        return calculate(*args, **kwargs)

    monkeypatch.setattr(ADX._cached_calculation, "get_indicator_out", counted)
    pool = Indicators(frame, print_log=False)
    expected = pool.ADX(period=5)
    assert calls == [5]
    repeated = pool.ADX(smooth=np.uint8(5), period=5)
    assert calls == [5]
    for name in SERIES:
        np.testing.assert_array_equal(getattr(repeated, name), getattr(expected, name))
    time = frame.time.to_numpy(dtype="datetime64[ms]")
    sliced = pool.ADX(time_begin=time[22], time_end=time[33], period=5, smooth=5)
    assert calls == [5]
    assert_axis(sliced.time, frame.iloc[22:34])
    for name in SERIES:
        np.testing.assert_array_equal(getattr(sliced, name), getattr(expected, name)[22:34])
    pool.ADX(period=5, smooth=2)
    assert calls == [5, 2]
