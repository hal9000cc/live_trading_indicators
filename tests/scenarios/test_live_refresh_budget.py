"""Public live refresh behaviour with independent source and SQLite measurements."""

import json

import numpy as np
import pytest

from live_trading_indicators.datasources.instrument import Instrument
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

    def load(cache, instrument, timeframe, day, **kwargs):
        row = original(cache, instrument, timeframe, day, **kwargs)
        reads.append({"source": instrument.source, "symbol": instrument.symbol, "timeframe": str(timeframe),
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


def previous_day_edge_rows(start):
    confirmed = [(start + i * HOUR, 100 + i, 105 + i, 98 + i, 102 + i, 10 + i)
                 for i in range(23)]
    # A real zero-volume quote is distinct from a restored or raw missing row.
    confirmed[-1] = (start + 22 * HOUR, 122, 127, 120, 124, 0)
    late = (start + 23 * HOUR, 123, 128, 121, 125, 33)
    return confirmed, late


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restored-gap"])
@pytest.mark.parametrize("cross_midnight", [False, True], ids=["first-read-after-midnight", "rollover"])
def test_first_publication_after_midnight(clock, local_source, pools, sqlite_reads, tmp_path,
                                          incomplete, restore, cross_midnight):
    start = utc("2025-01-01")
    midnight = start + DAY
    confirmed, late = previous_day_edge_rows(start)
    opened = (midnight, 130, 136, 129, 134, 17)
    source = local_source([{(SYMBOL, "1h"): rows} for rows in
                           (confirmed + [opened], confirmed + [late, opened], [opened])],
                          history_start=start)
    config = dict(with_incomplete_bar=incomplete, restore_empty_bars=restore)
    pool = pools(start, **config)

    def read():
        return pool.OHLCV(SYMBOL, "1h")

    visible = [opened] if incomplete else []
    price = 124 if restore else np.nan
    before = confirmed + [(late[0], price, price, price, price, 0)] + visible
    expected = confirmed + [late] + visible
    if cross_midnight:
        clock.set(late[0] + np.timedelta64(5, "s"))
        before_midnight = read()
        assert_rows(before_midnight, confirmed)

    clock.set(midnight + np.timedelta64(5, "s"))
    if cross_midnight:
        first, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "before-edge-publication")
        assert_tail_budget(calls, closed, late[0], HOUR, 1)
    else:
        first = read()
    assert_rows(first, before)

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    repaired, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "late-previous-edge")
    # A separate cold pool checks the source independently of the warm pool's storage.
    fresh = pools(start, quotation_database=str(tmp_path / "fresh.sqlite"), **config)
    assert_rows(fresh.OHLCV(SYMBOL, "1h"), expected)
    assert_rows(first, before)
    assert_rows(repaired, expected)
    assert_tail_budget(calls, closed, midnight, HOUR, 0)
    assert any(call.start <= late[0] <= call.end and call.response_rows for call in calls)
    assert all((call.symbol, call.timeframe) == (SYMBOL, "1h") for call in calls)

    source.select(2)
    repeated, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "after-edge-repair")
    assert_rows(repeated, expected)
    assert_tail_budget(calls, closed, midnight, HOUR, 0)

    clock.advance(np.timedelta64(1, "s"))
    sma, calls, closed = measure_refresh(lambda: pool.SMA(SYMBOL, "1h", period=2),
                                         source, sqlite_reads, clock, "sma-after-edge-repair")
    means = [np.nan] + [102 + hour - 0.5 for hour in range(1, 24)]
    assert_values(sma, [row[0] for row in expected], sma=means + ([129.5] if incomplete else []))
    assert_tail_budget(calls, closed, midnight, HOUR, 0)
    assert_rows(first, before)
    if cross_midnight:
        assert_rows(before_midnight, confirmed)


