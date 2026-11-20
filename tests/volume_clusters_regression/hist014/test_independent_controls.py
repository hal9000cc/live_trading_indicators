import datetime as dt
import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
import numpy as np
import pytest
from live_trading_indicators import Indicators

FIELDS = ("time", "open", "high", "low", "close", "volume")


SOURCE = "task014_independent"


SYMBOL = "control"


HOUR = np.timedelta64(1, "h")


class RawSource:
    # Clock aliases, module registration, request slicing and SQLite teardown
    # adapted from 423440efec5c1f76edfc134cf280feae079bc675:
    # tests/support/{clock,source}.py and tests/scenarios/conftest.py.
    # Each scenario supplies raw columns and owns its isolated database.
    def __init__(self, bars):
        self.bars = bars
        self.history_start = min(values[0][0] for values in bars.values())
        self.requests = []

    @staticmethod
    def datasource_name():
        return SOURCE

    @staticmethod
    def get_store_names(symbol):
        return "", symbol

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        assert symbol == SYMBOL
        values = self.bars[str(timeframe)]
        mask = (values[0] >= time_start) & (values[0] <= time_end)
        result = tuple(field[mask] for field in values)
        self.requests.append((str(timeframe), tuple(result[0])))
        return result if mask.any() else None


@pytest.fixture
def live_pool(monkeypatch, lti_environment):
    opened = []

    def open_pool(now, begin, bars, *, incomplete=True):
        class FrozenUtc(dt.datetime):
            @classmethod
            def utcnow(cls):
                return now.item()

            @classmethod
            def now(cls, tz=None):
                instant = now.item()
                if tz is None:
                    return instant
                return instant.replace(tzinfo=dt.timezone.utc).astimezone(tz)

        for suffix in ("indicators_set", "datasources"):
            module = importlib.import_module(f"live_trading_indicators.{suffix}")
            monkeypatch.setattr(module, "dt", SimpleNamespace(datetime=FrozenUtc))
        source = RawSource(bars)
        module = ModuleType(f"live_trading_indicators.datasources.{SOURCE}")
        module.get_source = lambda config, datasource_id, exchange_params: source
        monkeypatch.setitem(sys.modules, module.__name__, module)

        db = lti_environment.work / f"quotes-{len(opened)}.db"
        pool = Indicators(SOURCE, str(begin), with_incomplete_bar=incomplete,
                          quotation_database=str(db), restore_empty_bars=True, print_log=False)
        opened.append(pool)
        assert Path(pool.config["cache_folder"]).is_relative_to(lti_environment.lti_home)
        assert db.is_file()
        return pool, source

    yield open_pool

    for pool in opened:
        pool.source_data.sql_bars_cache.sl3base.close()


def rows_of(data):
    return tuple(zip(*(getattr(data, name) for name in FIELDS)))


def columns(rows):
    return (np.array([row[0] for row in rows], dtype="datetime64[ms]"),
            *(np.array([row[i] for row in rows], dtype=float) for i in range(1, 6)))


CLUSTER_START = np.datetime64("2024-02-08", "ms")


CLUSTER_NOW = np.datetime64("2024-02-08T01:05", "ms")


CLUSTER_PRICE = 30.0


def cluster_input():
    # Four bins of width 4 span [20,36]. H=L=C in every minute, so each
    # minute puts all of its volume in one bin. Bin totals: 60, 0, 240, 63.
    prices = [20] + [22] * 19 + [29] * 20 + [34] * 19 + [36]
    volumes = [3] * 20 + [12] * 20 + [3] * 19 + [6]
    minutes = [
        (CLUSTER_START + i * np.timedelta64(1, "m"), price, price, price, price, volume)
        for i, (price, volume) in enumerate(zip(prices, volumes))
    ]
    return {"1h": columns([(CLUSTER_START, 20, 36, 20, 36, 363)]), "1m": columns(minutes)}


def assert_source_window(actual, expected):
    # Compare every source row within the supplied closed interval. A live
    # request may also restore minutes after that interval.
    window = tuple(row for row in actual if expected[0][0] <= row[0] <= expected[-1][0])
    assert window == expected, "raw public source window"


def test_short_cluster_source(live_pool, record_property):
    bars = cluster_input()
    pool, _ = live_pool(CLUSTER_NOW, CLUSTER_START, bars)
    for timeframe, expected in bars.items():
        actual = rows_of(pool.OHLCV(SYMBOL, timeframe))
        record_property(f"actual_count_{timeframe}", str(len(actual)))
        supplied = tuple(zip(*expected))
        assert_source_window(actual, supplied)
        for label in (supplied[0][0], supplied[-1][0]):
            with pytest.raises(AssertionError, match="raw public source window"):
                assert_source_window(tuple(row for row in actual if row[0] != label), supplied)
        damaged = tuple(row[:-1] + (row[-1] + 1,) if row[0] == supplied[0][0] else row
                        for row in actual)
        with pytest.raises(AssertionError, match="raw public source window"):
            assert_source_window(damaged, supplied)
    # Count by known price groups instead of reimplementing a histogram.
    _, _, _, _, close, volume = bars["1m"]
    totals = [sum(volume[close < 24]), 0, sum(volume[close == 29]), sum(volume[close >= 32])]
    assert totals == [60, 0, 240, 63]
    assert (28 + 32) / 2 == CLUSTER_PRICE


def assert_cluster_axis(time):
    np.testing.assert_array_equal(time, [CLUSTER_START], err_msg="cluster time axis")


def assert_cluster_shape(price):
    assert price.shape == (1,), f"cluster mv_price shape: {price.shape}"


def assert_cluster_midpoint(price):
    np.testing.assert_allclose(price, [CLUSTER_PRICE], rtol=0, atol=1e-12,
                               err_msg="cluster midpoint")


@pytest.mark.parametrize("property_name", ["axis", "shape", "midpoint"])
def test_short_clusters(live_pool, property_name, record_property):
    pool, _ = live_pool(CLUSTER_NOW, CLUSTER_START, cluster_input())
    out = pool.VolumeClusters(SYMBOL, "1h", timeframe_low="1m", bars_on_bins=15)
    record_property("actual_time", str(out.time.tolist()))
    record_property("actual_price", str(out.mv_price.tolist()))
    record_property("actual_shape", str(out.mv_price.shape))
    time, price = out.time.copy(), out.mv_price.copy()
    if property_name == "axis":
        assert_cluster_axis(time)
        with pytest.raises(AssertionError, match="cluster time axis"):
            assert_cluster_axis(time + HOUR)
    elif property_name == "shape":
        assert_cluster_shape(price)
        with pytest.raises(AssertionError, match="cluster mv_price shape"):
            assert_cluster_shape(price.reshape(1, 1))
    else:
        assert_cluster_midpoint(price)
        with pytest.raises(AssertionError, match="cluster midpoint"):
            assert_cluster_midpoint(price + 0.25)
    np.testing.assert_array_equal(out.time, time)
    np.testing.assert_array_equal(out.mv_price, price)
    record_property("rejected_copy", property_name)
