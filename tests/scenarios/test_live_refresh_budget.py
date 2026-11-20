"""Public live refresh behaviour with independent source and SQLite measurements."""

import json

import numpy as np
import pytest

from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache
from assertions import assert_rows, assert_values
from data import raw_rows


MINUTE = np.timedelta64(1, "m")
HOUR = np.timedelta64(1, "h")
DAY = np.timedelta64(1, "D")
SYMBOL = "btcusdt"


def utc(value):
    return np.datetime64(value, "ms")


@pytest.fixture
def sqlite_reads(monkeypatch):
    """Observe both actual hits and attempts at the SQLite loader."""
    original = Sqlite3Cache.load_day
    reads = []

    def load(cache, source, symbol, timeframe, day):
        row = original(cache, source, symbol, timeframe, day)
        reads.append({"source": source, "symbol": symbol, "timeframe": str(timeframe),
                      "day": str(day), "hit": row is not None})
        return row

    monkeypatch.setattr(Sqlite3Cache, "load_day", load)
    return reads


def measure_refresh(read, source, sqlite_reads, clock, name):
    before_calls = len(source.requests)
    before_reads = len(sqlite_reads)
    actual = read()
    calls = source.requests[before_calls:]
    closed_reads = [load for load in sqlite_reads[before_reads:]
                    if load["day"] < str(clock.now().astype("datetime64[D]"))]
    print("REFRESH", json.dumps({
        "step": name,
        "now": str(clock.now()),
        "calls": len(calls),
        "intervals": [{"symbol": call.symbol, "timeframe": call.timeframe,
                       "start": str(call.start), "end": str(call.end), "rows": call.response_rows}
                      for call in calls],
        "response_rows": sum(call.response_rows for call in calls),
        "closed_day_reads": closed_reads,
    }, sort_keys=True))
    return actual, calls, closed_reads


def tail_budget_violations(calls, closed_reads, previous_open, step, new_intervals):
    # A confirmed anchor, the previously mutable bar and newly opened intervals.
    row_limit = 2 + new_intervals
    earliest = previous_open - step
    next_open = previous_open + (new_intervals + 1) * step
    rows = sum(call.response_rows for call in calls)
    errors = []
    if rows > row_limit:
        errors.append(f"response rows {rows} > {row_limit}")
    for call in calls:
        if not earliest <= call.start <= call.end <= next_open:
            errors.append(f"request interval [{call.start}, {call.end}] outside [{earliest}, {next_open}]")
    if closed_reads:
        errors.append(f"closed-day SQLite loads: {closed_reads}")
    return errors


