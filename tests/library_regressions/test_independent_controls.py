"""Independent local-source edge cases through the public live API."""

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
DAY = np.timedelta64(1, "D")
JAN_09 = np.datetime64("2024-01-09T00:00", "ms")
JAN_10 = JAN_09 + DAY
HOUR_NOW = np.datetime64("2024-01-10T12:30:20", "ms")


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


def hour_input(midnight):
    rows = []
    for i in range(36):
        if i == 24 and not midnight:
            continue
        price = 200 + 3 * i
        rows.append((JAN_09 + i * HOUR, price, price + 2, price - 1, price + 1, 50 + i))
    return columns(rows)


@pytest.fixture
def observed_hour(live_pool, midnight):
    bars = hour_input(midnight)
    pool, source = live_pool(HOUR_NOW, JAN_09, {"1h": bars})
    out = pool.OHLCV(SYMBOL, "1h", str(JAN_10))
    sent = {label for _, response in source.requests for label in response}
    assert set(bars[0]) <= sent
    return out, bars


def assert_closed_rows(rows, provided):
    for label, *expected in provided:
        matching = [row[1:] for row in rows if row[0] == label]
        assert matching == [tuple(expected)], (
            f"closed row {label}: expected {tuple(expected)}, actual {matching}"
        )


def assert_hour_not_future(rows):
    future = [row[0] for row in rows if row[0] > HOUR_NOW]
    assert not future, f"future hourly labels after {HOUR_NOW}: {future}"


@pytest.mark.parametrize("midnight", [True, False], ids=["real-00", "missing-00"])
def test_hour_closed_rows(observed_hour, record_property):
    out, bars = observed_hour
    rows = rows_of(out)
    expected_today = tuple(row for row in zip(*bars) if row[0] >= JAN_10)
    record_property("lti_module", importlib.import_module(Indicators.__module__).__file__)
    record_property("expected_closed_rows", str(expected_today))
    record_property("actual_closed_rows", str(tuple(row for row in rows if row[0] in bars[0])))
    assert_closed_rows(rows, expected_today)

    # Materialize immutable scalar rows from the real output before altering
    # a copy. Check the same representative hour for loss and corruption.
    label = JAN_10 + 5 * HOUR
    at = next(i for i, row in enumerate(rows) if row[0] == label)
    with pytest.raises(AssertionError, match="closed row 2024-01-10T05"):
        assert_closed_rows(rows[:at] + rows[at + 1:], expected_today)
    row = rows[at]
    with pytest.raises(AssertionError, match="closed row 2024-01-10T05"):
        assert_closed_rows(rows[:at] + (row[:-1] + (row[-1] + 1,),) + rows[at + 1:], expected_today)
    assert_closed_rows(rows_of(out), expected_today)
    record_property("rejected_copies", "dropped 05:00; volume +1 at 05:00")


@pytest.mark.parametrize("midnight", [True, False], ids=["real-00", "missing-00"])
def test_hour_not_future(observed_hour, record_property):
    out, _ = observed_hour
    record_property("actual_axis", str(out.time.tolist()))
    assert_hour_not_future(rows_of(out))


@pytest.mark.parametrize("midnight", [True, False], ids=["real-00", "missing-00"])
def test_hour_future_detector(observed_hour, record_property):
    out, _ = observed_hour
    # Exercise the comparator on the real closed subset even when the full
    # output fails test_hour_not_future. This does not validate the full axis.
    observed = rows_of(out)
    closed = tuple(row for row in observed if JAN_10 <= row[0] <= JAN_10 + 11 * HOUR)
    assert len(closed) >= 11
    assert_hour_not_future(closed)
    injected = (JAN_10 + 13 * HOUR, *closed[-1][1:])
    with pytest.raises(AssertionError, match="future hourly labels.*T13:00"):
        assert_hour_not_future(closed + (injected,))
    np.testing.assert_array_equal(out.time, [row[0] for row in observed])
    record_property("rejected_copy", "added 13:00 to the observed closed subset")


