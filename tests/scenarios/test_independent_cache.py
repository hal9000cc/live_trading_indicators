"""Independent manual oracles through public Indicators and real SQLite."""

from contextlib import closing
import sqlite3

import numpy as np
import pytest


def assert_bars(actual, expected):
    assert len(actual) == len(expected), "OHLCV row count"
    for column, field in enumerate(("time", "open", "high", "low", "close", "volume")):
        wanted = np.array([row[column] for row in expected],
                          dtype="datetime64[ms]" if column == 0 else "float64")
        np.testing.assert_array_equal(getattr(actual, field), wanted, err_msg=f"field={field}")


def test_small_live_update_close_next_and_sqlite_restart(clock, local_source, pools, clear_data, request):
    history = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(hour, "h"),
                10, 13, 8, 12, 2) for hour in range(24)]
    first = ("2025-01-02T00", 12, 16, 11, 14, 3)
    updated = ("2025-01-02T00", 12, 18, 10, 17, 5)
    opened = ("2025-01-02T01", 17, 17, 17, 17, 0)
    next_bar = ("2025-01-02T01", 17, 19, 16, 18, 7)
    source = local_source([{("test", "1h"): history + rows} for rows in
                           ([first], [updated], [updated, opened], [updated, next_bar])])
    clock.set("2025-01-02T00:10")
    pool = pools("2025-01-01T23:00", with_incomplete_bar=True)
    initial = pool.OHLCV("test", "1h")
    assert_bars(initial, history[-1:] + [first])

    source.select(1)
    clock.advance(np.timedelta64(10, "m"))
    changed = pool.OHLCV("test", "1h")
    assert_bars(changed, history[-1:] + [updated])
    assert_bars(pool.OHLCV("test", "1h"), history[-1:] + [updated])

    source.select(2)
    clock.set("2025-01-02T01:16")
    assert_bars(pool.OHLCV("test", "1h"), history[-1:] + [updated, opened])
    source.select(3)
    clock.advance(np.timedelta64(1, "s"))
    assert_bars(pool.OHLCV("test", "1h"), history[-1:] + [updated, next_bar])

    # After 01:00 opens, 00:00 is the retained closed anchor on the active UTC day.
    assert [(r.state, r.symbol, r.timeframe, r.start, r.end, r.response_rows) for r in source.requests] == [
        (state, "test", "1h", np.datetime64(start, "ms"), np.datetime64(end, "ms"), rows)
        for state, start, end, rows in [
            (0, "2025-01-01T00", "2025-01-02T00:10:00.001", 25),
            (1, "2025-01-02T00", "2025-01-02T00:20:00.001", 1),
            (1, "2025-01-02T00", "2025-01-02T00:20:00.001", 1),
            (2, "2025-01-02T00", "2025-01-02T01:16:00.001", 2),
            (3, "2025-01-02T00", "2025-01-02T01:16:01.001", 2),
        ]
    ]
    sma = pool.SMA("test", "1h", period=2)
    np.testing.assert_array_equal(sma.time, np.array(
        ["2025-01-01T23", "2025-01-02T00", "2025-01-02T01"], dtype="datetime64[ms]"))
    # Adjacent closes are 12, 12, 17, 18: manual arithmetic, no LTI oracle.
    np.testing.assert_allclose(sma.sma, [12, 14.5, 17.5], rtol=0, atol=1e-12)
    # SMA consumes a fresh native tail and the already accepted closed history.
    assert len(source.requests) == 6
    sma_read = source.requests[-1]
    assert (sma_read.state, sma_read.symbol, sma_read.timeframe, sma_read.start, sma_read.end,
            sma_read.response_rows) == (
        3, "test", "1h", np.datetime64("2025-01-02T00", "ms"), np.datetime64("2025-01-02T01:16:01.001", "ms"), 2)
    assert pool.source_data.count_file_load == 0

    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone() == (1,)
    before_restart = list(source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()
    restarted = pools("2025-01-01T23:00", "2025-01-01T23:59:59")
    assert_bars(restarted.OHLCV("test", "1h"), history[-1:])
    assert_bars(restarted.OHLCV("test", "1h"), history[-1:])
    assert source.requests == before_restart, "Confirmed history must survive an Indicators restart"
    assert restarted.source_data.count_file_load == 1
    assert_bars(initial, history[-1:] + [first])
    assert_bars(changed, history[-1:] + [updated])
    request.node.user_properties.extend([
        ("source_requests", repr(source.requests)),
        ("temporary_database", clear_data["quotation_database"]),
        ("restart_source_requests_added", len(source.requests) - len(before_restart)),
        ("confirmed_sqlite_days", 1),
    ])


@pytest.mark.parametrize("field,column", [("time", 0), ("open", 1), ("high", 2), ("low", 3),
                                         ("close", 4), ("volume", 5), ("OHLCV row count", None)])
def test_manual_expected_mutation_is_detected(clock, local_source, pools, field, column):
    rows = [("2025-01-01", 10, 15, 8, 12, 2), ("2025-01-02", 12, 18, 11, 17, 5)]
    local_source([{("test", "1d"): rows}])
    actual = pools("2025-01-01", "2025-01-02").OHLCV("test", "1d")
    assert_bars(actual, rows)
    mutated = list(rows)
    if column is None:
        mutated.pop()
    else:
        row = list(mutated[-1])
        row[column] = np.datetime64(row[column], "ms") + np.timedelta64(1, "ms") if column == 0 else row[column] + 1
        mutated[-1] = tuple(row)
    with pytest.raises(AssertionError, match=field):
        assert_bars(actual, mutated)


def test_flex_cache_extension_fetches_only_missing_days(clock, local_source, pools):
    rows = [("2025-01-01", 10, 15, 8, 12, 2), ("2025-01-02", 12, 18, 11, 17, 5),
            ("2025-01-03", 17, 20, 16, 19, 7), ("2025-01-04", 19, 23, 18, 22, 11)]
    source = local_source([{("test", "1d"): rows}])
    pool = pools()
    assert_bars(pool.OHLCV("test", "1d", "2025-01-02", "2025-01-02"), rows[1:2])
    before = list(source.requests)
    assert_bars(pool.OHLCV("test", "1d", "2025-01-02", "2025-01-02"), rows[1:2])
    assert source.requests == before
    assert_bars(pool.OHLCV("test", "1d", "2025-01-01", "2025-01-03"), rows[:3])
    assert_bars(pool.OHLCV("test", "1d", "2025-01-01", "2025-01-04"), rows)
    assert [(r.start, r.end) for r in source.requests] == [
        (np.datetime64(day, "ms"), np.datetime64(day, "ms") + np.timedelta64(1, "D") - np.timedelta64(1, "ms"))
        for day in ("2025-01-02", "2025-01-01", "2025-01-03", "2025-01-04")]
    assert all(r.symbol == "test" and r.timeframe == "1d" for r in source.requests)
    pool.source_data.sql_bars_cache.sl3base.close()
    before_restart = list(source.requests)
    assert_bars(pools("2025-01-01", "2025-01-04").OHLCV("test", "1d"), rows)
    assert source.requests == before_restart


def test_restart_reuses_confirmed_rows_even_if_source_history_changes(clock, local_source, pools, clear_data):
    rows = [("2025-01-01", 10, 15, 8, 12, 2), ("2025-01-02", 12, 18, 11, 17, 5)]
    changed = [("2025-01-01", 90, 99, 80, 95, 100), ("2025-01-02", 95, 100, 90, 99, 100)]
    source = local_source([{("test", "1d"): rows}, {("test", "1d"): changed}])
    pool = pools("2025-01-01", "2025-01-02")
    assert_bars(pool.OHLCV("test", "1d"), rows)
    source.select(1)
    assert_bars(pool.OHLCV("test", "1d"), rows)
    assert len(source.requests) == 1
    pool.source_data.sql_bars_cache.sl3base.close()
    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone() == (2,)
    assert_bars(pools("2025-01-01", "2025-01-02").OHLCV("test", "1d"), rows)
    assert len(source.requests) == 1
    assert source.requests[0].state == 0


def test_cache_keys_separate_symbol_and_native_timeframe(clock, local_source, pools, clear_data):
    alpha = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(i, "h"),
              10, 15, 8, 12, 2) for i in range(24)]
    beta = [(row[0], 90, 99, 80, 95, 100) for row in alpha]
    daily = [("2025-01-01", 20, 25, 18, 22, 7)]
    source = local_source([{("alpha", "1h"): alpha, ("beta", "1h"): beta, ("alpha", "1d"): daily}])
    pool = pools("2025-01-01", "2025-01-01")
    for symbol, timeframe, expected in (("alpha", "1h", alpha), ("beta", "1h", beta), ("alpha", "1d", daily)):
        assert_bars(pool.OHLCV(symbol, timeframe), expected)
    assert [(r.symbol, r.timeframe) for r in source.requests] == [("alpha", "1h"), ("beta", "1h"), ("alpha", "1d")]
    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        stored = database.execute("SELECT symbol, timeframe FROM quotes JOIN series USING (series_id) "
                                  "ORDER BY symbol, timeframe")
        assert stored.fetchall() == [
            ("alpha", 3_600_000), ("alpha", 86_400_000), ("beta", 3_600_000)]
    pool.source_data.sql_bars_cache.sl3base.close()
    restarted = pools("2025-01-01", "2025-01-01")
    for symbol, timeframe, expected in (("beta", "1h", beta), ("alpha", "1d", daily), ("alpha", "1h", alpha)):
        assert_bars(restarted.OHLCV(symbol, timeframe), expected)
    assert len(source.requests) == 3


