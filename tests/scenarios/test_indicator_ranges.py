"""TASK-003 handoff: temporal consistency, separate from archive numerical checks."""

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import live_trading_indicators as lti
from live_trading_indicators.exceptions import LTIExceptionTooLittleData
from support.source import FIELDS, columns
from assertions import assert_rows, assert_values
from data import BIG_TIMEFRAMES, SYMBOLS, raw_rows


CASES = json.loads(Path(__file__).with_name("legacy_indicator_cases.json").read_text())["cases"]
# The source inventory remains complete: only these exact duplicate variants
# share execution. Excluding only variant retains legacy/call/API distinctions.
DUPLICATE_VARIANTS = {
    ("tests/test_supertrend.py::test_supertrend@13", 1, 0): 0,
    ("tests/test_supertrend.py::test_supertrend@13", 3, 0): 2,
    ("tests/test_vwap.py::test_vwap1@11", 1, 0): 0,
    ("tests/test_vwap.py::test_vwap2@28", 1, 0): 0,
}


def execution_cases(cases):
    indexed = {(c["legacy"], c["variant"], c["call"]): c for c in cases}
    assert len(indexed) == len(cases)
    for (legacy, variant, call), target in DUPLICATE_VARIANTS.items():
        source, replacement = indexed[legacy, variant, call], indexed[legacy, target, call]
        records = [{k: v for k, v in case.items() if k != "variant"} for case in (source, replacement)]
        assert json.dumps(records[0], sort_keys=True) == json.dumps(records[1], sort_keys=True), (legacy, variant)
    return [case for case in cases if (case["legacy"], case["variant"], case["call"]) not in DUPLICATE_VARIANTS]


PARAMETERS = [pytest.param(case, symbol, timeframe, id=(
                           f"{case['legacy'].split('::')[-1]}-v{case['variant']}-c{case['call']}-{symbol}-{timeframe}"))
              for case in execution_cases(CASES)
              for symbol in (SYMBOLS if case["symbol_domain"] == "all" else [case["symbol"]])
              for timeframe in (BIG_TIMEFRAMES if case["timeframe_domain"] == "big" else [case["timeframe"]])]


def instant(value):
    if isinstance(value, int):
        value = f"{value // 10000:04}-{value // 100 % 100:02}-{value % 100:02}"
    return np.datetime64(value, "ms")


def batch(rows, indicator, kwargs, first, last):
    frame = pd.DataFrame(dict(zip(FIELDS, columns(rows))))
    calculate = getattr(lti.Indicators(frame, print_log=False), indicator)
    if indicator in ("ADL", "VWAP"):
        # These public indicators deliberately reset accumulation at the requested start.
        return calculate(first, last - np.timedelta64(1, "ms"), **kwargs)
    result = calculate(**kwargs)
    return result[first:last]


def assert_same(actual, expected):
    fields = {key: value for key, value in expected.data.items()
              if isinstance(value, np.ndarray) and key != "time"}
    assert fields
    assert_values(actual, expected.time, **fields)


def expected_window(rows, tf, begin, end, now, live, incomplete):
    if live:
        cutoff = tf.begin_of_tf(now) + (tf.timedelta64() if incomplete else np.timedelta64(0, "ms"))
        complete = [row for row in rows if row[0] < cutoff]
        stop = cutoff
    else:
        complete = rows
        stop = (instant(end) + np.timedelta64(1, "D") if len(str(end)) == 10
                else tf.begin_of_tf(instant(end)) + tf.timedelta64())
    selected = [row for row in complete if tf.begin_of_tf(instant(begin)) <= row[0] < stop]
    assert selected, "the declared input window must be nonempty"
    return complete, selected


def assert_range(actual, complete, selected, tf, indicator, kwargs):
    times = columns(selected)[0]
    np.testing.assert_array_equal(actual.time, times, err_msg="field=time")
    for key, value in actual.data.items():
        if isinstance(value, np.ndarray):
            assert value.shape == times.shape, f"field={key}: {value.shape} != {times.shape}"
    expected = batch(complete, indicator, kwargs, selected[0][0], selected[-1][0] + tf.timedelta64())
    assert_same(actual, expected)


