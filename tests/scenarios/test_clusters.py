import numpy as np
import pytest

from assertions import assert_rows, assert_values
from data import SYMBOLS


@pytest.mark.parametrize("symbol", SYMBOLS)
@pytest.mark.parametrize("live", [False, True])
def test_clusters_multitimeframe(clock, local_source, pools, symbol, live):
    # Each raw minute is O=10 H=12 L=9 C=12 V=3. In each hour the 180 samples
    # contribute 60 units at 9 and 120 units at 12; 12 bins cover [9, 12].
    minutes = [(time, 10, 12, 9, 12, 3) for time in np.arange(
        np.datetime64("2022-07-01", "ms"), np.datetime64("2022-07-03", "ms"), np.timedelta64(1, "m"))]
    hours = [(time, 10, 12, 9, 12, 180) for time in np.arange(
        np.datetime64("2022-07-01", "ms"), np.datetime64("2022-07-03", "ms"), np.timedelta64(1, "h"))]
    source = local_source([{(symbol, "1m"): minutes, (symbol, "1h"): hours}])
    clock.set("2022-07-02T23:59:00") if live else clock.set("2022-07-10")
    pool = pools("2022-07-01", None if live else "2022-07-02")
    ohlcvm = pool.OHLCVM(symbol, "1h")
    clusters = pool.VolumeClusters(symbol, "1h")
    expected_hours = hours[:-1] if live else hours
    assert_rows(ohlcvm, expected_hours)
    assert_rows(clusters, expected_hours)
    assert_values(ohlcvm, ohlcvm.time, mv_price=[11.875] * len(ohlcvm))
    assert_values(clusters, ohlcvm.time, clusters_price=np.tile(np.linspace(9, 12, 13), (len(ohlcvm), 1)),
                  clusters_volume=np.tile([60] + [0] * 10 + [120], (len(ohlcvm), 1)))
    assert_values(clusters, ohlcvm.time, mv_price=[11.875] * len(ohlcvm))
    assert {r.timeframe for r in source.requests} == {"1m", "1h"}


@pytest.mark.parametrize("tf,end,counts", [
    ("1M", "2024-06-30", [31, 29, 31, 30, 31, 30]),
    ("3M", "2024-12-31", [91, 91, 92, 92]),
    ("1Y", "2025-12-31", [366, 365])])
def test_calendar_clusters(clock, local_source, pools, tf, end, counts):
    clock.set("2026-01-10")
    rows = [(time, 10, 12, 9, 12, 3) for time in np.arange(
        np.datetime64("2024-01-01", "ms"), np.datetime64(end, "ms") + np.timedelta64(1, "D"),
        np.timedelta64(1, "D"))]
    source = local_source([{("test", "1d"): rows}])
    pool = pools("2024-01-01", end)
    ohlcvm = pool.OHLCVM("test", tf, timeframe_low="1d")
    clusters = pool.VolumeClusters("test", tf, timeframe_low="1d")
    times = {"1M": ["2024-01-01", "2024-02-01", "2024-03-01", "2024-04-01", "2024-05-01", "2024-06-01"],
             "3M": ["2024-01-01", "2024-04-01", "2024-07-01", "2024-10-01"],
             "1Y": ["2024-01-01", "2025-01-01"]}[tf]
    expected = [(time, 10, 12, 9, 12, 3 * count) for time, count in zip(times, counts)]
    assert_rows(ohlcvm, expected)
    assert_rows(clusters, expected)
    bins = min(counts) // 5
    levels = np.linspace(9, 12, bins + 1)
    assert_values(clusters, times, clusters_price=np.tile(levels, (len(counts), 1)),
                  clusters_volume=[[count] + [0] * (bins - 2) + [count * 2] for count in counts],
                  mv_price=[(levels[-2] + levels[-1]) / 2] * len(counts))
    assert_values(ohlcvm, times, mv_price=[(levels[-2] + levels[-1]) / 2] * len(counts))
    assert source.requests and all(r.timeframe == "1d" for r in source.requests)


def test_ohlcvm_plot_seconds(clock, local_source, pools, lti_environment):
    import matplotlib.pyplot as plt

    seconds = [(time, 10, 12, 9, 12, 3) for time in np.arange(
        np.datetime64("2022-07-01", "ms"), np.datetime64("2022-07-03", "ms"), np.timedelta64(1, "s"))]
    hours = [(time, 10, 12, 9, 12, 10800) for time in np.arange(
        np.datetime64("2022-07-01", "ms"), np.datetime64("2022-07-03", "ms"), np.timedelta64(1, "h"))]
    source = local_source([{("ethusdt", "1s"): seconds, ("ethusdt", "1h"): hours}])
    pool = pools("2022-07-01", "2022-07-02")
    actual = pool.OHLCVM("ethusdt", "1h", timeframe_low="1s")
    assert_rows(actual, hours)
    try:
        figure = actual.plot()
        output = lti_environment.work / "ohlcvm-seconds.png"
        figure.savefig(output)
        assert output.is_file() and output.stat().st_size > 0
    finally:
        plt.close("all")
    assert {r.timeframe for r in source.requests} == {"1s", "1h"}
