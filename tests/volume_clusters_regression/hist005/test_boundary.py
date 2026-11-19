import numpy as np
import pytest

def assert_bars(actual, expected):
    assert len(actual) == len(expected), "OHLCV row count"
    for column, field in enumerate(("time", "open", "high", "low", "close", "volume")):
        wanted = np.array([row[column] for row in expected],
                          dtype="datetime64[ms]" if column == 0 else "float64")
        np.testing.assert_array_equal(getattr(actual, field), wanted, err_msg=f"field={field}")


@pytest.mark.parametrize("indicator", ["OHLCVM", "VolumeClusters"])
def test_two_bin_volume_peak_is_one_manual_price_per_bar(clock, local_source, pools, indicator):
    # Four raw quarters per hour: each contributes 2 at low=1 and 4 at high/close=4.
    # Two bins [1, 2.5, 4] therefore hold [8, 16]; the peak midpoint is 3.25.
    quarters = [(time, 2, 4, 1, 4, 6) for time in np.arange(
        np.datetime64("2025-01-01", "ms"), np.datetime64("2025-01-02", "ms"), np.timedelta64(15, "m"))]
    hours = [(time, 2, 4, 1, 4, 24) for time in np.arange(
        np.datetime64("2025-01-01", "ms"), np.datetime64("2025-01-02", "ms"), np.timedelta64(1, "h"))]
    source = local_source([{("test", "15m"): quarters, ("test", "1h"): hours}])
    pool = pools("2025-01-01T00:00", "2025-01-01T01:59:59.999")
    actual = getattr(pool, indicator)("test", "1h", timeframe_low="15m", bars_on_bins=2)
    assert_bars(actual, hours[:2])
    assert {r.timeframe for r in source.requests} == {"15m", "1h"}
    if indicator == "VolumeClusters":
        np.testing.assert_array_equal(actual.clusters_price, [[1, 2.5, 4], [1, 2.5, 4]])
        np.testing.assert_array_equal(actual.clusters_volume, [[8, 16], [8, 16]])
    np.testing.assert_array_equal(actual.mv_price, [3.25, 3.25], err_msg="One peak price per OHLCV bar")
