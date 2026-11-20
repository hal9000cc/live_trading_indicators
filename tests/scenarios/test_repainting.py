import numpy as np

from assertions import assert_rows, assert_values
from test_indicator_ranges import assert_same, batch


def test_zigzag_endpoint_repaints_but_confirmed_pivots_remain(clock, local_source, pools):
    closes = [10, 12, 15, 13, 11, 9, 10]
    rows = [(np.datetime64("2025-01-01T00", "ms") + np.timedelta64(i, "h"),
             close, close + 1, close - 1, close, 3) for i, close in enumerate(closes)]
    updated = rows[:-1] + [(rows[-1][0], 10, 14, 9, 13, 6)]
    source = local_source([{("test", "1h"): values} for values in (rows, updated)])
    clock.set("2025-01-01T06:05:00")
    pool = pools("2025-01-01", with_incomplete_bar=True)
    kwargs = {"delta": 0.2, "depth": 1, "end_points": True}
    first = pool.ZigZag("test", "1h", **kwargs)
    assert_values(first, [row[0] for row in rows],
                  pivots=[9, np.nan, 16, np.nan, np.nan, 8, 11], pivot_types=[-1, 0, 1, 0, 0, -1, 1])
    assert_same(first, batch(rows, "ZigZag", kwargs, first.time[0], first.time[-1] + np.timedelta64(1, "h")))
    source.select(1)
    clock.advance(np.timedelta64(1, "s"))
    changed = pool.ZigZag("test", "1h", **kwargs)
    assert_values(changed, [row[0] for row in rows],
                  pivots=[9, np.nan, 16, np.nan, np.nan, 8, 14], pivot_types=[-1, 0, 1, 0, 0, -1, 1])
    assert_same(changed, batch(updated, "ZigZag", kwargs, changed.time[0],
                               changed.time[-1] + np.timedelta64(1, "h")))
    np.testing.assert_array_equal(first.pivots[:-1], changed.pivots[:-1])
    assert first.pivots[-1] != changed.pivots[-1]
    assert_rows(pool.OHLCV("test", "1h"), updated)


def test_accumulators_reset_at_requested_range(clock, local_source, pools):
    rows = [("2025-01-01", 10, 12, 9, 12, 3), ("2025-01-02", 11, 15, 9, 15, 6),
            ("2025-01-03", 12, 18, 12, 18, 9), ("2025-01-04", 14, 21, 12, 21, 12)]
    local_source([{("test", "1d"): rows}])
    pool = pools("2025-01-01", "2025-01-04")
    # Both retained rows close at high: ADL starts with 9, not with the earlier cumulative 18.
    assert_values(pool.ADL("test", "1d", "2025-01-03", "2025-01-04", ma_period=2),
                  ["2025-01-03", "2025-01-04"], adl=[9, 21], adl_smooth=[np.nan, 15])
    # Typical prices 16 and 18, weighted by 9 and 12: (16*9+18*12)/21 = 120/7.
    assert_values(pool.VWAP("test", "1d", "2025-01-03", "2025-01-04"),
                  ["2025-01-03", "2025-01-04"], vwap=[16, 120 / 7])