@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restored-gap"])
def test_first_publication_after_second_rollover_portion_fails(
        clock, local_source, pools, sqlite_reads, monkeypatch, incomplete, restore):
    from live_trading_indicators import datasources
    from live_trading_indicators.exceptions import OHLCVErrorDetails
    from support.source import Request

    # As in the empty-portion scenarios, shrink the batch to exercise the real
    # two-portion path without collecting thousands of rows.
    monkeypatch.setattr(datasources, "BARS_FOR_INTERMEDIATE_SAVE", 24)
    start = utc("2025-01-01")
    midnight = start + DAY
    confirmed, late = previous_day_edge_rows(start)
    before_22 = (confirmed[-1][0], 122, 126, 120, 123, 5)
    opened = (midnight, 130, 136, 129, 134, 17)
    following = (midnight + HOUR, 134, 142, 131, 139, 22)
    # On retry the source supplies 23:00 for the first time. It no longer
    # supplies 22:00, which the first portion of the failed read confirmed.
    states = [confirmed[:-1] + [before_22], confirmed + [opened, following],
              [late, opened, following]]
    source = local_source([{(SYMBOL, "1h"): rows} for rows in states], history_start=start)
    clock.set(before_22[0] + np.timedelta64(5, "s"))
    pool = pools(start, with_incomplete_bar=incomplete, restore_empty_bars=restore)

    def read():
        return pool.OHLCV(SYMBOL, "1h")

    first = read()
    first_rows = states[0] if incomplete else states[0][:-1]
    assert_rows(first, first_rows)
    source.select(1)
    clock.set(following[0] + np.timedelta64(5, "s"))
    read_source = source.bars_online_request
    failure = TimeoutError("new UTC day portion failed")
    cause = OSError("local transport cause")

    def fail_second_day(symbol, timeframe, left, right):
        if left < midnight:
            assert right < midnight, "the first portion must finish before the day boundary"
            return read_source(symbol, timeframe, left, right)
        source.requests.append(Request(1, symbol, str(timeframe), left, right, 0))
        try:
            raise cause
        except OSError:
            raise failure from cause

    req_index, load_index = len(source.requests), len(sqlite_reads)
    with monkeypatch.context() as patch:
        patch.setattr(source, "bars_online_request", fail_second_day)
        with pytest.raises(TimeoutError) as raised:
            read()

    assert raised.value is failure
    assert failure.args == ("new UTC day portion failed",)
    assert failure.__cause__ is cause and failure.__context__ is cause
    requested_end = clock.now() if incomplete else following[0] - np.timedelta64(1, "ms")
    assert failure.details == OHLCVErrorDetails(
        reason="read_failed", side=None, boundary_kind=None, requested_start=start,
        requested_end=requested_end, known_start=None, known_end=None,
        observed_first=start, observed_last=confirmed[-1][0],
    )

    completed, interrupted = source.requests[req_index:]
    print("ROLLOVER_FAILURE", completed, interrupted, sqlite_reads[load_index:])
    assert completed.start >= before_22[0] - HOUR
    assert completed.start <= confirmed[-1][0] <= completed.end < midnight
    assert 1 <= completed.response_rows <= 2
    assert midnight <= interrupted.start <= interrupted.end < following[0] + HOUR
    assert interrupted.response_rows == 0
    assert all(load["day"] >= str(midnight.astype("datetime64[D]")) for load in sqlite_reads[load_index:])
    assert_rows(first, first_rows)

    source.select(2)
    clock.advance(np.timedelta64(5, "s"))
    repaired, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "retry-late-previous-edge")
    expected = confirmed + [late, opened] + ([following] if incomplete else [])
    assert_rows(repaired, expected)
    assert_rows(first, first_rows)
    assert_tail_budget(calls, closed, before_22[0], HOUR, 3)
    assert any(call.start <= late[0] <= call.end and call.response_rows for call in calls)
    assert any(call.start <= midnight <= call.end and call.response_rows for call in calls)
    assert all((call.symbol, call.timeframe) == (SYMBOL, "1h") for call in calls)


@pytest.mark.parametrize(("incomplete", "restore"), [(True, False), (False, True)],
                         ids=["current-raw", "closed-restored"])
def test_strict_validation_retries_published_hour(
        clock, local_source, pools, sqlite_reads, tmp_path, incomplete, restore):
    from live_trading_indicators import datasources
    from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars

    assert datasources.BARS_FOR_INTERMEDIATE_SAVE == 10_000
    start = utc("2025-01-01")
    midnight = start + DAY
    confirmed, last = previous_day_edge_rows(start)
    today = (midnight, 130, 137, 128, 134, 19)
    expected = confirmed + [last] + ([today] if incomplete else [])
    old_rows = confirmed[:21 + incomplete]
    key = (SYMBOL, "1h")
    source = local_source([{key: rows} for rows in (
        confirmed[:22],
        confirmed[20:22] + [last, today],  # Genuine 23:00 and 00:00, missing 22:00.
        confirmed + [last, today],         # Full history for the separate fresh pool.
        confirmed[20:] + [last, today],    # Warm source only publishes the edge.
    )], history_start=start)
    options = dict(with_incomplete_bar=incomplete, restore_empty_bars=restore,
                   max_empty_bars_consecutive=0)
    pool = pools(start, **options)
    clock.set("2025-01-01T21:00:05")
    old = pool.OHLCV(*key)
    assert_rows(old, old_rows)

    clock.set("2025-01-02T00:00:05")
    source.select(1)
    offset = len(source.requests)
    with pytest.raises(LTIExceptionTooManyEmptyBars) as rejected:
        pool.OHLCV(*key)
    assert rejected.value.consecutive == 1
    rejected_calls = source.requests[offset:]
    print("STRICT_REJECTION", rejected_calls)
    assert any(call.start <= last[0] <= call.end and call.response_rows for call in rejected_calls)
    db = pool.source_data.sql_bars_cache.sl3base
    assert db.execute("SELECT COUNT(*) FROM quotes").fetchone() == (0,)
    assert_rows(old, old_rows)

    clock.set("2025-01-02T00:00:10")
    source.select(2)
    fresh = pools(start, quotation_database=str(tmp_path / "strict-fresh.sqlite"), **options)
    assert_rows(fresh.OHLCV(*key), expected)

    source.select(3)
    repaired, calls, closed = measure_refresh(lambda: pool.OHLCV(*key), source, sqlite_reads,
                                               clock, "strict-published-hour")
    assert_rows(repaired, expected)
    assert_rows(old, old_rows)
    # 22:00 is a real zero-volume quote with distinct prices, including close=124.
    assert any(call.start <= confirmed[-1][0] <= call.end and call.response_rows for call in calls)
    assert_tail_budget(calls, closed, confirmed[21][0], HOUR, 3)