def test_restart_refreshes_unconfirmed_bar_instead_of_caching_it(clock, local_source, pools, clear_data, request):
    history = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(i, "h"),
                10, 15, 8, 12, 2) for i in range(24)]
    initial = ("2025-01-02T00", 12, 18, 11, 17, 5)
    changed = ("2025-01-02T00", 12, 20, 10, 19, 7)
    source = local_source([{("test", "1h"): history + [bar]} for bar in (initial, changed)])
    clock.set("2025-01-02T00:20")
    pool = pools("2025-01-01T23:00", with_incomplete_bar=True)
    before_restart = pool.OHLCV("test", "1h")
    assert_bars(before_restart, history[-1:] + [initial])
    assert pool.source_data.count_file_load == 0
    pool.source_data.sql_bars_cache.sl3base.close()
    source.select(1)
    clock.advance(np.timedelta64(1, "m"))
    restarted = pools("2025-01-01T23:00", with_incomplete_bar=True)
    assert_bars(restarted.OHLCV("test", "1h"), history[-1:] + [changed])
    assert [(r.state, r.symbol, r.timeframe, r.start, r.end, r.response_rows) for r in source.requests] == [
        (0, "test", "1h", np.datetime64("2025-01-01T00", "ms"), np.datetime64("2025-01-02T00:20:00.001", "ms"), 25),
        (1, "test", "1h", np.datetime64("2025-01-02T00", "ms"), np.datetime64("2025-01-02T00:21:00.001", "ms"), 1),
    ]
    assert restarted.source_data.count_file_load == 1
    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone() == (1,)
    assert_bars(before_restart, history[-1:] + [initial])
    request.node.user_properties.append(("source_requests", repr(source.requests)))