def assert_tail_budget(calls, closed_reads, previous_open, step, new_intervals):
    errors = tail_budget_violations(calls, closed_reads, previous_open, step, new_intervals)
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("history_days", [1, 3], ids=["one-day", "three-days"])
@pytest.mark.parametrize("hour", ["00:02", "12:00", "23:00"])
@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
def test_minute_refresh_budget(clock, local_source, pools, sqlite_reads, history_days, hour, incomplete):
    opened = utc(f"2025-01-04T{hour}")
    start = utc("2025-01-04") - history_days * DAY
    clock.set(opened + np.timedelta64(5, "s"))
    initial_rows = raw_rows(start, opened + MINUTE, MINUTE)
    revised = (opened, initial_rows[-1][1], 150, 80, 143, 71)
    next_row = (opened + MINUTE, 143, 150, 140, 145, 50)
    states = (initial_rows, initial_rows[:-1] + [revised], initial_rows[:-1] + [revised, next_row])
    source = local_source([{(SYMBOL, "1m"): rows} for rows in states], history_start=start)
    pool = pools(start, with_incomplete_bar=incomplete)

    def read():
        return pool.OHLCV(SYMBOL, "1m")

    def visible(rows):
        return rows if incomplete else rows[:-1]

    first, _, _ = measure_refresh(read, source, sqlite_reads, clock, "cold")
    assert_rows(first, visible(states[0]))

    observations = []
    for name, state, new_intervals, seconds in (("repeat", 0, 0, 5), ("correction", 1, 0, 10), ("next", 2, 1, 10)):
        source.select(state)
        clock.set(opened + new_intervals * MINUTE + np.timedelta64(seconds, "s"))
        actual, calls, closed = measure_refresh(read, source, sqlite_reads, clock, name)
        assert_rows(actual, visible(states[state]))
        observations.append((name, calls, closed, new_intervals))
    assert_rows(first, visible(states[0]))

    # Measure all steps even when the baseline violates multiple budgets.
    failures = [f"{name}: {error}" for name, calls, closed, new_intervals in observations
                for error in tail_budget_violations(calls, closed, opened, MINUTE, new_intervals)]
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restored-gap"])
def test_midnight_gap_and_source_error_retry(clock, local_source, pools, sqlite_reads, monkeypatch,
                                            incomplete, restore):
    midnight = utc("2025-01-05")
    start = midnight - 4 * MINUTE
    opened = midnight - 2 * MINUTE
    clock.set(opened + np.timedelta64(5, "s"))
    initial = raw_rows(start, opened + MINUTE, MINUTE)
    revised = (opened, initial[-1][1], 140, 90, 131, 87)
    next_day = (midnight, 132, 135, 127, 134, 56)
    current = (midnight + MINUTE, 134, 145, 132, 142, 42)
    source = local_source([{(SYMBOL, "1m"): rows}
                           for rows in (initial, initial[:-1] + [revised, next_day, current])],
                          history_start=start)
    pool = pools(start, with_incomplete_bar=incomplete, restore_empty_bars=restore)

    def read():
        return pool.OHLCV(SYMBOL, "1m")

    first = read()
    assert_rows(first, initial if incomplete else initial[:-1])
    source.select(1)
    clock.set(current[0] + np.timedelta64(5, "s"))
    failures = []

    def unavailable(symbol, timeframe, left, right):
        failures.append((symbol, str(timeframe), left, right))
        raise OSError("local source unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(source, "bars_online_request", unavailable)
        with pytest.raises(OSError, match="local source unavailable"):
            read()
    assert failures and failures[0][:2] == (SYMBOL, "1m")
    assert_rows(first, initial if incomplete else initial[:-1])

    gap_price = revised[4] if restore else np.nan
    gap = (midnight - MINUTE, gap_price, gap_price, gap_price, gap_price, 0)
    expected = initial[:-1] + [revised, gap, next_day] + ([current] if incomplete else [])
    recovered, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "midnight-retry")
    assert_rows(recovered, expected)
    assert_rows(first, initial if incomplete else initial[:-1])
    assert_tail_budget(calls, closed, opened, MINUTE, 3)

    repeated, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "after-rollover")
    assert_rows(repeated, expected)
    assert_tail_budget(calls, closed, current[0], MINUTE, 0)


def test_late_open_candle_replaces_the_missing_tail(clock, local_source, pools, sqlite_reads):
    start = utc("2025-01-04T12:00")
    opened = start + 3 * MINUTE
    clock.set(opened + np.timedelta64(5, "s"))
    confirmed = raw_rows(start, opened, MINUTE)
    late = (opened, 102, 110, 96, 105, 0)
    source = local_source([{(SYMBOL, "1m"): rows} for rows in (confirmed, confirmed + [late])],
                          history_start=start)
    pool = pools(start, with_incomplete_bar=True)

    def read():
        return pool.OHLCV(SYMBOL, "1m")

    first = read()
    assert_rows(first, confirmed)
    source.select(1)
    current, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "late-open")
    assert_rows(current, confirmed + [late])
    assert_rows(first, confirmed)
    assert_tail_budget(calls, closed, opened, MINUTE, 0)


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
def test_restart_reads_confirmed_day_and_refreshes_open_candle(clock, local_source, pools, sqlite_reads, incomplete):
    start = utc("2025-01-04")
    today = start + DAY
    opened = today + 3 * HOUR
    clock.set(opened + np.timedelta64(5, "s"))
    initial = raw_rows(start, opened + HOUR, HOUR)
    revised = (opened, initial[-1][1], 150, 88, 144, 73)
    following = (opened + HOUR, 144, 150, 140, 149, 22)
    # The restarted source no longer serves the previous UTC day.
    today_rows = [row for row in initial[:-1] if row[0] >= today]
    source = local_source([{(SYMBOL, "1h"): rows}
                           for rows in (initial, today_rows + [revised, following])],
                          history_start=start)
    pool = pools(start, with_incomplete_bar=incomplete)
    snapshot = pool.OHLCV(SYMBOL, "1h")
    original_expected = initial if incomplete else initial[:-1]
    assert_rows(snapshot, original_expected)
    pool.source_data.sql_bars_cache.sl3base.close()

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    restarted = pools(start, with_incomplete_bar=incomplete)
    assert restarted.config["quotation_database"] == pool.config["quotation_database"]

    def read():
        return restarted.OHLCV(SYMBOL, "1h")

    reopened, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "restart")
    assert_rows(reopened, initial[:-1] + ([revised] if incomplete else []))
    assert [load["day"] for load in closed if load["hit"]] == [str(start.astype("datetime64[D]"))]
    assert calls and all(call.start >= today for call in calls)

    clock.advance(HOUR)
    actual, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "restart-next")
    assert_rows(actual, initial[:-1] + [revised] + ([following] if incomplete else []))
    assert_rows(snapshot, original_expected)
    assert_rows(reopened, initial[:-1] + ([revised] if incomplete else []))
    assert_tail_budget(calls, closed, opened, HOUR, 1)


