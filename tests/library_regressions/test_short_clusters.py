import numpy as np
import pytest

from .helpers import result_rows


SYMBOL = "short-clusters"
HOUR_START = np.datetime64("2024-03-02T00:00:00", "ms")
HOUR_ROW = (HOUR_START, 12, 22, 10, 16.5, 225)

# H/L/C each get one third of each minute's volume. On the 12 unit-width bins
# spanning [10, 22], the final bin gets 75 + 45 = 120, versus 75 at 10 and 30 at 16.5.
WINNING_MIDPOINT = (21 + 22) / 2


@pytest.fixture
def short_cluster_input(clock, local_source, pools):
    # Five minutes after close, the source has the closed hour and its 60 minutes only.
    clock.set("2024-03-02T01:05:00")
    minutes = [
        (HOUR_START + np.timedelta64(i, "m"), 12, 22, 10, 22 if i < 45 else 16.5, 3 if i < 45 else 6)
        for i in range(60)
    ]
    local_source([{(SYMBOL, "1h"): [HOUR_ROW], (SYMBOL, "1m"): minutes}])
    return pools(HOUR_START, with_incomplete_bar=True), minutes


def test_short_cluster_native_bars_available(short_cluster_input):
    pool, minutes = short_cluster_input
    assert result_rows(pool.OHLCV(SYMBOL, "1h")) == [HOUR_ROW]
    actual = result_rows(pool.OHLCV(SYMBOL, "1m"))
    # Keep all 60 real minutes exact, without requiring a policy for the
    # restored tail of this live request after the supplied closed hour.
    closed_hour = [row for row in actual if HOUR_START <= row[0] < HOUR_START + np.timedelta64(1, "h")]
    assert closed_hour == minutes


@pytest.fixture
def clusters(short_cluster_input):
    pool, _ = short_cluster_input
    return lambda: pool.VolumeClusters(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=5)


def test_short_volume_clusters_hour_axis(clusters):
    np.testing.assert_array_equal(clusters().time, [HOUR_START])


def test_short_volume_clusters_mv_price_shape(clusters):
    assert clusters().mv_price.shape == (1,)


def test_short_volume_clusters_mv_price_midpoint(clusters):
    np.testing.assert_array_equal(clusters().mv_price, [WINNING_MIDPOINT])