@pytest.mark.parametrize(("incomplete", "restore"), [(True, False), (False, True)],
                         ids=["current-raw", "closed-restored"])
def test_cold_second_portion_timeout_preserves_acquired_seconds(
        clock, local_source, pools, sqlite_reads, monkeypatch, incomplete, restore):
    from live_trading_indicators import datasources
    from live_trading_indicators.exceptions import OHLCVErrorDetails
    from support.source import Request

    assert datasources.BARS_FOR_INTERMEDIATE_SAVE == 10_000
    second = np.timedelta64(1, "s")
    start = utc("2025-01-01T23:59:36")
    midnight = utc("2025-01-02")
    rows = [(start + i * second, 100 + i, 105 + i, 98 + i, 102 + i,
             0 if i == 22 else 10 + i) for i in range(26)]
    key = (SYMBOL, "1s")
    # The failed call acquired 36..58. On retry the adapter never sends those rows again.
    source = local_source([{key: rows[:23]}, {key: rows[23:]}], history_start=start)
    clock.set("2025-01-02T00:00:01.005")
    pool = pools(start, with_incomplete_bar=incomplete, restore_empty_bars=restore)
    failure = TimeoutError(110, "second UTC-day portion")
    failure.request_token = "cold-second-portion"
    cause = OSError("local transport failure")
    request = source.bars_online_request

    def fail_new_day(symbol, timeframe, left, right):
        if left < midnight:
            return request(symbol, timeframe, left, right)
        source.requests.append(Request(source.state, symbol, str(timeframe), left, right, 0))
        try:
            raise cause
        except OSError:
            raise failure from cause

    with monkeypatch.context() as patch:
        patch.setattr(source, "bars_online_request", fail_new_day)
        with pytest.raises(TimeoutError) as rejected:
            pool.OHLCV(*key)

    assert rejected.value is failure
    assert failure.args == (110, "second UTC-day portion")
    assert failure.__cause__ is cause and failure.__context__ is cause
    assert failure.request_token == "cold-second-portion"
    assert failure.details == OHLCVErrorDetails(
        reason="read_failed", side=None, boundary_kind=None, requested_start=start,
        requested_end=clock.now() if incomplete else utc("2025-01-02T00:00:00.999"),
        known_start=None, known_end=None, observed_first=start, observed_last=rows[22][0],
    )
    completed, interrupted = source.requests
    print("COLD_PORTION_FAILURE", completed, interrupted)
    assert completed.start == start and rows[23][0] <= completed.end < midnight
    assert completed.response_rows == 23
    assert interrupted.start == midnight and interrupted.response_rows == 0
    db = pool.source_data.sql_bars_cache.sl3base
    assert db.execute("SELECT COUNT(*) FROM quotes").fetchone() == (0,)

    source.select(1)
    repaired, calls, closed = measure_refresh(lambda: pool.OHLCV(*key), source, sqlite_reads,
                                               clock, "cold-acquired-prefix-retry")
    assert_rows(repaired, rows if incomplete else rows[:-1])
    assert calls and all((call.symbol, call.timeframe) == key for call in calls)
    assert all(rows[22][0] <= call.start <= call.end < midnight + 2 * second for call in calls)
    assert any(call.start <= rows[23][0] <= call.end and call.response_rows for call in calls)
    sent = sum(call.response_rows for call in calls)
    assert (sent == 3 if incomplete else 2 <= sent <= 3)
    assert not closed


