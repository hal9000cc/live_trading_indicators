"""Raw, explicit source states; aggregation and caching belong to LTI."""

from dataclasses import dataclass
import sys
from types import ModuleType

import numpy as np

from live_trading_indicators.datasources.online_source import OnlineSource


FIELDS = ("time", "open", "high", "low", "close", "volume")
SOURCE_ID = "scenario_local"


def columns(rows):
    rows = list(rows)
    return tuple(np.array([row[i] for row in rows], dtype="datetime64[ms]" if i == 0 else "float64")
                 for i in range(6))


@dataclass(frozen=True)
class Request:
    state: int
    symbol: str
    timeframe: str
    start: np.datetime64
    end: np.datetime64
    response_rows: int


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
        response = None
        try:
            # Missing keys fail: a scenario must declare even an empty response explicitly.
            data = self.states[self.state][symbol, str(timeframe)]
            mask = (data[0] >= time_start) & (data[0] <= time_end)
            if mask.any():
                response = tuple(field[mask].copy() for field in data)
            return response
        finally:
            self.requests.append(Request(self.state, symbol, str(timeframe), time_start, time_end,
                                         0 if response is None else len(response[0])))

    def install(self, monkeypatch):
        module = ModuleType(f"live_trading_indicators.datasources.{SOURCE_ID}")
        module.get_source = lambda config, datasource_id, exchange_params: self
        monkeypatch.setitem(sys.modules, module.__name__, module)
        return SOURCE_ID
