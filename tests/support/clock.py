"""Scenario time at LTI's existing clock lookup boundaries."""

import datetime as dt
import importlib
from types import SimpleNamespace

import numpy as np


class Clock:
    def __init__(self, instant):
        self.set(instant)

    def now(self):
        return self.instant

    def set(self, instant):
        self.instant = np.datetime64(instant, "ms")

    def advance(self, delta):
        self.instant += delta

    def install(self, monkeypatch):
        clock = self

        class ScenarioDatetime(dt.datetime):
            @classmethod
            def utcnow(cls):
                return clock.now().item()

            @classmethod
            def now(cls, tz=None):
                instant = clock.now().item().replace(tzinfo=dt.timezone.utc)
                return instant.replace(tzinfo=None) if tz is None else instant.astimezone(tz)

        for name in ("live_trading_indicators.indicators_set", "live_trading_indicators.datasources"):
            module = importlib.import_module(name)
            # Replace each module's alias, never the process-wide datetime module.
            monkeypatch.setattr(module, "dt", SimpleNamespace(datetime=ScenarioDatetime))
