"""Hour inputs, separate boundary/row checks and cold/warm SQLite round trip
adapted from TASK-014 9facb4213ddc4a612757af4e772013d077faaba0,
tests/library_regressions/test_hour_gap.py and test_independent_controls.py.
"""

import numpy as np
from pathlib import Path

import pytest

from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars

from .helpers import HOUR, assert_supplied_rows, assert_upper_label, price_row, result_rows, utc


SYMBOL = "hourly-regression"
HISTORY = utc("2024-01-09")
TODAY = utc("2024-01-10")
NOW = utc("2024-01-10T12:30:20")
NOON = TODAY + 12 * HOUR
ELEVEN = TODAY + 11 * HOUR
TRANSITION = TODAY + 13 * HOUR


def history_rows():
    return [price_row(HISTORY + i * HOUR, 100 + 5 * i, 10 + i) for i in range(24)]


def today_rows(midnight, noon):
    rows = [price_row(TODAY + i * HOUR, 220 + 5 * i, 34 + i) for i in range(0 if midnight else 1, 12)]
    if noon:
        rows.append(price_row(NOON, 280, 0))
    return rows


def query_hour(local_source, pools, clock, evidence, *, midnight, noon, incomplete, restore, instant=NOW):
    clock.set(instant)
    history = history_rows()
    today = today_rows(midnight, noon)
    source = local_source({(SYMBOL, "1h"): history + today})
    pool = pools(HISTORY, with_incomplete_bar=incomplete, restore_empty_bars=restore)
    actual = result_rows(pool.OHLCV(SYMBOL, "1h", time_begin=TODAY))
    evidence("public_rows", actual)
    sent = {row for call in source.requests for row in call.rows}
    assert set(history + [row for row in today if row[0] < NOON]) <= sent
    return actual, history, today


@pytest.fixture(params=[False, True], ids=["missing-midnight", "real-midnight"])
def small_hour(request, local_source, pools, clock, evidence):
    return query_hour(local_source, pools, clock, evidence, midnight=request.param, noon=False,
                      incomplete=False, restore=True)


def test_small_preserves_real_rows(small_hour):
    actual, _, expected = small_hour
    assert_supplied_rows(actual, expected)


def test_small_upper_label(small_hour):
    actual, _, _ = small_hour
    assert_upper_label(actual, ELEVEN)


def test_small_exact_labels(small_hour):
    actual, _, _ = small_hour
    assert [row[0] for row in actual] == [TODAY + i * HOUR for i in range(12)]


def test_small_cold_warm_sqlite_and_historical_day(clock, local_source, pools, evidence):
    clock.set(NOW)
    history = history_rows()
    today = today_rows(midnight=True, noon=True)
    source = local_source({(SYMBOL, "1h"): history + today})

    cold_pool = pools(HISTORY)
    cold = result_rows(cold_pool.OHLCV(SYMBOL, "1h", TODAY))
    cold_requests = tuple(source.requests)
    warm_pool = pools(HISTORY)
    assert warm_pool.config["quotation_database"] == cold_pool.config["quotation_database"]
    warm = result_rows(warm_pool.OHLCV(SYMBOL, "1h", TODAY))
    warm_requests = tuple(source.requests[len(cold_requests):])

    historical_pool = pools(HISTORY, time_end=HISTORY.astype("datetime64[D]"))
    historical = result_rows(historical_pool.OHLCV(SYMBOL, "1h"))
    assert len(source.requests) == len(cold_requests) + len(warm_requests)

    database = Path(cold_pool.config["quotation_database"])
    assert database.read_bytes().startswith(b"SQLite format 3\x00")
    evidence("sqlite_bytes", database.stat().st_size)
    evidence("cold_rows", cold)
    evidence("warm_rows", warm)
    evidence("historical_rows", historical)
    evidence("warm_request_starts", [call.start for call in warm_requests])
    assert cold_requests and cold_requests[0].start == HISTORY
    assert warm_requests and all(call.start >= TODAY for call in warm_requests)
    assert historical == history
    assert cold == today[:-1]
    assert warm == today[:-1]


