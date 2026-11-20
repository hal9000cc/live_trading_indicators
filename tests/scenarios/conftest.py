import pytest

from support.clock import Clock
from support.source import LocalSource


@pytest.fixture
def clock(monkeypatch):
    clock = Clock("2025-01-10T12:00:00")
    clock.install(monkeypatch)
    return clock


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
        pool = lti.Indicators(SOURCE_ID, *args, **{**clear_data, "print_log": False, **kwargs})
        opened.append(pool)
        return pool

    yield create

    for pool in opened:
        pool.source_data.sql_bars_cache.sl3base.close()