OCT_01 = np.datetime64("2024-10-01", "ms")
NOV_01 = np.datetime64("2024-11-01", "ms")
MONTH_NOW = np.datetime64("2024-11-15T12:30:20", "ms")
OCTOBER = (OCT_01, 100, 165, 97, 162, 775)
NOVEMBER = (NOV_01, 240, 246, 199, 200, 462)


def month_input():
    october = [
        (OCT_01 + i * DAY, 100 + 2 * i, 105 + 2 * i, 97 + 2 * i, 102 + 2 * i, 10 + i)
        for i in range(31)
    ]
    november = [
        (NOV_01 + i * DAY, 240 - 3 * i, 246 - 3 * i, 238 - 3 * i, 239 - 3 * i, 20 + 2 * i)
        for i in range(14)
    ]
    return columns(october + november)


def observed_month(live_pool, incomplete):
    days = month_input()
    assert np.all(days[0] + DAY <= MONTH_NOW)
    pool, source = live_pool(MONTH_NOW, OCT_01, {"1d": days}, incomplete=incomplete)
    out = pool.OHLCV(SYMBOL, "1M")
    # Complete-only output needs October's inputs; fetching the excluded
    # November days is optional. The incomplete output needs both months.
    required = days[0] if incomplete else days[0][days[0] < NOV_01]
    assert set(required) <= {label for _, response in source.requests for label in response}
    return out


def assert_month_axis(time, incomplete):
    expected = [OCT_01, NOV_01] if incomplete else [OCT_01]
    np.testing.assert_array_equal(time, expected, err_msg=f"month axis incomplete={incomplete}")


@pytest.mark.parametrize("incomplete", [False, True])
def test_month_axis(live_pool, incomplete, record_property):
    out = observed_month(live_pool, incomplete)
    record_property("actual_rows", str(rows_of(out)))
    assert_month_axis(out.time, incomplete)
    original = out.time.copy()
    # Drop the actual November or append its label to the complete-only copy.
    changed = original[:1] if incomplete else np.append(original, NOV_01)
    with pytest.raises(AssertionError, match=f"month axis incomplete={incomplete}"):
        assert_month_axis(changed, incomplete)
    np.testing.assert_array_equal(out.time, original)
    record_property("rejected_copy", "dropped November" if incomplete else "added November")


def test_month_november_values(live_pool, record_property):
    out = observed_month(live_pool, True)
    rows = rows_of(out)
    record_property("actual_rows", str(rows))
    assert_closed_rows(rows, [NOVEMBER])
    changed = tuple(row[:-1] + (row[-1] + 1,) if row[0] == NOV_01 else row for row in rows)
    with pytest.raises(AssertionError, match="closed row 2024-11-01"):
        assert_closed_rows(changed, [NOVEMBER])
    assert_closed_rows(rows_of(out), [NOVEMBER])
    record_property("rejected_copy", "November volume +1")


def assert_october_unchanged(complete, incomplete):
    assert_closed_rows(complete, [OCTOBER])
    assert_closed_rows(incomplete, [OCTOBER])


def test_month_october_unchanged(live_pool, record_property):
    complete = rows_of(observed_month(live_pool, False))
    out = observed_month(live_pool, True)
    incomplete = rows_of(out)
    record_property("actual_complete", str(complete))
    record_property("actual_incomplete", str(incomplete))
    assert_october_unchanged(complete, incomplete)
    changed = tuple(row[:4] + (row[4] - 0.5, row[5]) if row[0] == OCT_01 else row
                    for row in incomplete)
    with pytest.raises(AssertionError, match="closed row 2024-10-01"):
        assert_october_unchanged(complete, changed)
    assert_october_unchanged(complete, rows_of(out))
    record_property("rejected_copy", "October close -0.5 in incomplete mode")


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