@pytest.fixture
def default_hourly_batch():
    from live_trading_indicators.datasources import BARS_FOR_INTERMEDIATE_SAVE

    assert BARS_FOR_INTERMEDIATE_SAVE == 10_000


def hourly_retry_rows(start, count):
    return [(start + i * HOUR, 100 + i, 105 + i, 98 + i, 102 + i,
             0 if i == 22 else 10 + i) for i in range(count)]


def assert_hourly_payloads(calls, offered):
    for call in calls:
        assert (call.symbol, call.timeframe) == (SYMBOL, "1h")
        assert call.response_rows == sum(call.start <= row[0] <= call.end for row in offered)


def reject_readonly_write(pool, read, monkeypatch, database, fail_date, persisted_dates, now):
    """Fail inside a real SQLite INSERT after observing the earlier committed keys."""
    from contextlib import closing
    import sqlite3

    cache = pool.source_data.sql_bars_cache
    connection = cache.sl3base
    save = cache.save_day
    caught = []

    def save_with_fault(instrument, timeframe, date, day, **kwargs):
        if date == fail_date.astype("datetime64[D]"):
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as observer:
                saved = observer.execute("SELECT day FROM quotes ORDER BY day").fetchall()
            assert saved == [(int(date.astype("datetime64[D]").astype(int)),) for date in persisted_dates]
            connection.execute("PRAGMA query_only=ON")
        try:
            return save(instrument, timeframe, date, day, **kwargs)
        except sqlite3.OperationalError as error:
            caught.append((error, error.args, error.__cause__, error.__context__))
            raise

    try:
        with monkeypatch.context() as fault:
            fault.setattr(cache, "save_day", save_with_fault)
            with pytest.raises(sqlite3.OperationalError) as rejected:
                read()
    finally:
        connection.execute("PRAGMA query_only=OFF")

    ((error, args, cause, context),) = caught
    assert rejected.value is error and error.sqlite_errorcode == sqlite3.SQLITE_READONLY
    assert error.args == args and error.__cause__ is cause and error.__context__ is context
    details = error.details
    print("READONLY_WRITE", fail_date, persisted_dates, repr(error), details)
    assert details.reason == "read_failed" and details.requested_end == now
    assert details.requested_start == persisted_dates[0]
    assert details.side is details.boundary_kind is details.known_start is details.known_end is None


def assert_hourly_restart(pools, source, sqlite_reads, start, database, rows, **options):
    source_index = len(source.requests)
    sql_index = len(sqlite_reads)
    reader = pools(start, quotation_database=str(database), with_incomplete_bar=False,
                   restore_empty_bars=False, **options)
    connection = reader.source_data.sql_bars_cache.sl3base
    assert connection.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    connection.execute("PRAGMA query_only=ON")
    restored = reader.OHLCV(SYMBOL, "1h")
    print("HOURLY_RESTART", source.requests[source_index:], sqlite_reads[sql_index:])
    assert source.requests[source_index:] == []
    days = sorted({str(row[0].astype("datetime64[D]")) for row in rows})
    assert [entry["day"] for entry in sqlite_reads[sql_index:] if entry["hit"]] == days
    assert_rows(restored, rows)


@pytest.mark.usefixtures("default_hourly_batch")
@pytest.mark.parametrize("failure_offset", [1, 2], ids=["middle-day", "last-closed-day"])
def test_sqlite_failure_keeps_later_days_from_one_acquired_batch(
        clock, local_source, pools, sqlite_reads, monkeypatch, tmp_path, failure_offset):
    start = utc("2025-01-01")
    rows = hourly_retry_rows(start, 74)
    key = (SYMBOL, "1h")
    database = tmp_path / "whole-days.sqlite"
    clock.set("2025-01-04T01:00:05")
    source = local_source([{key: rows}, {key: rows[-2:]}], history_start=start)
    options = dict(max_empty_bars_consecutive=-1)
    pool = pools(start, quotation_database=str(database), with_incomplete_bar=True,
                 restore_empty_bars=False, **options)

    def read():
        return pool.OHLCV(*key)

    reject_readonly_write(pool, read, monkeypatch, database, start + failure_offset * DAY,
                          [start + i * DAY for i in range(failure_offset)], clock.now())
    (cold,) = source.requests
    assert cold.start == start and cold.response_rows == 74
    assert_hourly_payloads([cold], rows)

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    recovered, calls, _ = measure_refresh(read, source, sqlite_reads, clock, "whole-day-sql-retry")
    assert sum(call.response_rows for call in calls) == 2
    assert_hourly_payloads(calls, rows[-2:])
    assert_rows(recovered, rows)
    # At midnight a closed-only reader covers exactly the three previously acquired days.
    clock.set("2025-01-04T00:00:15")
    assert_hourly_restart(pools, source, sqlite_reads, start, database, rows[:72], **options)


