"""Check SQLite ownership at the real pytest environment's deletion boundary."""

from contextlib import ExitStack, closing, contextmanager
import gc
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory
import weakref

import numpy as np
import pytest

import live_trading_indicators as lti
from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache
from support.clock import Clock
from support.source import LocalSource, SOURCE_ID


FIRST_DAY = "2025-01-01"
LAST_DAY = "2025-01-02"
ROWS = [
    (FIRST_DAY, 10, 15, 8, 12, 2),
    (LAST_DAY, 12, 18, 11, 17, 5),
]


@pytest.fixture
def environment(pytestconfig, lti_environment):
    return next(
        plugin._environment
        for plugin in pytestconfig.pluginmanager.get_plugins()
        if getattr(getattr(plugin, "_environment", None), "paths", None) is lti_environment
    )


@pytest.fixture
def source(monkeypatch):
    Clock("2025-01-10T12:00:00").install(monkeypatch)
    changed = [(day, 90, 110, 80, 95, 10) for day, *_ in ROWS]
    source = LocalSource([{("test", "1d"): rows} for rows in (ROWS, changed)])
    source.install(monkeypatch)
    return source


@contextmanager
def suspended_gc():
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


def pool_for(database=None):
    config = {} if database is None else {"quotation_database": str(database)}
    return lti.Indicators(SOURCE_ID, FIRST_DAY, LAST_DAY, print_log=False, **config)


def connection_of(pool):
    return pool.source_data.sql_bars_cache.sl3base


def database_of(connection):
    return Path(connection.execute("PRAGMA database_list").fetchone()[2]).resolve()


def assert_closed(connection):
    try:
        observed = connection.execute("SELECT 1").fetchone()
    except sqlite3.ProgrammingError as error:
        assert "closed database" in str(error)
    else:
        pytest.fail(f"retained SQLite handle is still open: SELECT 1 returned {observed!r}")


def assert_bars(bars):
    for index, field in enumerate(("time", "open", "high", "low", "close", "volume")):
        expected = np.array([row[index] for row in ROWS],
                            dtype="datetime64[ms]" if index == 0 else "float64")
        np.testing.assert_array_equal(getattr(bars, field), expected)


def test_retained_proxy_closes_before_directory_cleanup(environment, source, monkeypatch):
    cleanup = TemporaryDirectory.cleanup
    observed = []

    def observe_cleanup(directory):
        if Path(directory.name) == paths.root:
            assert database.is_file()
            assert not gc.isenabled()
            try:
                assert_closed(connection)
            finally:
                cleanup(directory)
            observed.append(database)
        else:
            cleanup(directory)

    # Keep both the public proxy and its real handle live through the check.
    with monkeypatch.context() as patch, ExitStack() as fallback, suspended_gc():
        with environment.test_scope() as paths:
            pool = pool_for()
            connection = connection_of(pool)
            fallback.callback(connection.close)
            database = database_of(connection)
            proxy = pool.OHLCV
            assert_bars(proxy("test", "1d"))
            assert connection.execute("SELECT 1").fetchone() == (1,)
            patch.setattr(TemporaryDirectory, "cleanup", observe_cleanup)
        assert observed == [database]
        assert not paths.root.exists()
        assert_closed(connection)
        assert proxy is pool.OHLCV


def test_cold_warm_restart_and_manual_close_share_database(environment, source):
    with ExitStack() as fallback:
        with environment.test_scope() as paths:
            first = pool_for()
            initial = connection_of(first)
            fallback.callback(initial.close)
            assert_bars(first.OHLCV("test", "1d"))
            (cold_request,) = source.requests
            assert cold_request.response_rows == len(ROWS)

            source.select(1)
            assert_bars(first.OHLCV("test", "1d"))
            second = pool_for()
            active = connection_of(second)
            fallback.callback(active.close)
            assert active is not initial
            assert database_of(initial) == database_of(active)
            assert_bars(second.OHLCV("test", "1d"))
            assert source.requests == [cold_request]

            initial.close()
            initial.close()
            assert_closed(initial)
            assert active.execute("SELECT count(*) FROM quotes").fetchone() == (len(ROWS),)
            assert_bars(second.OHLCV("test", "1d"))
            assert source.requests == [cold_request]

            restarted = pool_for()
            readback = connection_of(restarted)
            fallback.callback(readback.close)
            assert len({initial, active, readback}) == 3
            assert database_of(readback) == database_of(active)
            assert_bars(restarted.OHLCV("test", "1d"))
            assert source.requests == [cold_request]

        assert_closed(active)
        assert_closed(readback)
        assert not paths.root.exists()


