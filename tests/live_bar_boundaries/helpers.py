"""Local online source and UTC clock adapted from TASK-014
9facb4213ddc4a612757af4e772013d077faaba0, tests/library_regressions/helpers.py.
That helper cites TASK-005 423440efec5c1f76edfc134cf280feae079bc675.
"""

import datetime as dt
import importlib
import sys
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace

import numpy as np

from live_trading_indicators.datasources.online_source import OnlineSource


FIELDS = ("time", "open", "high", "low", "close", "volume")
SOURCE_ID = "live_bar_boundaries_local"
HOUR = np.timedelta64(1, "h")
DAY = np.timedelta64(1, "D")


def utc(value):
    return np.datetime64(value, "ms")


def columns(rows):
    return tuple(
        np.array([row[i] for row in rows], dtype=dtype)
        for i, dtype in enumerate(("datetime64[ms]",) + ("float64",) * 5)
    )


def price_row(label, price, volume):
    return label, price, price + 4, price - 2, price + 3, volume


@dataclass(frozen=True)
class Request:
    symbol: str
    timeframe: str
    start: np.datetime64
    end: np.datetime64
    rows: tuple


class LocalSource(OnlineSource):
    def __init__(self, bars):
        self.bars = {key: columns(rows) for key, rows in bars.items()}
        self.history_start = min(values[0][0].astype("datetime64[D]") for values in self.bars.values())
        self.requests = []

    @staticmethod
    def datasource_name():
        return SOURCE_ID

    @staticmethod
    def get_store_names(symbol):
        return "", symbol

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        timeframe = str(timeframe)
        data = self.bars[symbol, timeframe]
        mask = (data[0] >= time_start) & (data[0] <= time_end)
        sliced = tuple(field[mask] for field in data)
        self.requests.append(Request(symbol, timeframe, time_start, time_end, tuple(zip(*sliced))))
        return sliced if mask.any() else None

    def install(self, monkeypatch):
        module = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
        module.get_source = lambda config, datasource_id, exchange_params: self
        monkeypatch.setitem(sys.modules, module.__name__, module)


class Clock:
    def __init__(self, instant):
        self.set(instant)

    def set(self, instant):
        self.instant = utc(instant)

    def install(self, monkeypatch):
        clock = self

        class FrozenDatetime(dt.datetime):
            @classmethod
            def utcnow(cls):
                return clock.instant.item()

            @classmethod
            def now(cls, tz=None):
                instant = cls.utcnow()
                if tz is None:
                    return instant
                return instant.replace(tzinfo=dt.timezone.utc).astimezone(tz)

        for suffix in ("indicators_set", "datasources"):
            module = importlib.import_module(f"live_trading_indicators.{suffix}")
            monkeypatch.setattr(module, "dt", SimpleNamespace(datetime=FrozenDatetime))


def result_rows(result):
    data = [getattr(result, field) for field in FIELDS]
    assert len({len(field) for field in data}) == 1
    return list(zip(*data))


def assert_supplied_rows(rows, expected):
    expected_times = {row[0] for row in expected}
    matching = [row for row in rows if row[0] in expected_times]
    assert matching == expected, "each supplied OHLCV row must occur exactly once"


def assert_upper_label(rows, upper):
    labels = np.array([row[0] for row in rows], dtype="datetime64[ms]")
    assert not np.isnat(labels).any()
    future = labels[labels > upper]
    assert not future.size, f"{future.size} labels after {upper}: {', '.join(map(str, future))}"