@pytest.mark.usefixtures("default_hourly_batch")
@pytest.mark.parametrize("filled", [False, True], ids=["same-gaps", "gaps-published"])
def test_deferred_sqlite_save_recovers_idempotently(
        clock, local_source, pools, sqlite_reads, monkeypatch, tmp_path, filled):
    start = utc("2025-01-01")
    rows = hourly_retry_rows(start, 217)
    gap_indexes = (13, 37)
    gapped = [row for i, row in enumerate(rows) if i not in gap_indexes]
    retry_rows = rows if filled else gapped
    key = (SYMBOL, "1h")
    database = tmp_path / "deferred-days.sqlite"
    clock.set("2025-01-10T00:00:05")
    source = local_source([{key: gapped}, {key: retry_rows}], history_start=start)
    options = dict(max_empty_bars_consecutive=-1)
    pool = pools(start, quotation_database=str(database), with_incomplete_bar=True,
                 restore_empty_bars=False, **options)

    def read():
        return pool.OHLCV(*key)

    reject_readonly_write(pool, read, monkeypatch, database, start + DAY,
                          [start + i * DAY for i in (0, 2, 3, 4, 5, 6, 7, 8)], clock.now())
    (cold,) = source.requests
    assert cold.start == start and cold.response_rows == 215
    assert_hourly_payloads([cold], gapped)

    source.select(1)
    attempts = []
    errors = []
    for attempt in (1, 2):
        clock.advance(np.timedelta64(5, "s"))
        offset = len(source.requests)
        try:
            result, calls, closed = measure_refresh(read, source, sqlite_reads, clock, f"deferred-sql-retry-{attempt}")
        except Exception as error:
            print("DEFERRED_RETRY_ERROR", attempt, repr(error), repr(error.__context__), source.requests[offset:])
            errors.append(error)
        else:
            attempts.append((result, calls, closed))
    if errors:
        raise errors[0]
    # A closed day already committed before the fault may be reused without requesting it.
    # If a missing hour is actually supplied on retry, expect the adapter's genuine fields.
    published = set()
    snapshots = []
    for i, (result, calls, closed) in enumerate(attempts):
        assert_hourly_payloads(calls, retry_rows)
        if i == 1:
            assert not closed
        expected = rows.copy()
        for index in gap_indexes:
            time = rows[index][0]
            if filled and any(call.start <= time <= call.end for call in calls):
                published.add(index)
            if index not in published:
                expected[index] = (time, np.nan, np.nan, np.nan, np.nan, 0)
        if filled:
            assert gap_indexes[1] in published, "the day whose write failed must accept the newly published hour"
        assert_rows(result, expected)
        snapshots.append((result, expected))
    for snapshot, expected in snapshots:
        assert_rows(snapshot, expected)
    assert_hourly_restart(pools, source, sqlite_reads, start, database, snapshots[-1][1][:216], **options)


@pytest.mark.usefixtures("default_hourly_batch")
@pytest.mark.parametrize("omitted_open", [True, False], ids=["omitted-open", "corrected-open"])
def test_rejected_live_open_is_not_a_confirmed_quote(
        clock, local_source, pools, sqlite_reads, tmp_path, omitted_open):
    from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars

    start = utc("2025-01-01")
    midnight = start + DAY
    rows = hourly_retry_rows(start, 25)
    corrected_open = (midnight, 240, 247, 237, 244, 19)
    key = (SYMBOL, "1h")
    source = local_source([{key: offered} for offered in (
        rows[:22],
        rows[:22] + rows[23:],   # Missing closed 22:00, genuine closed 23:00 and open 00:00.
        rows[:24],              # Cold control and warm retry see the same closed-only source.
        [rows[22], corrected_open],  # 23:00 now survives solely from the rejected acquisition.
    )], history_start=start)
    options = dict(with_incomplete_bar=True, restore_empty_bars=False, max_empty_bars_consecutive=0)
    pool = pools(start, **options)

    def read():
        return pool.OHLCV(*key)

    clock.set("2025-01-01T21:00:05")
    old = read()
    assert_rows(old, rows[:22])
    clock.set("2025-01-02T00:00:05")
    source.select(1)
    offset = len(source.requests)
    with pytest.raises(LTIExceptionTooManyEmptyBars) as rejected:
        read()
    assert rejected.value.consecutive == 1
    assert_hourly_payloads(source.requests[offset:], rows[:22] + rows[23:])
    assert all(any(call.start <= row[0] <= call.end for call in source.requests[offset:]) for row in rows[23:])
    assert pool.source_data.sql_bars_cache.sl3base.execute("SELECT COUNT(*) FROM quotes").fetchone() == (0,)

    clock.set("2025-01-02T00:00:10")
    if omitted_open:
        source.select(2)
        fresh = pools(start, quotation_database=str(tmp_path / "open-fresh.sqlite"), **options)
        assert_rows(fresh.OHLCV(*key), rows[:24])
        recovered, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "open-omitted")
        assert_hourly_payloads(calls, rows[:24])
        assert not closed
        assert_rows(recovered, rows[:24])
        clock.advance(np.timedelta64(5, "s"))

    source.select(3)
    corrected, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "open-corrected")
    assert_hourly_payloads(calls, [rows[22], corrected_open])
    assert any(call.start <= midnight <= call.end and call.response_rows for call in calls)
    assert not closed
    assert_rows(corrected, rows[:24] + [corrected_open])
    assert_rows(old, rows[:22])
    if omitted_open:
        assert_rows(recovered, rows[:24])


