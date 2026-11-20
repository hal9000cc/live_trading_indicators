import sqlite3
from contextlib import closing

import numpy as np
import pytest

from assertions import assert_rows, assert_values


def test_history_update_close_next_and_restart(clock, local_source, pools, clear_data):
    history = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(i, "h"),
                10 + i, 12 + i, 9 + i, 11 + i, 100 + i) for i in range(24)]
    first = [("2025-01-02T00", 34, 36, 33, 35, 124),
             ("2025-01-02T01", 35, 37, 34, 36, 125),
             ("2025-01-02T02", 36, 38, 35, 37, 10)]
    updated = first[:-1] + [("2025-01-02T02", 36, 40, 34, 39, 20)]
    closed = updated + [("2025-01-02T03", 39, 39, 39, 39, 0)]
    next_bar = closed[:-1] + [("2025-01-02T03", 39, 42, 38, 41, 7)]
    source = local_source([{("test", "1h"): history + rows} for rows in (first, updated, closed, next_bar)])
    clock.set("2025-01-02T02:10:00")
    pool = pools("2025-01-01T22:00:00", with_incomplete_bar=True)

    initial = pool.OHLCV("test", "1h")
    assert_rows(initial, history[-2:] + first)
    assert [(r.start, r.end) for r in source.requests] == [
        (np.datetime64("2025-01-01T00:00:00.000"), np.datetime64("2025-01-02T02:10:00.001"))]
    initial_times = [row[0] for row in history[-2:] + first]
    initial_sma = pool.SMA("test", "1h", period=2)
    assert_values(initial_sma, initial_times, sma=[32.5, 33.5, 34.5, 35.5, 36.5])

    source.select(1)
    clock.advance(np.timedelta64(5, "m"))
    changed = pool.OHLCV("test", "1h")
    assert_rows(changed, history[-2:] + updated)
    assert_rows(changed[:-1], history[-2:] + first[:-1])
    changed_sma = pool.SMA("test", "1h", period=2)
    assert_values(changed_sma, initial_times, sma=[32.5, 33.5, 34.5, 35.5, 37.5])
    assert_rows(pool.OHLCV("test", "1h"), history[-2:] + updated)

    source.select(2)
    clock.set("2025-01-02T03:00:00")
    at_rollover = pool.OHLCV("test", "1h")
    assert_rows(at_rollover, history[-2:] + closed)
    source.select(3)
    clock.advance(np.timedelta64(1, "s"))
    final = pool.OHLCV("test", "1h")
    assert_rows(final, history[-2:] + next_bar)
    assert_rows(final[:-1], history[-2:] + updated)
    assert_values(pool.SMA("test", "1h", period=2), initial_times + ["2025-01-02T03"],
                  sma=[32.5, 33.5, 34.5, 35.5, 37.5, 40])
    assert_rows(initial, history[-2:] + first)
    assert_rows(changed, history[-2:] + updated)
    assert_rows(at_rollover, history[-2:] + closed)
    assert_values(initial_sma, initial_times, sma=[32.5, 33.5, 34.5, 35.5, 36.5])
    assert_values(changed_sma, initial_times, sma=[32.5, 33.5, 34.5, 35.5, 37.5])

    assert len(source.requests) == 8  # OHLCV and SMA each refresh live data.
    assert all(r.timeframe == "1h" and r.symbol == "test" for r in source.requests)
    # Each refresh overlaps the last accepted closed hour. At 03:00 the source
    # still has to confirm 02:00, so the overlap moves to 02:00 on the next read.
    assert [(r.state, r.start, r.end, r.response_rows) for r in source.requests] == [
        (state, np.datetime64(start, "ms"), np.datetime64(end, "ms"), rows)
        for state, start, end, rows in [
            (0, "2025-01-01T00", "2025-01-02T02:10:00.001", 27),
            (0, "2025-01-02T01", "2025-01-02T02:10:00.001", 2),
            (1, "2025-01-02T01", "2025-01-02T02:15:00.001", 2),
            (1, "2025-01-02T01", "2025-01-02T02:15:00.001", 2),
            (1, "2025-01-02T01", "2025-01-02T02:15:00.001", 2),
            (2, "2025-01-02T01", "2025-01-02T03:00:00.001", 3),
            (3, "2025-01-02T02", "2025-01-02T03:00:01.001", 2),
            (3, "2025-01-02T02", "2025-01-02T03:00:01.001", 2),
        ]
    ]

    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        database.execute("SELECT 1")
    requests_before = list(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()
    restarted = pools("2025-01-01T22:00:00", "2025-01-01T23:59:59")
    assert_rows(restarted.OHLCV("test", "1h"), history[-2:])
    assert_rows(restarted.OHLCV("test", "1h"), history[-2:])
    assert source.requests == requests_before
    assert restarted.source_data.count_file_load == 1


def test_comparator_detects_in_memory_mismatch(clock, local_source, pools):
    rows = [("2025-01-01", 10, 12, 9, 11, 100), ("2025-01-02", 11, 14, 10, 13, 200)]
    local_source([{("test", "1d"): rows}])
    actual = pools("2025-01-01", "2025-01-02").OHLCV("test", "1d")
    assert_rows(actual, rows)
    changed = list(rows)
    changed[-1] = (*rows[-1][:-1], 201)
    with pytest.raises(AssertionError, match="time=2025-01-02.*field=volume.*expected=201.0 actual=200.0"):
        assert_rows(actual, changed)
