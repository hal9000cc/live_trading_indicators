"""Online fixtures adapted from TASK-014 9facb4213ddc4a612757af4e772013d077faaba0."""

from contextlib import ExitStack
from dataclasses import asdict
import json
from pathlib import Path

import pytest

import live_trading_indicators as lti

from .helpers import SOURCE_ID, Clock, LocalSource


@pytest.fixture
def evidence(request):
    def save(name, value):
        request.node.user_properties.append((name, json.dumps(value, default=str)))

    return save


@pytest.fixture
def clock(monkeypatch):
    fixed = Clock("2024-01-10T12:30:20")
    fixed.install(monkeypatch)
    return fixed


@pytest.fixture
def local_source(monkeypatch, evidence, clock):
    sources = []

    def install(bars):
        source = LocalSource(bars)
        source.install(monkeypatch)
        sources.append(source)
        return source

    yield install

    evidence("utc_now", clock.instant)
    evidence("source_requests", [[asdict(call) for call in source.requests] for source in sources])


@pytest.fixture
def pools(clear_data, lti_environment, evidence, pytestconfig):
    imported = Path(lti.__file__).resolve()
    assert imported == pytestconfig.rootpath / "src/live_trading_indicators/__init__.py"
    database = Path(clear_data["quotation_database"])
    assert database.is_relative_to(lti_environment.root)
    evidence("lti_module", imported)
    evidence("temporary_root", lti_environment.root)
    evidence("sqlite_file", database)

    with ExitStack() as cleanup:
        def create(*args, **kwargs):
            pool = lti.Indicators(SOURCE_ID, *args, **{**clear_data, "print_log": False, **kwargs})
            cleanup.callback(pool.source_data.sql_bars_cache.sl3base.close)
            return pool

        yield create