@pytest.mark.usefixtures("default_hourly_batch")
@pytest.mark.parametrize("high", [np.nan, 299, 305], ids=["nan-high", "invalid-range", "valid-correction"])
def test_retry_only_valid_ohlcv_can_replace_genuine_zero_volume(
        clock, local_source, pools, sqlite_reads, tmp_path, high):
    from live_trading_indicators.exceptions import LTIExceptionTooManyEmptyBars

    start = utc("2025-01-01")
    rows = hourly_retry_rows(start, 25)
    replacement = (rows[22][0], 300, high, 298, 302, 0)
    expected = rows.copy()
    if high == 305:
        expected[22] = replacement
    failed_payload = rows[:21] + rows[22:]
    retry_payload = [rows[21], replacement, rows[24]]
    key = (SYMBOL, "1h")
    source = local_source([{key: offered} for offered in (rows[:21], failed_payload, retry_payload, [])],
                          history_start=start)
    database = tmp_path / "zero-volume.sqlite"
    options = dict(max_empty_bars_consecutive=0)
    pool = pools(start, quotation_database=str(database), with_incomplete_bar=True,
                 restore_empty_bars=False, **options)

    def read():
        return pool.OHLCV(*key)

    clock.set("2025-01-01T20:00:05")
    old = read()
    assert_rows(old, rows[:21])

    source.select(1)
    clock.set("2025-01-02T00:00:05")
    offset = len(source.requests)
    with pytest.raises(LTIExceptionTooManyEmptyBars) as rejected:
        read()
    assert rejected.value.consecutive == 1
    failed_calls = source.requests[offset:]
    assert_hourly_payloads(failed_calls, failed_payload)
    assert any(call.start <= rows[22][0] < rows[23][0] <= call.end for call in failed_calls)
    cache = pool.source_data.sql_bars_cache
    assert cache.sl3base.execute("SELECT COUNT(*) FROM quotes").fetchone() == (0,)

    source.select(2)
    clock.advance(np.timedelta64(5, "s"))
    recovered, calls, closed = measure_refresh(read, source, sqlite_reads, clock, "zero-volume-retry")
    assert_hourly_payloads(calls, retry_payload)
    assert sum(call.response_rows for call in calls) == 3
    assert not closed
    assert_rows(old, rows[:21])

    instrument = Instrument(pool.datasource_name, SYMBOL)
    persisted = cache.load_day(instrument, recovered.timeframe, start.astype("datetime64[D]"))
    assert persisted is not None
    assert len(persisted) == 24
    print("RETRY_QUOTE_22", [getattr(recovered, field)[22] for field in ("open", "high", "low", "close", "volume")],
          "SQLITE_QUOTE_22", [getattr(persisted, field)[22] for field in ("open", "high", "low", "close", "volume")])
    source.select(3)
    assert_hourly_restart(pools, source, sqlite_reads, start, database, expected[:24], **options)
    assert_rows(persisted, expected[:24])
    assert_rows(recovered, expected)


def fix4_hourly_rows(start, step=HOUR, count=25, offset=0):
    # The FIX3 review vector uses offset zero and i = 0..24.
    return [(start + i * step, 100 + offset + i, 105 + offset + i,
             98 + offset + i, 102 + offset + i, 10 + offset + i)
            for i in range(count)]


def assert_fix4_tail(calls, closed_reads, rows, key, previous_open, step, new_intervals):
    assert_tail_budget(calls, closed_reads, previous_open, step, new_intervals)
    assert len(calls) <= 1, calls
    for call in calls:
        assert (call.symbol.lower(), call.timeframe) == key
        assert call.response_rows == sum(call.start <= row[0] <= call.end for row in rows)


