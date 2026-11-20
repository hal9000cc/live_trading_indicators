from contextlib import ExitStack

import live_trading_indicators as lti
import numpy as np
import pytest

from support.clock import Clock
from support.source import LocalSource

from .fixtures_data import SYMBOL, hour_frame, minute_rows, hourly_rows


@pytest.fixture
def online_pool(monkeypatch, lti_environment):
    """Only adapter input and wall clock are fixtures. LTI owns SQLite and calculations."""
    with ExitStack() as stack:
        count = 0

        def create(series, start, *, end=None, now=None, **options):
            nonlocal count
            count += 1
            if now is not None:
                Clock(now).install(monkeypatch)
            source = LocalSource([{(SYMBOL, tf): rows for tf, rows in series.items()}],
                                 history_start=start)
            database = lti_environment.work / f"drawing-{count}.sqlite"
            pool = lti.Indicators(
                source.install(monkeypatch), str(start), end,
                quotation_database=str(database), print_log=False, **options,
            )
            stack.callback(pool.source_data.sql_bars_cache.sl3base.close)
            return pool, source

        yield create


@pytest.fixture
def regular_pool():
    # ADL on the base changes NumPy's error policy, so isolate it from later tests.
    errors = np.geterr()
    try:
        yield lti.Indicators(hour_frame(), print_log=False)
    finally:
        np.seterr(**errors)


@pytest.fixture
def minute_pool(online_pool):
    minutes = minute_rows()
    pool, source = online_pool({"1m": minutes, "1h": hourly_rows(minutes)},
                               "2024-01-01", end="2024-01-10")
    return pool, source, minutes
