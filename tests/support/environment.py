"""Redirect LTI's configuration boundary without changing HOME or Path.home.

The loader runs the real config.py, then replaces only get_home_folder before
the module is handed to any importer. All real config functions (including
aliases imported by indicators_set) resolve that name dynamically.
"""

import atexit
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import PathFinder
import logging
import os
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
from unittest.mock import patch

# Windows counts a delete-pending child directory as an entry of its parent, so a
# just-emptied case folder can fail os.rmdir with WinError 145 right after every
# resource was released (TASK-107 full-run snapshot). Such removals get a bounded
# wait; the first failure keeps its diagnostics. Linux and all other errors fail at once.
WINDOWS_ERROR_DIR_NOT_EMPTY = 145
WINDOWS_REMOVAL_WAIT_SECONDS = 2.0
WINDOWS_REMOVAL_RETRY_SECONDS = 0.1


@dataclass(frozen=True)
class EnvironmentPaths:
    root: Path

    @property
    def lti_home(self):
        return self.root / "lti"

    @property
    def work(self):
        return self.root / "work"

    def prepare(self):
        for directory in (self.work, self.lti_home / "data" / "timeframe_data",
                          self.lti_home / "data" / "sources", self.lti_home / "logs"):
            directory.mkdir(parents=True, exist_ok=True)


class _ConfigLoader(Loader):
    def __init__(self, original, environment):
        self.original = original
        self.environment = environment

    def create_module(self, spec):
        return self.original.create_module(spec)

    def exec_module(self, module):
        self.original.exec_module(module)
        self.environment._original_homes[module] = module.get_home_folder
        module.get_home_folder = lambda: str(self.environment.paths.lti_home)


class _ConfigFinder(MetaPathFinder):
    def __init__(self, environment):
        self.environment = environment

    def find_spec(self, fullname, path=None, target=None):
        if fullname != "live_trading_indicators.config":
            return None
        spec = PathFinder.find_spec(fullname, path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Cannot isolate live_trading_indicators.config")
        spec.loader = _ConfigLoader(spec.loader, self.environment)
        return spec


def _close_logs(root):
    loggers = [logging.getLogger()]
    loggers += [logger for logger in logging.Logger.manager.loggerDict.values()
                if isinstance(logger, logging.Logger)]
    for logger in loggers:
        for handler in logger.handlers[:]:
            filename = getattr(handler, "baseFilename", None)
            if filename and Path(filename).is_relative_to(root):
                logger.removeHandler(handler)
                handler.close()


def _require_absent(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return
    raise OSError(f"Temporary directory still exists after cleanup: {path}")


def _remove_temporary_directory(temporary, *, is_windows=sys.platform == "win32",
                                monotonic=time.monotonic, sleep=time.sleep):
    """Remove a TemporaryDirectory owned by the test and require that it is gone.

    Only an emptied case root on Windows may still report WinError 145 while the
    filesystem finishes deleting a pending child, so only that error is retried on
    that platform, within a total monotonic wait. Success demands an actually absent
    directory; a permanent 145 or any other error keeps failing, preserving the
    diagnostics of the first failure in the raised error.
    """
    try:
        temporary.cleanup()
    except OSError as error:
        if not (is_windows and getattr(error, "winerror", None) == WINDOWS_ERROR_DIR_NOT_EMPTY):
            raise
        first_error = error
    else:
        if is_windows:
            _require_absent(temporary.name)
        return

    deadline = monotonic() + WINDOWS_REMOVAL_WAIT_SECONDS
    last_error = None
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            break
        sleep(min(WINDOWS_REMOVAL_RETRY_SECONDS, remaining))
        try:
            temporary.cleanup()
        except OSError as retry:
            last_error = retry
            if getattr(retry, "winerror", None) != WINDOWS_ERROR_DIR_NOT_EMPTY:
                raise first_error from retry
            continue
        try:
            _require_absent(temporary.name)
        except OSError as verification_error:
            raise first_error from verification_error
        return

    if last_error is None or last_error is first_error:
        raise first_error
    raise first_error from last_error


class TestEnvironment:
    __test__ = False

    def __init__(self):
        if any(name == "live_trading_indicators" or name.startswith("live_trading_indicators.")
               for name in sys.modules):
            raise RuntimeError("LTI was imported before the isolated test bootstrap")
        self._temporary = TemporaryDirectory(prefix="lti-pytest-")
        self.root = Path(self._temporary.name)
        self.paths = EnvironmentPaths(self.root / "collection")
        self.paths.prepare()
        self._original_homes = {}
        self._finder = _ConfigFinder(self)
        sys.meta_path.insert(0, self._finder)
        # These libraries read their cache/backend settings at their first import.
        self._variables = {
            "MPLBACKEND": "Agg",
            "MPLCONFIGDIR": str(self.root / "matplotlib"),
            "NUMBA_CACHE_DIR": str(self.root / "numba"),
            "XDG_CACHE_HOME": str(self.root / "cache"),
        }
        self._previous = {key: os.environ.get(key) for key in self._variables}
        os.environ.update(self._variables)
        self._closed = False
        atexit.register(self.close)

    @contextmanager
    def _track_sqlite_connections(self, paths):
        from live_trading_indicators.datasources.sqlite_cache import Sqlite3Cache

        root = paths.root.resolve()
        original_init = Sqlite3Cache.__init__
        with ExitStack() as connections:
            def open_cache(cache, config):
                original_init(cache, config)
                if self.paths is not paths:
                    return

                connection = cache.sl3base
                try:
                    _, _, filename = connection.execute("PRAGMA database_list").fetchall()[0]
                    if filename and Path(filename).resolve().is_relative_to(root):
                        # Keep only the connection, even if the cache or pool has already gone away.
                        connections.callback(connection.close)
                except BaseException:
                    connection.close()
                    raise

            with patch.object(Sqlite3Cache, "__init__", open_cache):
                yield

    @contextmanager
    def test_scope(self):
        previous_paths, previous_cwd = self.paths, Path.cwd()
        temporary = TemporaryDirectory(prefix="case-", dir=self.root)
        try:
            paths = EnvironmentPaths(Path(temporary.name))
            self.paths = paths
            with ExitStack() as cleanup:
                cleanup.callback(setattr, self, "paths", previous_paths)
                cleanup.callback(_close_logs, paths.root)
                cleanup.callback(os.chdir, previous_cwd)
                paths.prepare()
                os.chdir(paths.work)
                cleanup.enter_context(self._track_sqlite_connections(paths))
                yield paths
        finally:
            # Every resource callback above has already unwound before this removal.
            _remove_temporary_directory(temporary)

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._finder in sys.meta_path:
            sys.meta_path.remove(self._finder)
        for module, original in self._original_homes.items():
            module.get_home_folder = original
        self._original_homes.clear()
        _close_logs(self.root)
        for key, value in self._previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        _remove_temporary_directory(self._temporary)
        atexit.unregister(self.close)