@pytest.mark.parametrize("midnight", [False, True], ids=["missing-midnight", "real-midnight"])
@pytest.mark.parametrize("noon", [False, True], ids=["no-current", "zero-volume-current"])
@pytest.mark.parametrize("incomplete", [False, True], ids=["closed-only", "include-current"])
def test_midday_public_rows(local_source, pools, clock, evidence, midnight, noon, incomplete):
    actual, history, today = query_hour(
        local_source, pools, clock, evidence, midnight=midnight, noon=noon,
        incomplete=incomplete, restore=True,
    )
    expected = [row for row in today if row[0] < NOON or incomplete]
    if not midnight:
        expected.insert(0, (TODAY, *([history[-1][4]] * 4), 0))
    evidence("expected_rows", expected)
    assert_upper_label(actual, NOON if noon and incomplete else ELEVEN)
    assert actual == expected


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed-only", "include-current"])
@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restore-gap"])
def test_noon_closes_at_thirteen(local_source, pools, clock, evidence, incomplete, restore):
    actual, _, today = query_hour(
        local_source, pools, clock, evidence, midnight=True, noon=True,
        incomplete=incomplete, restore=restore, instant=TRANSITION,
    )
    assert_supplied_rows(actual, today)
    assert_upper_label(actual, NOON)
    assert actual == today


@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restore-gap"])
def test_only_the_previous_close_can_fill_midnight(local_source, pools, clock, evidence, restore):
    actual, history, today = query_hour(
        local_source, pools, clock, evidence, midnight=False, noon=True, incomplete=False, restore=restore,
    )
    assert_supplied_rows(actual, today[:-1])
    midnight_rows = [row for row in actual if row[0] == TODAY]
    assert len(midnight_rows) == 1
    close = history[-1][4] if restore else np.nan
    np.testing.assert_array_equal(midnight_rows[0][1:], [close, close, close, close, 0])


@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restore-gap"])
def test_strict_gap_check_is_retained(local_source, pools, clock, restore):
    clock.set(NOW)
    local_source({(SYMBOL, "1h"): history_rows() + today_rows(midnight=False, noon=True)})
    pool = pools(HISTORY, restore_empty_bars=restore, max_empty_bars_consecutive=0)
    with pytest.raises(LTIExceptionTooManyEmptyBars):
        pool.OHLCV(SYMBOL, "1h", TODAY)


def test_closed_row_detectors_reject_changed_copies(small_hour, evidence):
    actual, _, expected = small_hour
    assert_supplied_rows(actual, expected)
    index = next(i for i, row in enumerate(actual) if row[0] == TODAY + 5 * HOUR)
    row = actual[index]
    removed = actual[:index] + actual[index + 1:]
    copies = {
        "missing": removed,
        "duplicate": actual[:index] + [row] + actual[index:],
        "shifted timestamp": actual[:index] + [(row[0] + np.timedelta64(1, "s"), *row[1:])] + actual[index + 1:],
    }
    for field, name in enumerate(("open", "high", "low", "close", "volume"), start=1):
        changed = list(row)
        changed[field] += 1
        copies[name] = actual[:index] + [tuple(changed)] + actual[index + 1:]
    for changed in copies.values():
        with pytest.raises(AssertionError, match="each supplied OHLCV row"):
            assert_supplied_rows(changed, expected)
    assert_supplied_rows(actual, expected)
    evidence("rejected_mutations", list(copies))


def test_label_detector_on_copy_of_closed_subset(small_hour, evidence):
    actual, _, expected = small_hour
    # Use the closed part of the real response so the detector can be tested
    # even on base, where the separate full-axis test fails.
    closed = [row for row in actual if row[0] <= ELEVEN]
    assert_supplied_rows(closed, expected)
    assert_upper_label(closed, ELEVEN)
    inserted = (TRANSITION, *closed[-1][1:])
    with pytest.raises(AssertionError, match="1 labels after.*13:00"):
        assert_upper_label(closed + [inserted], ELEVEN)
    evidence("rejected_injected_row", inserted)


def test_zero_volume_current_is_real_data(local_source, pools, clock, evidence):
    actual, _, today = query_hour(
        local_source, pools, clock, evidence, midnight=True, noon=True, incomplete=True, restore=True,
    )
    assert today[-1][0] == NOON and today[-1][5] == 0
    assert_supplied_rows(actual, today)
    without_current = [row for row in actual if row[0] != NOON]
    previous_close = today[-2][4]
    manufactured = (NOON, previous_close, previous_close, previous_close, previous_close, 0)
    manufactured_current = without_current + [manufactured]
    for changed in (without_current, manufactured_current):
        with pytest.raises(AssertionError, match="each supplied OHLCV row"):
            assert_supplied_rows(changed, today)
    evidence("rejected_manufactured_row", manufactured)
    assert_supplied_rows(actual, today)
