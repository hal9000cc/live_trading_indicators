from pathlib import Path

import numpy as np
import pytest

import live_trading_indicators as lti

from .helpers import result_rows


SYMBOL = "hourly-regression"
HISTORY = np.datetime64("2024-01-09", "ms")
TODAY = np.datetime64("2024-01-10", "ms")
NOW = np.datetime64("2024-01-10T12:30:20", "ms")
HOUR = np.timedelta64(1, "h")


def hourly_rows(count):
    return [
        (HISTORY + i * HOUR, 100 + 5 * i, 104 + 5 * i, 98 + 5 * i, 103 + 5 * i, 10 + i)
        for i in range(count)
    ]


def test_live_hourly_cache_round_trip(clock, local_source, pools, lti_environment, request):
    clock.set(NOW)
    # The small control supplies the current, still-forming 12:00 bar as well.
    native = hourly_rows(37)
    source = local_source([{(SYMBOL, "1h"): native}])
    cold = pools(HISTORY, restore_empty_bars=True)
    cold_rows = result_rows(cold.OHLCV(SYMBOL, "1h", TODAY))
    assert cold_rows == native[24:36]
    assert any(call.start == HISTORY for call in source.requests)

    database = Path(cold.config["quotation_database"])
    assert database.is_relative_to(lti_environment.root)
    assert database.is_file()
    sqlite_bytes = database.stat().st_size
    assert sqlite_bytes > 0

    source.requests.clear()
    warm = pools(HISTORY, restore_empty_bars=True)
    warm_rows = result_rows(warm.OHLCV(SYMBOL, "1h", TODAY))
    assert warm_rows == cold_rows
    assert source.requests and all(call.start >= TODAY for call in source.requests)
    request.node.user_properties.extend([
        ("temporary_root", str(lti_environment.root)),
        ("sqlite_file", str(database)),
        ("sqlite_bytes", str(sqlite_bytes)),
        ("lti_module", str(Path(lti.__file__).resolve())),
        ("warm_first_source_request", str(source.requests[0].start)),
        ("identical_closed_rows", str(len(warm_rows))),
    ])


@pytest.fixture(params=["missing-midnight", "real-midnight"])
def hourly_case(request, clock, local_source, pools):
    clock.set(NOW)
    native = hourly_rows(36)
    if request.param == "missing-midnight":
        del native[24]
    local_source([{(SYMBOL, "1h"): native}])
    pool = pools(HISTORY, restore_empty_bars=True)
    actual = pool.OHLCV(SYMBOL, "1h", time_begin=TODAY)
    return actual, [row for row in native if row[0] >= TODAY]


def test_live_day_has_no_future_timestamps(hourly_case, request):
    actual, _ = hourly_case
    request.node.user_properties.append(("actual_axis", ", ".join(map(str, actual.time))))
    future = actual.time[actual.time > NOW]
    assert not np.isnat(actual.time).any(), f"invalid timestamp in {actual.time}"
    assert future.size == 0, f"timestamps later than {NOW}: {', '.join(map(str, future))}"


def test_live_day_preserves_supplied_closed_bars(hourly_case):
    actual, expected = hourly_case
    source_times = {row[0] for row in expected}
    matching = [row for row in result_rows(actual) if row[0] in source_times]
    assert matching == expected