def test_nested_scope_leaves_external_owners_alive(environment, source, tmp_path):
    user_database = tmp_path / "user.db"
    with ExitStack() as fallback:
        with environment.test_scope() as outer:
            parent = connection_of(pool_for())
            fallback.callback(parent.close)
            parent_database = database_of(parent)

            with closing(sqlite3.connect(parent_database)) as external:
                with environment.test_scope() as inner:
                    child = connection_of(pool_for())
                    fallback.callback(child.close)
                    assert database_of(child).is_relative_to(inner.root)
                    user_pool = pool_for(user_database)
                    user_connection = connection_of(user_pool)
                    fallback.callback(user_connection.close)
                    assert database_of(user_connection) == user_database.resolve()

                assert_closed(child)
                assert not inner.root.exists()
                for connection in (parent, external, user_connection):
                    assert connection.execute("SELECT 1").fetchone() == (1,)
            assert_closed(external)

        assert_closed(parent)
        assert not outer.root.exists()
        assert user_database.is_file()
        assert user_connection.execute("SELECT 1").fetchone() == (1,)
    assert_closed(user_connection)


def test_registration_does_not_keep_pool_alive(environment, source):
    with ExitStack() as fallback, suspended_gc():
        with environment.test_scope():
            pool = pool_for()
            connection = connection_of(pool)
            fallback.callback(connection.close)
            reference = weakref.ref(pool)
            del pool
            assert reference() is None
            assert connection.execute("SELECT 1").fetchone() == (1,)
        assert_closed(connection)


def test_failed_connect_preserves_exception_and_other_connection(environment, source):
    with ExitStack() as fallback:
        with environment.test_scope() as paths:
            active = connection_of(pool_for())
            fallback.callback(active.close)
            blocked = paths.work / "directory.db"
            blocked.mkdir()
            with pytest.raises(sqlite3.OperationalError, match="unable to open database file"):
                pool_for(blocked)
            assert active.execute("SELECT 1").fetchone() == (1,)
        assert_closed(active)
        assert not paths.root.exists()


def test_schema_setup_failure_closes_partially_initialized_connection(environment, source, monkeypatch):
    failure = RuntimeError("schema setup failed after connect")
    opened = []

    def fail_schema_setup(connection):
        assert connection.execute("SELECT 1").fetchone() == (1,)
        opened.append(connection)
        raise failure

    with ExitStack() as fallback:
        with environment.test_scope() as paths:
            with monkeypatch.context() as patch:
                patch.setattr("live_trading_indicators.datasources.sqlite_cache.prepare_database", fail_schema_setup)
                with pytest.raises(RuntimeError, match="schema setup failed") as caught:
                    pool_for()
            assert caught.value is failure
            (connection,) = opened
            fallback.callback(connection.close)
            assert_closed(connection)
        assert not paths.root.exists()


def test_scope_body_exception_keeps_identity_and_closes_connection(environment, source):
    failure = ValueError("scope body failed")
    with ExitStack() as fallback:
        with pytest.raises(ValueError, match="scope body failed") as caught:
            with environment.test_scope() as paths:
                connection = connection_of(pool_for())
                fallback.callback(connection.close)
                assert connection.execute("SELECT 1").fetchone() == (1,)
                raise failure
        assert caught.value is failure
        assert_closed(connection)
        assert not paths.root.exists()


def test_directory_cleanup_error_is_visible_after_connection_close(environment, source, monkeypatch):
    failure = PermissionError("test directory cleanup failed")
    remove = TemporaryDirectory._rmtree
    attempts = []

    def fail_removal(cls, name, *args, **kwargs):
        if Path(name) == paths.root:
            assert database.is_file()
            attempts.append(name)
            assert_closed(connection)
            raise failure
        return remove(name, *args, **kwargs)

    previous_paths, previous_cwd = environment.paths, Path.cwd()
    with ExitStack() as fallback:
        with pytest.raises(PermissionError, match="test directory cleanup failed") as caught:
            with environment.test_scope() as paths:
                fallback.callback(shutil.rmtree, paths.root)
                connection = connection_of(pool_for())
                fallback.callback(connection.close)
                database = database_of(connection)
                monkeypatch.setattr(TemporaryDirectory, "_rmtree", classmethod(fail_removal))
        assert caught.value is failure
        assert len(attempts) == 1
        assert environment.paths is previous_paths
        assert Path.cwd() == previous_cwd
    assert not paths.root.exists()