def test_empty_confirmed_days_are_cached_across_restart(clock, local_source, pools, clear_data):
    source = local_source([{("test", "1d"): []}])
    expected = [(day, np.nan, np.nan, np.nan, np.nan, 0) for day in ("2025-01-01", "2025-01-02")]
    pool = pools("2025-01-01", "2025-01-02", restore_empty_bars=False)
    assert_bars(pool.OHLCV("test", "1d"), expected)
    assert_bars(pool.OHLCV("test", "1d"), expected)
    assert len(source.requests) == 1
    pool.source_data.sql_bars_cache.sl3base.close()
    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone() == (2,)
    restarted = pools("2025-01-01", "2025-01-02", restore_empty_bars=False)
    assert_bars(restarted.OHLCV("test", "1d"), expected)
    assert len(source.requests) == 1


def test_source_failure_is_propagated_and_does_not_persist_empty_success(clock, local_source, pools,
                                                                       clear_data, monkeypatch):
    rows = [("2025-01-01", 10, 15, 8, 12, 2)]
    source = local_source([{("test", "1d"): rows}])
    request = source.bars_online_request
    failure = RuntimeError("independent source failure")

    def broken_request(*args):
        request(*args)
        raise failure

    monkeypatch.setattr(source, "bars_online_request", broken_request)
    pool = pools("2025-01-01", "2025-01-01")
    with pytest.raises(RuntimeError, match="independent source failure") as error:
        pool.OHLCV("test", "1d")
    assert error.value is failure
    with closing(sqlite3.connect(clear_data["quotation_database"])) as database:
        assert database.execute("SELECT count(*) FROM quotes").fetchone() == (0,)
    pool.source_data.sql_bars_cache.sl3base.close()
    monkeypatch.setattr(source, "bars_online_request", request)
    assert_bars(pools("2025-01-01", "2025-01-01").OHLCV("test", "1d"), rows)
    assert len(source.requests) == 2, "A failed request must be retried rather than cached as empty"