def test_series_isolation(clock, local_source, pools, sqlite_reads):
    start = utc("2025-01-04")
    opened = start + 2 * HOUR
    clock.set(opened + np.timedelta64(5, "s"))
    keys = [(SYMBOL, "1m"), ("ethusdt", "1m"), (SYMBOL, "1h")]
    steps = dict.fromkeys(keys[:2], MINUTE) | {keys[2]: HOUR}
    before = {}
    after = {}
    for i, key in enumerate(keys):
        rows = raw_rows(start, opened + steps[key], steps[key])
        rows = [(time, *(price + 100 * i for price in prices))
                for time, *prices in rows]
        before[key] = rows
        time, open_, high, low, close, volume = rows[-1]
        after[key] = rows[:-1] + [(time, open_, high + 12, low - 1, close + 10, volume + 9)]
    source = local_source([before, after], history_start=start)
    pool = pools(start, with_incomplete_bar=True)

    first = {key: pool.OHLCV(*key) for key in keys}
    for key in keys:
        assert_rows(first[key], before[key])

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    for key in reversed(keys):
        actual, calls, closed = measure_refresh(lambda: pool.OHLCV(*key), source, sqlite_reads, clock,
                                                f"series-{key}")
        assert_rows(actual, after[key])
        assert_rows(first[key], before[key])
        assert all((call.symbol, call.timeframe) == key for call in calls)
        assert_tail_budget(calls, closed, opened, steps[key], 0)


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
def test_public_sma_refresh(clock, local_source, pools, sqlite_reads, incomplete):
    start = utc("2025-01-04T11:56")
    opened = start + 4 * MINUTE
    clock.set(opened + np.timedelta64(5, "s"))
    raw = raw_rows(start, opened + MINUTE, MINUTE)
    rows = [(time, close - 1, close + 2, close - 2, close, volume)
            for (time, _, _, _, _, volume), close in zip(raw, (10, 20, 30, 40, 50))]
    revised = (opened, 49, 85, 48, 80, 77)
    following = (opened + MINUTE, 79, 96, 78, 90, 56)
    source = local_source([{(SYMBOL, "1m"): state}
                           for state in (rows, rows[:-1] + [revised, following])],
                          history_start=start)
    pool = pools(start, with_incomplete_bar=incomplete)

    def read():
        return pool.SMA(SYMBOL, "1m", period=2)

    labels = [row[0] for row in rows]
    first = read()
    first_sma = [np.nan, 15, 25, 35] + ([45] if incomplete else [])
    assert_values(first, labels[:len(first_sma)], sma=first_sma)

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    current, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "sma-correction")
    revised_sma = [np.nan, 15, 25, 35] + ([60] if incomplete else [])
    assert_values(current, labels[:len(revised_sma)], sma=revised_sma)
    assert_tail_budget(calls, closed, opened, MINUTE, 0)

    clock.advance(MINUTE)
    actual, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "sma-next")
    assert_values(actual, labels + ([following[0]] if incomplete else []),
                  sma=[np.nan, 15, 25, 35, 60] + ([85] if incomplete else []))
    assert_values(first, labels[:len(first_sma)], sma=first_sma)
    assert_values(current, labels[:len(revised_sma)], sma=revised_sma)
    assert_tail_budget(calls, closed, opened, MINUTE, 1)