@pytest.mark.usefixtures("default_hourly_batch")
@pytest.mark.parametrize("restore", [False, True], ids=["raw-gap", "restored-gap"])
@pytest.mark.parametrize("refresh_with_ohlcv", [False, True], ids=["sma-repeat", "sma-ohlcv-sma"])
def test_warmed_sma_recovers_late_closed_candle(
        clock, local_source, pools, sqlite_reads, restore, refresh_with_ohlcv):
    start = utc("2025-01-01")
    midnight = start + DAY
    rows = fix4_hourly_rows(start)
    missing = rows[:23] + rows[24:]
    key = ("coin", "1h")
    source = local_source([{key: state} for state in (missing, rows)], history_start=start)
    pool = pools(start, with_incomplete_bar=False, restore_empty_bars=restore)
    clock.set(midnight + np.timedelta64(5, "s"))

    def read_sma():
        return pool.SMA(*key, period=2)

    labels = [row[0] for row in rows[:24]]
    prefix = [np.nan] + [102.5 + i for i in range(22)]
    expected_before = prefix + [124 if restore else np.nan]
    expected_after = prefix + [124.5]
    first = read_sma()
    assert_values(first, labels, sma=expected_before)

    source.select(1)
    clock.advance(np.timedelta64(5, "s"))
    if refresh_with_ohlcv:
        direct, calls, closed_reads = measure_refresh(
            lambda: pool.OHLCV(*key), source, sqlite_reads, clock, "ohlcv-publishes-23")
        assert_rows(direct, rows[:24])
        assert_fix4_tail(calls, closed_reads, rows, key, midnight, HOUR, 0)
        (call,) = calls
        assert call.start <= labels[-1] <= call.end
        assert_values(first, labels, sma=expected_before)

    actual, calls, closed_reads = measure_refresh(read_sma, source, sqlite_reads, clock, "late-sma")
    assert_values(actual, labels, sma=expected_after)
    assert_values(first, labels, sma=expected_before)
    assert_fix4_tail(calls, closed_reads, rows, key, midnight, HOUR, 0)
    if not refresh_with_ohlcv:
        (call,) = calls
        assert call.start <= labels[-1] <= call.end

    current, calls, closed_reads = measure_refresh(
        lambda: pool.OHLCV(*key), source, sqlite_reads, clock, "ohlcv-after-late-sma")
    assert_rows(current, rows[:24])
    assert_fix4_tail(calls, closed_reads, rows, key, midnight, HOUR, 0)
    assert_values(first, labels, sma=expected_before)
    assert_values(actual, labels, sma=expected_after)
    if refresh_with_ohlcv:
        assert_rows(direct, rows[:24])


@pytest.mark.parametrize("history_days", [1, 3], ids=["one-day", "three-days"])
@pytest.mark.parametrize("hour", ["00:02", "12:00", "23:00"])
@pytest.mark.parametrize("incomplete", [False, True], ids=["closed", "current"])
def test_sma_minute_refresh_budget(
        clock, local_source, pools, sqlite_reads, history_days, hour, incomplete):
    opened = utc(f"2025-01-04T{hour}")
    start = utc("2025-01-04") - history_days * DAY
    key = ("coin", "1m")
    initial = raw_rows(start, opened + MINUTE, MINUTE)
    _, open_, high, low, close, volume = initial[-1]
    revised = (opened, open_, high + 20, low - 1, close + 10, volume + 1)
    following = (opened + MINUTE, close + 9, close + 30, close + 8, close + 20, volume + 2)
    corrected = initial[:-1] + [revised]
    states = (initial, corrected, corrected + [following])
    source = local_source([{key: state} for state in states], history_start=start)
    clock.set(opened + np.timedelta64(5, "s"))
    pool = pools(start, with_incomplete_bar=incomplete, restore_empty_bars=False)

    def read_sma():
        return pool.SMA(*key, period=2)

    snapshots = [(read_sma(), initial)]
    observations = []
    for name, state, new_intervals, seconds in (
        ("repeat", 0, 0, 5), ("correction", 1, 0, 10), ("next", 2, 1, 10)
    ):
        source.select(state)
        clock.set(opened + new_intervals * MINUTE + np.timedelta64(seconds, "s"))
        actual, calls, closed_reads = measure_refresh(read_sma, source, sqlite_reads, clock, f"sma-{name}")
        snapshots.append((actual, states[state]))
        observations.append((calls, closed_reads, states[state], new_intervals))

    for snapshot, published in snapshots:
        visible = published if incomplete else published[:-1]
        manual = [np.nan] + [(previous[4] + candle[4]) / 2
                             for previous, candle in zip(visible, visible[1:])]
        assert_values(snapshot, [row[0] for row in visible], sma=manual)
    for calls, closed_reads, published, new_intervals in observations:
        assert_fix4_tail(calls, closed_reads, published, key, opened, MINUTE, new_intervals)
        # Dense input makes the source interval's size and delivered rows observable.
        assert len(calls) == 1, calls
        (call,) = calls
        assert call.response_rows == 2 + new_intervals
        assert call.start <= opened - MINUTE <= opened + new_intervals * MINUTE <= call.end


