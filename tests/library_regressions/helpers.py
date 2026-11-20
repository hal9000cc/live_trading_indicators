"""Raw native bars and fixed UTC clocks for the LTI online-source seam.

LocalSource and Clock are adapted from TASK-005 at
423440efec5c1f76edfc134cf280feae079bc675, tests/support/{source,clock}.py.
"""

import datetime as dt
import importlib
import sys
from dataclasses import dataclass
from types import ModuleType, SimpleNamespace

import numpy as np

from live_trading_indicators.datasources.online_source import OnlineSource


FIELDS = ("time", "open", "high", "low", "close", "volume")
SOURCE_ID = "library_regressions_local"


def columns(rows):
    rows = tuple(rows)
    return tuple(
        np.array([row[i] for row in rows], dtype=dtype)
        for i, dtype in enumerate(("datetime64[ms]",) + ("float64",) * 5)
    )


@dataclass(frozen=True)
class Request:
    state: int
    symbol: str
    timeframe: str
    start: np.datetime64
    end: np.datetime64


class LocalSource(OnlineSource):
    def __init__(self, states, history_start="2020-01-01"):
        self.states = [{key: columns(rows) for key, rows in state.items()} for state in states]
        self.history_start = np.datetime64(history_start, "ms")
        self.requests = []
        self.state = 0

    @staticmethod
    def datasource_name():
        return SOURCE_ID

    @staticmethod
    def get_store_names(symbol):
        return "", symbol

    def select(self, state):
        assert 0 <= state < len(self.states)
        self.state = state

    def bars_online_request(self, symbol, timeframe, time_start, time_end):
        timeframe = str(timeframe)
        self.requests.append(Request(self.state, symbol, timeframe, time_start, time_end))
        # An undeclared timeframe is a fixture error, rather than an empty data response.
        data = self.states[self.state][symbol, timeframe]
        mask = (data[0] >= time_start) & (data[0] <= time_end)
        return tuple(field[mask] for field in data) if mask.any() else None

    def install(self, monkeypatch):
        module = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
        module.get_source = lambda config, datasource_id, exchange_params: self
        monkeypatch.setitem(sys.modules, module.__name__, module)
        return SOURCE_ID


class Clock:
    def __init__(self, instant):
        self.set(instant)

    def now(self):
        return self.instant

    def set(self, instant):
        self.instant = np.datetime64(instant, "ms")

    def install(self, monkeypatch):
        clock = self

        class RegressionDatetime(dt.datetime):
            @classmethod
            def utcnow(cls):
                return clock.now().item()

            @classmethod
            def now(cls, tz=None):
                instant = clock.now().item().replace(tzinfo=dt.timezone.utc)
                return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)

        for name in ("live_trading_indicators.indicators_set", "live_trading_indicators.datasources"):
            module = importlib.import_module(name)
            monkeypatch.setattr(module, "dt", SimpleNamespace(datetime=RegressionDatetime))


def result_rows(result):
    return list(zip(*(getattr(result, field) for field in FIELDS)))