@pytest.mark.parametrize("case,symbol,timeframe", PARAMETERS)
def test_legacy_indicator_range(clock, local_source, pools, case, symbol, timeframe):
    tf = lti.Timeframe.cast(timeframe)
    begin = instant(case["begin"])
    end = instant(case["end"]) if case["end"] is not None else clock.now()
    pool_begin = instant(case["pool_begin"]) if case["pool_begin"] is not None else None
    pool_end = instant(case["pool_end"]) if case["pool_end"] is not None else None
    live = pool_begin is not None and pool_end is None
    raw_begin = (pool_begin if pool_begin is not None else begin).astype("datetime64[D]")
    raw_end = (pool_end if pool_end is not None else end).astype("datetime64[D]") + np.timedelta64(1, "D")
    if not live:
        clock.set(max(instant("2025-01-10T12:00:00"), raw_end + np.timedelta64(10, "D")))
    else:
        raw_end = tf.begin_of_tf(clock.now()) + tf.timedelta64()
    rows = raw_rows(raw_begin, raw_end, tf.timedelta64())
    assert len(rows) >= 2
    next_row = (rows[-1][0] + tf.timedelta64(), 120, 126, 117, 124, 45)
    updated = rows[:-1] + [(rows[-1][0], rows[-1][1], 140, 90, 130, 90)]
    source = local_source([{(symbol, timeframe): value} for value in (rows, updated, updated + [next_row])],
                          history_start="2019-01-01")
    pool = pools(case["pool_begin"], case["pool_end"], with_incomplete_bar=case["incomplete"])
    kwargs = case["kwargs"]
    ohlcv_first = "::test_sma_after_ohlcv_live_with_incomplete_bar@" in case["legacy"]

    def read(target):
        if ohlcv_first:
            return target.SMA(symbol, timeframe, **kwargs)
        return getattr(target, case["indicator"])(symbol, timeframe, case["begin"],
                                                None if live else case["end"], **kwargs)

    if case["raises_too_little"]:
        with pytest.raises(LTIExceptionTooLittleData):
            read(pool)
        return

    if ohlcv_first:
        initial_ohlcv = pool.OHLCV(symbol, timeframe)
        assert len(initial_ohlcv) >= kwargs["period"]
    complete_rows, selected = expected_window(rows, tf, case["begin"], case["end"], clock.now(),
                                               live, case["incomplete"])
    actual = read(pool)
    if ohlcv_first:
        np.testing.assert_array_equal(actual.time, initial_ohlcv.time)
        assert np.isfinite(actual.sma[-1])
    assert_rows(pool.OHLCV(symbol, timeframe, case["begin"], None if live else case["end"]), selected)
    assert_range(actual, complete_rows, selected, tf, case["indicator"], kwargs)
    initial = actual.copy()
    confirmed_count = len([row for row in selected if row[0] < tf.begin_of_tf(clock.now())])
    assert source.requests and all(r.symbol == symbol and r.timeframe == timeframe for r in source.requests)
    count = len(source.requests)

    if not live:
        assert_same(read(pool), actual)
        restarted = pools(case["pool_begin"], case["pool_end"], with_incomplete_bar=case["incomplete"])
        assert_same(read(restarted), actual)
        assert len(source.requests) == count
        return

    source.select(1)
    clock.advance(np.timedelta64(1, "s"))
    update_rows, update_selected = expected_window(updated, tf, case["begin"], case["end"], clock.now(),
                                                   live, case["incomplete"])
    changed = read(pool)
    assert_range(changed, update_rows, update_selected, tf, case["indicator"], kwargs)
    if case["indicator"] not in ("Ichimoku", "ZigZag"):
        assert_same(changed[:confirmed_count], initial[:confirmed_count])
    source.select(2)
    clock.advance(tf.timedelta64())
    grown_rows, grown_selected = expected_window(updated + [next_row], tf, case["begin"], case["end"], clock.now(),
                                                 live, case["incomplete"])
    grown = read(pool)
    assert_range(grown, grown_rows, grown_selected, tf, case["indicator"], kwargs)
    if case["indicator"] not in ("Ichimoku", "ZigZag"):
        assert_same(grown[:confirmed_count], initial[:confirmed_count])
    assert len(grown_selected) == len(selected) + 1
