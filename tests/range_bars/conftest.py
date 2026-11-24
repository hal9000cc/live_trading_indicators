"""Fixtures for TASK-053 range bars tests.

Uses the existing base support modules (support.clock, support.source,
support.network, support.environment via the accepted tests/conftest.py bootstrap)
without modifying them. Windows, clock and offline frames follow the conventions of
tests/scenarios; nothing here depends on a range_bars implementation.
"""

import numpy as np
import pandas as pd
import pytest

from support.clock import Clock
from support.source import LocalSource

TIME_STEP = {'1m': np.timedelta64(1, 'm'), '5m': np.timedelta64(5, 'm')}


@pytest.fixture
def clock(monkeypatch):
    scenario_clock = Clock('2025-01-10T12:00:00')
    scenario_clock.install(monkeypatch)
    return scenario_clock


@pytest.fixture
def local_source(monkeypatch):
    def install(states, **kwargs):
        source = LocalSource(states, **kwargs)
        source.install(monkeypatch)
        return source

    return install


@pytest.fixture
def pools(clear_data):
    import live_trading_indicators as lti
    from support.source import SOURCE_ID

    opened = []

    def create(*args, **kwargs):
        pool = lti.Indicators(SOURCE_ID, *args, **{**clear_data, 'print_log': False, **kwargs})
        opened.append(pool)
        return pool

    yield create

    for pool in opened:
        try:
            pool.source_data.sql_bars_cache.sl3base.close()
        except Exception:
            pass


@pytest.fixture
def offline_pools(clear_data):
    import live_trading_indicators as lti

    def create(rows):
        frame = pd.DataFrame({
            'time': np.asarray([row[0] for row in rows], dtype='datetime64[ms]'),
            'open': np.asarray([row[1] for row in rows], dtype='float64'),
            'high': np.asarray([row[2] for row in rows], dtype='float64'),
            'low': np.asarray([row[3] for row in rows], dtype='float64'),
            'close': np.asarray([row[4] for row in rows], dtype='float64'),
            'volume': np.asarray([row[5] for row in rows], dtype='float64'),
        })
        return lti.Indicators(frame, **{**clear_data, 'print_log': False})

    return create


@pytest.fixture
def minute_candles():
    """Regular 1m candles (open_time, o, h, l, c, v) from the given price tuples."""

    def make(first_open, prices, volume=None, timeframe='1m'):
        step = TIME_STEP[timeframe]
        rows = []
        for i, row in enumerate(prices):
            if volume is None:
                rows.append((np.datetime64(first_open, 'ms') + i * step, *row))
            else:
                rows.append((np.datetime64(first_open, 'ms') + i * step, *row[:4], volume))
        return rows

    return make
