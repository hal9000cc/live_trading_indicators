"""Online fixtures adapted from TASK-005 423440efec5c1f76edfc134cf280feae079bc675."""

from contextlib import ExitStack

import pytest

import live_trading_indicators as lti

from .helpers import SOURCE_ID, Clock, LocalSource


@pytest.fixture
def clock(monkeypatch):
    fixed = Clock("2024-01-10T12:30:20")
    fixed.install(monkeypatch)
    return fixed


@pytest.fixture
def local_source(monkeypatch):
    def install(states, **kwargs):
        source = LocalSource(states, **kwargs)
        source.install(monkeypatch)
        return source

    return install


@pytest.fixture
def pools(clear_data):
    with ExitStack() as cleanup:
        def create(*args, **kwargs):
            pool = lti.Indicators(SOURCE_ID, *args, **{**clear_data, "print_log": False, **kwargs})
            cleanup.callback(pool.source_data.sql_bars_cache.sl3base.close)
            return pool

        yield create