@pytest.mark.usefixtures("default_hourly_batch")
def test_live_symbol_spellings_share_rollover_in_memory_and_sqlite(
        clock, local_source, pools, sqlite_reads, tmp_path):
    from contextlib import closing
    import sqlite3

    from live_trading_indicators import Timeframe
    from support.source import SOURCE_ID

    start = utc("2025-01-01")
    midnight = start + DAY
    series = {
        ("coin", "1h"): fix4_hourly_rows(start),
        ("other", "1h"): fix4_hourly_rows(start, offset=100),
        ("coin", "2h"): fix4_hourly_rows(start, step=2 * HOUR, count=13, offset=200),
    }
    aliases = {("COIN", "1h"): series[("coin", "1h")], ("COIN", "2h"): series[("coin", "2h")]}
    source = local_source([series | aliases], history_start=start)
    database = tmp_path / "aliases.sqlite"
    pool = pools(start, quotation_database=str(database), with_incomplete_bar=False, restore_empty_bars=False)
    sequence = (("coin", "1h"), ("COIN", "1h"), ("other", "1h"), ("COIN", "2h"))
    before_midnight = midnight - HOUR
    clock.set(before_midnight + np.timedelta64(5, "s"))
    snapshots = []

    for spelling, timeframe in sequence:
        rows = series[spelling.lower(), timeframe]
        step = rows[1][0] - rows[0][0]
        expected = [row for row in rows if row[0] + step <= before_midnight]
        first, calls, closed_reads = measure_refresh(
            lambda: pool.OHLCV(spelling, timeframe), source, sqlite_reads, clock, f"before-{spelling}-{timeframe}")
        assert_rows(first, expected)
        snapshots.append((first, expected))
        if spelling == "COIN" and timeframe == "1h":
            warm_alias = (calls, closed_reads, rows, (spelling.lower(), timeframe), before_midnight, step, 0)

    clock.set(midnight + np.timedelta64(5, "s"))

    def read_rollover(key, name, new_intervals):
        spelling, timeframe = key
        canonical = (spelling.lower(), timeframe)
        rows = series[canonical]
        step = rows[1][0] - rows[0][0]
        result, calls, closed_reads = measure_refresh(
            lambda: pool.OHLCV(*key), source, sqlite_reads, clock, f"{name}-{spelling}-{timeframe}")
        snapshots.append((result, rows[:-1]))
        assert_rows(result, rows[:-1])
        assert_fix4_tail(calls, closed_reads, rows, canonical, midnight - new_intervals * step, step, new_intervals)

    coin, alias, other, two_hour = sequence
    read_rollover(coin, "first-rollover", 1)
    read_rollover(alias, "after-lowercase-save", 0)
    read_rollover(alias, "uppercase-repeat", 0)
    read_rollover(other, "other-rollover", 1)
    read_rollover(two_hour, "other-timeframe-rollover", 1)
    assert_fix4_tail(*warm_alias)

    day = start.astype("datetime64[D]")
    day_number = int(day.astype(int))
    keys = sorted((SOURCE_ID, symbol, Timeframe.cast(timeframe).value, day_number)
                  for symbol, timeframe in series)
    cache = pool.source_data.sql_bars_cache
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as stored:
        assert stored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        stored_keys = stored.execute("SELECT source, symbol, timeframe, day FROM quotes JOIN series USING (series_id) "
                                     "ORDER BY 1, 2, 3, 4")
        assert stored_keys.fetchall() == keys
        sql = "SELECT * FROM quotes JOIN series USING (series_id) ORDER BY source, symbol, timeframe, day"
        before_repeats = stored.execute(sql).fetchall()
        for spelling, timeframe in sequence:
            result = cache.load_day(pool.source_data.instrument(spelling), Timeframe.cast(timeframe), day)
            assert_rows(result, series[spelling.lower(), timeframe][:-1])

        # A real SQLite write would fail, even if it attempted to overwrite identical values.
        cache.sl3base.execute("PRAGMA query_only=ON")
        try:
            for key in sequence:
                read_rollover(key, "read-only-repeat", 0)
        finally:
            cache.sl3base.execute("PRAGMA query_only=OFF")
        assert stored.execute(sql).fetchall() == before_repeats

    for snapshot, expected in snapshots:
        assert_rows(snapshot, expected)
